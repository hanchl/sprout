from __future__ import annotations

import asyncio
import base64
import json
import logging

import httpx
import pytest
from fastapi.testclient import TestClient

from app.curriculum import CurriculumStore
from app.main import create_app
from app.models import DialogueTurnRequest, MouthMetricsInput, PronunciationAssessRequest
from app.services.budget_guard import GCPBudgetGuard
from app.services.dialogue import ChildSafeDialogueService, GeminiDialogueProvider
from app.services.gemini_client import (
    DEEP_THINKING_TIMEOUT_SECONDS,
    DEFAULT_GEMINI_FALLBACK_MODELS,
    DEFAULT_GEMINI_MODEL,
    NOT_FOUND_COOLDOWN_SECONDS,
    TRANSIENT_COOLDOWN_SECONDS,
    GeminiModelCooldownRegistry,
    GeminiRESTClient,
    _default_adc_token_lookup,
    clear_adc_token_cache,
    resolve_gemini_model_chain,
)
from app.services.pronunciation import GeminiAudioPronunciationAssessor

SAMPLE_WAV_B64 = base64.b64encode(b"RIFF\x24\x00\x00\x00WAVEfmt \x10\x00\x00\x00").decode("ascii")


def _extract_model_from_url(url: str) -> str:
    # Matches .../models/<model>:generateContent
    segment = url.rsplit("/models/", 1)[1]
    return segment.split(":", 1)[0]


def _make_pronunciation_ok_response(recognized: str = "thanks", score: float = 90.0) -> httpx.Response:
    gemini_json = {
        "recognized_text": recognized,
        "overall_score": score,
        "stars": 3,
        "focus_viseme_id": "TH_TONGUE",
        "praise_zh": "太棒啦！读得又清楚又好听！",
        "praise_en": "Awesome job! Super clear voice!",
        "mouth_tip_zh": "小舌头轻轻探出上下牙之间！",
        "mouth_tip_en": "Let your tongue peek gently between your teeth!",
        "phoneme_scores": [
            {
                "phoneme": "/θ/",
                "viseme_id": "TH_TONGUE",
                "accuracy_score": score,
                "needs_mouth_focus": False,
            }
        ],
    }
    return httpx.Response(
        200,
        json={"candidates": [{"content": {"parts": [{"text": json.dumps(gemini_json)}]}}]},
    )


def _clear_model_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for key in (
        "SPROUT_GEMINI_MODEL",
        "SPROUT_GEMINI_FALLBACK_MODELS",
        "GOOGLE_CLOUD_PROJECT",
        "GOOGLE_CLOUD_LOCATION",
        "VERTEX_ACCESS_TOKEN",
        "GEMINI_API_KEY",
        "SPROUT_GATEWAY_TOKEN",
        "SPROUT_PRONUNCIATION_PROVIDER",
        "SPROUT_DIALOGUE_PROVIDER",
        "AZURE_SPEECH_KEY",
        "AZURE_SPEECH_REGION",
        "SPROUT_LLM_API_KEY",
    ):
        monkeypatch.delenv(key, raising=False)


def test_default_model_and_env_fallback_chain_resolution(monkeypatch: pytest.MonkeyPatch) -> None:
    _clear_model_env(monkeypatch)

    assert DEFAULT_GEMINI_MODEL == "gemini-3.5-flash-lite"
    assert DEFAULT_GEMINI_FALLBACK_MODELS == (
        "gemini-3.5-flash-lite",
        "gemini-3-flash-preview",
        "gemini-3.1-flash-lite",
        "gemini-3.5-flash",
        "gemini-3.7-flash",
    )
    assert resolve_gemini_model_chain() == DEFAULT_GEMINI_FALLBACK_MODELS

    # SPROUT_GEMINI_FALLBACK_MODELS overrides order and deduplicates
    monkeypatch.setenv(
        "SPROUT_GEMINI_FALLBACK_MODELS",
        "gemini-3-flash-preview, gemini-3.1-flash-lite, gemini-3-flash-preview",
    )
    assert resolve_gemini_model_chain() == ("gemini-3-flash-preview", "gemini-3.1-flash-lite")

    # SPROUT_GEMINI_MODEL prepends to front and deduplicates
    monkeypatch.setenv("SPROUT_GEMINI_MODEL", "gemini-3.1-flash-lite")
    assert resolve_gemini_model_chain() == ("gemini-3.1-flash-lite", "gemini-3-flash-preview")

    # Novel SPROUT_GEMINI_MODEL goes first ahead of configured fallback chain
    monkeypatch.setenv("SPROUT_GEMINI_MODEL", "gemini-custom-preview")
    assert resolve_gemini_model_chain() == (
        "gemini-custom-preview",
        "gemini-3-flash-preview",
        "gemini-3.1-flash-lite",
    )


def test_503_auto_fallback_cooldown_skip_and_single_budget_deduction(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    _clear_model_env(monkeypatch)
    fake_now = [1000.0]
    registry = GeminiModelCooldownRegistry(clock=lambda: fake_now[0])
    called_models: list[str] = []
    secret_key = "super-secret-gemini-api-key-never-log"

    def handler(request: httpx.Request) -> httpx.Response:
        model_name = _extract_model_from_url(str(request.url))
        called_models.append(model_name)
        if model_name == "gemini-3.5-flash-lite":
            return httpx.Response(503, json={"error": {"message": "Overloaded"}})
        if model_name == "gemini-3-flash-preview":
            return _make_pronunciation_ok_response(recognized="thanks", score=92.0)
        return httpx.Response(500)

    store = CurriculumStore()
    guard = GCPBudgetGuard(daily_call_limit=10, max_audio_bytes=512_000)
    assessor = GeminiAudioPronunciationAssessor(
        curriculum=store,
        project_id="",
        api_key=secret_key,
        auth_mode="api_key",
        cooldown_registry=registry,
        transport=httpx.MockTransport(handler),
        budget_guard=guard,
    )

    caplog.set_level(logging.INFO, logger="app.services.gemini_client")

    req = PronunciationAssessRequest(
        target_word="thanks",
        recognized_text="thanks",
        audio_base64=SAMPLE_WAV_B64,
        mouth_metrics=MouthMetricsInput(jawOpen=0.25, tongueOut=0.65),
    )

    # Request 1: gemini-3.5-flash-lite returns 503 -> switches immediately to gemini-3-flash-preview
    res_1 = asyncio.run(assessor.assess(req))
    assert res_1.provider == "gemini_api_audio"
    assert res_1.model_used == "gemini-3-flash-preview"
    assert res_1.stars == 3
    assert called_models == ["gemini-3.5-flash-lite", "gemini-3-flash-preview"]

    # Budget guard must only deduct 1 call despite 2 upstream attempts!
    assert guard.snapshot()["calls_used_today"] == 1
    assert guard.remaining_calls() == 9

    # First model must now be in 60s cooldown
    assert registry.remaining_seconds("gemini-3.5-flash-lite") == pytest.approx(
        TRANSIENT_COOLDOWN_SECONDS, abs=0.1
    )
    assert registry.is_in_cooldown("gemini-3-flash-preview") is False

    # Logs record model_used and NEVER contain the API key
    joined_logs = "\n".join(record.getMessage() for record in caplog.records)
    assert "model_used=gemini-3-flash-preview" in joined_logs
    assert secret_key not in joined_logs

    # Request 2 (10 seconds later): skips cooling-down gemini-3.5-flash-lite and hits 2nd model directly
    fake_now[0] += 10.0
    called_models.clear()
    res_2 = asyncio.run(assessor.assess(req))
    assert res_2.provider == "gemini_api_audio"
    assert res_2.model_used == "gemini-3-flash-preview"
    assert called_models == ["gemini-3-flash-preview"]
    assert guard.snapshot()["calls_used_today"] == 2

    # After 60s total elapsed, gemini-3.5-flash-lite cooldown expires and becomes active again
    fake_now[0] += 55.0
    assert registry.is_in_cooldown("gemini-3.5-flash-lite") is False
    status = assessor.client.get_model_chain_status()
    assert status["active_model"] == "gemini-3.5-flash-lite"
    assert status["cooldowns"] == {}


def test_404_long_cooldown_and_timeout_short_cooldown_and_all_cooling_probe(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _clear_model_env(monkeypatch)
    fake_now = [5000.0]
    registry = GeminiModelCooldownRegistry(clock=lambda: fake_now[0])
    attempts: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        model_name = _extract_model_from_url(str(request.url))
        attempts.append(model_name)
        if model_name == "retired-model":
            return httpx.Response(404, json={"error": {"message": "Not found"}})
        if model_name == "slow-model":
            raise httpx.ReadTimeout("timed out", request=request)
        if model_name == "healthy-model":
            return httpx.Response(
                200,
                json={"candidates": [{"content": {"parts": [{"text": "Yay! Nice job!"}]}}]},
            )
        return httpx.Response(503)

    client = GeminiRESTClient(
        project_id="",
        api_key="mock-key",
        fallback_models=("retired-model", "slow-model", "healthy-model"),
        auth_mode="api_key",
        cooldown_registry=registry,
        transport=httpx.MockTransport(handler),
    )

    data, model_used = asyncio.run(
        client.generate_content_with_model({"contents": [{"role": "user", "parts": [{"text": "hi"}]}]})
    )
    assert model_used == "healthy-model"
    assert GeminiRESTClient.extract_text(data) == "Yay! Nice job!"
    assert attempts == ["retired-model", "slow-model", "healthy-model"]

    # 404 gets 3600s long cooldown; timeout gets 60s short cooldown
    assert registry.remaining_seconds("retired-model") == pytest.approx(
        NOT_FOUND_COOLDOWN_SECONDS, abs=0.1
    )
    assert registry.remaining_seconds("slow-model") == pytest.approx(
        TRANSIENT_COOLDOWN_SECONDS, abs=0.1
    )
    assert registry.is_in_cooldown("healthy-model") is False

    # If ALL models are in cooldown, select_attempt_order probes earliest-expiring model ONCE (no deadlock)
    registry.mark_cooldown("healthy-model", 30.0, reason="http_429")
    assert registry.select_attempt_order(("retired-model", "slow-model", "healthy-model")) == [
        "healthy-model"
    ]

    # Probing healthy-model succeeds and clears its cooldown
    attempts.clear()
    _, recovered_model = asyncio.run(
        client.generate_content_with_model({"contents": [{"role": "user", "parts": [{"text": "hi"}]}]})
    )
    assert recovered_model == "healthy-model"
    assert attempts == ["healthy-model"]
    assert registry.is_in_cooldown("healthy-model") is False


def test_deep_thinking_model_timeout_and_400_thinking_config_strip_retry(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _clear_model_env(monkeypatch)
    registry = GeminiModelCooldownRegistry()
    seen_payloads: list[dict[str, object]] = []
    seen_timeouts: list[object] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        seen_payloads.append(body)
        seen_timeouts.append(request.extensions.get("timeout"))
        gen_cfg = body.get("generationConfig") or {}
        if "thinkingConfig" in gen_cfg:
            # Simulate a model/endpoint rejecting thinkingConfig with HTTP 400
            return httpx.Response(
                400,
                json={"error": {"message": "Unknown name 'thinkingConfig'"}},
            )
        return httpx.Response(
            200,
            json={"candidates": [{"content": {"parts": [{"text": "Great apple!"}]}}]},
        )

    client = GeminiRESTClient(
        project_id="",
        api_key="mock-key",
        fallback_models=("gemini-3.5-flash", "gemini-3.7-flash"),
        auth_mode="api_key",
        timeout_seconds=20.0,
        cooldown_registry=registry,
        transport=httpx.MockTransport(handler),
    )

    original_payload = {
        "contents": [{"role": "user", "parts": [{"text": "Say apple"}]}],
        "generationConfig": {"temperature": 0.2},
    }
    data, model_used = asyncio.run(client.generate_content_with_model(original_payload))

    # Must succeed on gemini-3.5-flash itself without mis-killing or cooling it down
    assert model_used == "gemini-3.5-flash"
    assert GeminiRESTClient.extract_text(data) == "Great apple!"
    assert registry.is_in_cooldown("gemini-3.5-flash") is False

    # Caller payload must NOT be mutated
    assert "thinkingConfig" not in original_payload["generationConfig"]

    # First attempt sent thinkingConfig={"thinkingBudget": 0} with tightened 10s timeout;
    # second attempt stripped thinkingConfig and succeeded on the same model.
    assert len(seen_payloads) == 2
    assert seen_payloads[0]["generationConfig"]["thinkingConfig"] == {"thinkingBudget": 0}
    assert "thinkingConfig" not in seen_payloads[1]["generationConfig"]
    timeout_cfg = seen_timeouts[0]
    assert isinstance(timeout_cfg, dict)
    assert timeout_cfg["read"] == DEEP_THINKING_TIMEOUT_SECONDS

    # Subsequent call remembers gemini-3.5-flash doesn't accept thinkingConfig and succeeds in 1 shot
    seen_payloads.clear()
    _, model_used_2 = asyncio.run(client.generate_content_with_model(original_payload))
    assert model_used_2 == "gemini-3.5-flash"
    assert len(seen_payloads) == 1
    assert "thinkingConfig" not in seen_payloads[0]["generationConfig"]


def test_all_cloud_models_failed_gracefully_degrades_to_local_engines(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _clear_model_env(monkeypatch)
    store = CurriculumStore()
    guard = GCPBudgetGuard(daily_call_limit=5, max_audio_bytes=512_000)
    registry = GeminiModelCooldownRegistry()
    attempted_pron: list[str] = []

    def always_503_pron(request: httpx.Request) -> httpx.Response:
        attempted_pron.append(_extract_model_from_url(str(request.url)))
        return httpx.Response(503)

    assessor = GeminiAudioPronunciationAssessor(
        curriculum=store,
        project_id="",
        api_key="mock-key",
        auth_mode="api_key",
        cooldown_registry=registry,
        transport=httpx.MockTransport(always_503_pron),
        budget_guard=guard,
    )

    pron_res = asyncio.run(
        assessor.assess(
            PronunciationAssessRequest(
                target_word="thanks",
                recognized_text="sanks",
                audio_base64=SAMPLE_WAV_B64,
                mouth_metrics=MouthMetricsInput(jawOpen=0.20, tongueOut=0.05),
            )
        )
    )
    # Tried every model in the default chain, then fell back cleanly to HeuristicLocalAssessor
    assert attempted_pron == list(DEFAULT_GEMINI_FALLBACK_MODELS)
    assert pron_res.provider == "heuristic_local"
    assert pron_res.model_used is None
    assert pron_res.focus_viseme_id == "TH_TONGUE"
    assert 1 <= pron_res.stars <= 3
    assert guard.snapshot()["calls_used_today"] == 1

    # Dialogue service also degrades seamlessly to local curriculum engine when all cloud models fail
    dlg_registry = GeminiModelCooldownRegistry()
    dlg_provider = GeminiDialogueProvider(
        project_id="",
        api_key="mock-key",
        auth_mode="api_key",
        cooldown_registry=dlg_registry,
        transport=httpx.MockTransport(lambda _: httpx.Response(429)),
    )
    dlg_service = ChildSafeDialogueService(
        curriculum=store,
        external_provider=dlg_provider,
        budget_guard=guard,
    )
    dlg_res = asyncio.run(
        dlg_service.handle_turn(
            DialogueTurnRequest(
                unit_id="unit_2_yummy_fruits",
                turn_index=1,
                child_utterance="Apple, please!",
            )
        )
    )
    assert dlg_res.provider == "curriculum_local"
    assert dlg_res.model_used is None
    assert dlg_res.stars == 3
    assert len(dlg_res.viseme_timeline) >= 2
    assert guard.snapshot()["calls_used_today"] == 2


def test_health_exposes_gemini_models_chain_and_live_cooldowns_without_secrets(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _clear_model_env(monkeypatch)
    secret_key = "top-secret-ai-studio-key-xyz"
    fake_now = [2000.0]
    registry = GeminiModelCooldownRegistry(clock=lambda: fake_now[0])
    store = CurriculumStore()
    guard = GCPBudgetGuard(daily_call_limit=60, max_audio_bytes=512_000)

    def handler(request: httpx.Request) -> httpx.Response:
        model_name = _extract_model_from_url(str(request.url))
        if model_name == "gemini-3.5-flash-lite":
            return httpx.Response(503)
        if model_name == "gemini-3-flash-preview":
            return httpx.Response(404)
        return _make_pronunciation_ok_response(recognized="fish", score=89.0)

    assessor = GeminiAudioPronunciationAssessor(
        curriculum=store,
        project_id="",
        api_key=secret_key,
        auth_mode="api_key",
        cooldown_registry=registry,
        transport=httpx.MockTransport(handler),
        budget_guard=guard,
    )
    dlg_service = ChildSafeDialogueService(
        curriculum=store,
        external_provider=GeminiDialogueProvider(
            project_id="",
            api_key=secret_key,
            auth_mode="api_key",
            cooldown_registry=registry,
            transport=httpx.MockTransport(handler),
        ),
        budget_guard=guard,
    )

    app = create_app(
        curriculum=store,
        assessor=assessor,
        dialogue_service=dlg_service,
        budget_guard=guard,
        cooldown_registry=registry,
        gateway_token="",
    )
    client = TestClient(app)

    # Initial /health shows full default chain and zero cooldowns
    health_before = client.get("/health")
    assert health_before.status_code == 200
    assert secret_key not in health_before.text
    models_before = health_before.json()["gemini_models"]
    assert models_before["chain"] == list(DEFAULT_GEMINI_FALLBACK_MODELS)
    assert models_before["active_model"] == "gemini-3.5-flash-lite"
    assert models_before["cooldowns"] == {}
    assert models_before["last_model_used"] is None

    # Trigger pronunciation request: 1st model 503 (60s), 2nd model 404 (3600s), 3rd model succeeds
    resp = client.post(
        "/api/v1/assess-pronunciation",
        json={
            "target_word": "fish",
            "recognized_text": "fish",
            "audio_base64": SAMPLE_WAV_B64,
            "mouth_metrics": {"jawOpen": 0.16, "mouthRollLower": 0.62},
        },
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["provider"] == "gemini_api_audio"
    assert body["model_used"] == "gemini-3.1-flash-lite"

    # Advance clock by 10 seconds and inspect /health
    fake_now[0] += 10.0
    health_after = client.get("/health")
    assert health_after.status_code == 200
    assert secret_key not in health_after.text
    models_after = health_after.json()["gemini_models"]
    assert models_after["chain"] == list(DEFAULT_GEMINI_FALLBACK_MODELS)
    assert models_after["active_model"] == "gemini-3.1-flash-lite"
    assert models_after["last_model_used"] == "gemini-3.1-flash-lite"
    assert models_after["cooldowns"]["gemini-3.5-flash-lite"] == pytest.approx(50.0, abs=0.2)
    assert models_after["cooldowns"]["gemini-3-flash-preview"] == pytest.approx(3590.0, abs=0.2)
    assert "gemini-3.1-flash-lite" not in models_after["cooldowns"]
    assert health_after.json()["gcp_budget"]["calls_used_today"] == 1


def test_vertex_adc_token_lookup_caches_and_reaps_timed_out_gcloud_process(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _clear_model_env(monkeypatch)
    clear_adc_token_cache()

    spawn_count = 0

    class FakeProc:
        def __init__(self, hang: bool = False, token: str = "adc-token-cached-1") -> None:
            self.hang = hang
            self.token = token
            self.returncode: int | None = None
            self.killed = False
            self.waited = False

        async def communicate(self) -> tuple[bytes, bytes]:
            if self.hang:
                await asyncio.sleep(60.0)
            self.returncode = 0
            return (f"{self.token}\n".encode("utf-8"), b"")

        def kill(self) -> None:
            self.killed = True
            self.returncode = -9

        async def wait(self) -> int:
            self.waited = True
            return self.returncode or -9

    created_procs: list[FakeProc] = []
    should_hang = [True]

    async def fake_create_subprocess_exec(*args: object, **kwargs: object) -> FakeProc:
        nonlocal spawn_count
        spawn_count += 1
        proc = FakeProc(hang=should_hang[0], token=f"adc-tok-{spawn_count}")
        created_procs.append(proc)
        return proc

    monkeypatch.setattr(asyncio, "create_subprocess_exec", fake_create_subprocess_exec)

    # 1. Timeout path: force wait_for timeout immediately and verify orphan process is killed & reaped
    orig_wait_for = asyncio.wait_for

    async def fast_timeout_wait_for(coro: object, timeout: float | None = None) -> object:
        return await orig_wait_for(coro, timeout=0.02)  # type: ignore[arg-type]

    monkeypatch.setattr(asyncio, "wait_for", fast_timeout_wait_for)
    timed_out_token = asyncio.run(_default_adc_token_lookup())
    assert timed_out_token is None
    assert len(created_procs) == 1
    assert created_procs[0].killed is True
    assert created_procs[0].waited is True

    # 2. Normal path: subsequent lookup caches the resolved ADC token across repeated calls
    monkeypatch.setattr(asyncio, "wait_for", orig_wait_for)
    should_hang[0] = False

    tok_1 = asyncio.run(_default_adc_token_lookup())
    tok_2 = asyncio.run(_default_adc_token_lookup())
    assert tok_1 == "adc-tok-2"
    assert tok_2 == "adc-tok-2"
    assert spawn_count == 2  # Second call hit cache without spawning a 3rd gcloud process

    # 3. HTTP 401 in Vertex ADC mode invalidates the cached token so the next request refreshes
    client = GeminiRESTClient(
        project_id="sprout-vertex-proj",
        location="us-central1",
        vertex_access_token="",
        auth_mode="vertex",
        fallback_models=("gemini-3.5-flash-lite",),
        transport=httpx.MockTransport(lambda _: httpx.Response(401, json={"error": "expired"})),
    )
    with pytest.raises(httpx.HTTPStatusError):
        asyncio.run(
            client.generate_content_with_model(
                {"contents": [{"role": "user", "parts": [{"text": "hello"}]}]}
            )
        )

    tok_3 = asyncio.run(_default_adc_token_lookup())
    assert tok_3 == "adc-tok-3"
    assert spawn_count == 3
    clear_adc_token_cache()

    # 4. google.auth path: reuses valid credentials without refreshing on every request
    import sys
    import types
    from datetime import datetime, timedelta, timezone

    refresh_calls = 0

    class FakeCreds:
        def __init__(self) -> None:
            self.token: str | None = None
            self.valid = False
            self.expiry: datetime | None = None

        def refresh(self, request: object) -> None:
            nonlocal refresh_calls
            refresh_calls += 1
            self.token = f"gauth-token-{refresh_calls}"
            self.valid = True
            self.expiry = datetime.now(timezone.utc) + timedelta(minutes=50)

    fake_creds = FakeCreds()
    google_pkg = types.ModuleType("google")
    auth_mod = types.ModuleType("google.auth")
    auth_mod.default = lambda scopes=None: (fake_creds, "sprout-proj")  # type: ignore[attr-defined]
    transport_pkg = types.ModuleType("google.auth.transport")
    requests_mod = types.ModuleType("google.auth.transport.requests")
    requests_mod.Request = lambda: object()  # type: ignore[attr-defined]
    google_pkg.auth = auth_mod  # type: ignore[attr-defined]

    monkeypatch.setitem(sys.modules, "google", google_pkg)
    monkeypatch.setitem(sys.modules, "google.auth", auth_mod)
    monkeypatch.setitem(sys.modules, "google.auth.transport", transport_pkg)
    monkeypatch.setitem(sys.modules, "google.auth.transport.requests", requests_mod)

    gtok_1 = asyncio.run(_default_adc_token_lookup())
    gtok_2 = asyncio.run(_default_adc_token_lookup())
    assert gtok_1 == "gauth-token-1"
    assert gtok_2 == "gauth-token-1"
    assert refresh_calls == 1
    assert spawn_count == 3  # Zero gcloud subprocesses spawned when google.auth succeeds
    clear_adc_token_cache()


def test_non_thinking_http_400_does_not_poison_thinking_config_or_retry_chain(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _clear_model_env(monkeypatch)
    registry = GeminiModelCooldownRegistry()
    calls: list[tuple[str, dict[str, object]]] = []
    reject_payload = [True]

    def handler(request: httpx.Request) -> httpx.Response:
        model_name = _extract_model_from_url(str(request.url))
        body = json.loads(request.content.decode("utf-8"))
        calls.append((model_name, body))
        if reject_payload[0]:
            return httpx.Response(
                400,
                json={"error": {"message": "Unable to process input audio: malformed WAV header"}},
            )
        return httpx.Response(
            200,
            json={"candidates": [{"content": {"parts": [{"text": "Awesome pronunciation!"}]}}]},
        )

    client = GeminiRESTClient(
        project_id="",
        api_key="mock-key",
        fallback_models=("gemini-3.5-flash", "gemini-3.7-flash", "gemini-3.5-flash-lite"),
        auth_mode="api_key",
        cooldown_registry=registry,
        transport=httpx.MockTransport(handler),
    )

    bad_payload = {
        "contents": [{"role": "user", "parts": [{"text": "assess"}]}],
        "generationConfig": {"temperature": 0.2},
    }
    with pytest.raises(httpx.HTTPStatusError) as exc_info:
        asyncio.run(client.generate_content_with_model(bad_payload))
    assert exc_info.value.response.status_code == 400

    # Must abort immediately after 1 upstream POST: no stripped retry and no 5-model cascade
    assert len(calls) == 1
    assert calls[0][0] == "gemini-3.5-flash"
    assert registry.is_thinking_config_unsupported("gemini-3.5-flash") is False
    assert registry.is_in_cooldown("gemini-3.5-flash") is False

    # Subsequent valid request on gemini-3.5-flash still injects thinkingBudget=0
    calls.clear()
    reject_payload[0] = False
    data, model_used = asyncio.run(client.generate_content_with_model(bad_payload))
    assert model_used == "gemini-3.5-flash"
    assert GeminiRESTClient.extract_text(data) == "Awesome pronunciation!"
    assert len(calls) == 1
    assert calls[0][1]["generationConfig"]["thinkingConfig"] == {"thinkingBudget": 0}
