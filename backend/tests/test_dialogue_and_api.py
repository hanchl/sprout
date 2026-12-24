from __future__ import annotations

import asyncio

import httpx
import pytest
from fastapi.testclient import TestClient

from app.curriculum import CurriculumStore
from app.main import create_app
from app.models import ALL_VISEME_IDS, DialogueTurnRequest, DialogueTurnScript, LessonUnit
from app.services.dialogue import (
    ChildSafeDialogueService,
    GeminiDialogueProvider,
    OpenAICompatibleDialogueProvider,
    build_dialogue_service,
    build_viseme_timeline,
    enforce_child_safe_reply,
)


def _clear_dialogue_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for key in (
        "SPROUT_GATEWAY_TOKEN",
        "SPROUT_GCP_DAILY_CALL_LIMIT",
        "SPROUT_MAX_AUDIO_BYTES",
        "SPROUT_DIALOGUE_PROVIDER",
        "GOOGLE_CLOUD_PROJECT",
        "GOOGLE_CLOUD_LOCATION",
        "VERTEX_ACCESS_TOKEN",
        "GEMINI_API_KEY",
        "SPROUT_GEMINI_MODEL",
        "SPROUT_GEMINI_FALLBACK_MODELS",
        "SPROUT_LLM_API_KEY",
        "SPROUT_LLM_BASE_URL",
        "SPROUT_LLM_MODEL",
    ):
        monkeypatch.delenv(key, raising=False)


class _UnsafeMockLLM:
    async def generate_reply(
        self,
        unit: LessonUnit,
        script: DialogueTurnScript,
        child_utterance: str,
    ) -> str | None:
        return "Wrong! That was a terrible and bad answer, you fail!"


def test_child_safe_dialogue_blocks_unsafe_llm_and_builds_viseme_timeline() -> None:
    store = CurriculumStore()
    service = ChildSafeDialogueService(curriculum=store, external_provider=_UnsafeMockLLM())

    res = asyncio.run(
        service.handle_turn(
            DialogueTurnRequest(
                unit_id="unit_1_hello_feelings",
                turn_index=3,
                child_utterance="sanks",
            )
        )
    )

    # Unsafe LLM output must be rejected in favor of warm gentle recast
    assert "wrong" not in res.teacher_reply_en.lower()
    assert "fail" not in res.teacher_reply_en.lower()
    assert res.provider == "curriculum_local"
    assert res.stars == 2
    assert res.is_unit_complete is True
    assert res.next_turn_index is None
    assert res.focus_viseme_id == "TH_TONGUE"

    # Viseme timeline must be non-empty, monotonic, and only use canonical visemes
    assert len(res.viseme_timeline) >= 2
    last_start = -1
    for cue in res.viseme_timeline:
        assert cue.start_ms >= last_start
        assert cue.duration_ms > 0
        assert cue.viseme_id in ALL_VISEME_IDS
        last_start = cue.start_ms


def test_gemini_dialogue_provider_vertex_and_ai_studio_routing_with_safety_guardrail() -> None:
    store = CurriculumStore()
    captured_vertex: dict[str, object] = {}

    def vertex_handler(request: httpx.Request) -> httpx.Response:
        captured_vertex["url"] = str(request.url)
        captured_vertex["headers"] = dict(request.headers)
        return httpx.Response(
            200,
            json={
                "candidates": [
                    {
                        "content": {
                            "parts": [{"text": "Yay! A big red apple! Say apple with me!"}]
                        }
                    }
                ]
            },
        )

    vertex_provider = GeminiDialogueProvider(
        project_id="sprout-gcp-proj",
        location="us-central1",
        vertex_access_token="mock-vertex-token",
        model="gemini-3.5-flash-lite",
        auth_mode="vertex",
        transport=httpx.MockTransport(vertex_handler),
    )
    vertex_service = ChildSafeDialogueService(curriculum=store, external_provider=vertex_provider)
    vertex_res = asyncio.run(
        vertex_service.handle_turn(
            DialogueTurnRequest(
                unit_id="unit_2_yummy_fruits",
                turn_index=1,
                child_utterance="Apple, please!",
            )
        )
    )

    assert captured_vertex["url"] == (
        "https://us-central1-aiplatform.googleapis.com/v1/projects/sprout-gcp-proj/"
        "locations/us-central1/publishers/google/models/gemini-3.5-flash-lite:generateContent"
    )
    v_headers = captured_vertex["headers"]
    assert isinstance(v_headers, dict)
    assert v_headers["authorization"] == "Bearer mock-vertex-token"
    assert vertex_res.provider == "gemini_vertex_safe"
    assert vertex_res.teacher_reply_en == "Yay! A big red apple! Say apple with me!"
    assert vertex_res.stars == 3
    assert len(vertex_res.viseme_timeline) >= 3

    # AI Studio mode + unsafe output guardrail check
    captured_api: dict[str, object] = {}

    def unsafe_api_handler(request: httpx.Request) -> httpx.Response:
        captured_api["url"] = str(request.url)
        captured_api["headers"] = dict(request.headers)
        return httpx.Response(
            200,
            json={
                "candidates": [
                    {"content": {"parts": [{"text": "Wrong answer! That is bad and terrible!"}]}}
                ]
            },
        )

    api_provider = GeminiDialogueProvider(
        project_id="",
        api_key="mock-gemini-key",
        model="gemini-3.5-flash-lite",
        auth_mode="api_key",
        transport=httpx.MockTransport(unsafe_api_handler),
    )
    api_service = ChildSafeDialogueService(curriculum=store, external_provider=api_provider)
    safe_fallback_res = asyncio.run(
        api_service.handle_turn(
            DialogueTurnRequest(
                unit_id="unit_1_hello_feelings",
                turn_index=3,
                child_utterance="sanks",
            )
        )
    )
    assert captured_api["url"] == (
        "https://generativelanguage.googleapis.com/v1beta/models/gemini-3.5-flash-lite:generateContent"
    )
    api_headers = captured_api["headers"]
    assert isinstance(api_headers, dict)
    assert api_headers["x-goog-api-key"] == "mock-gemini-key"
    # Unsafe Gemini reply must be rejected and replaced with curriculum gentle recast
    assert safe_fallback_res.provider == "curriculum_local"
    assert "wrong" not in safe_fallback_res.teacher_reply_en.lower()
    assert "bad" not in safe_fallback_res.teacher_reply_en.lower()

    # HTTP error from Gemini falls back cleanly to curriculum_local
    failing_provider = GeminiDialogueProvider(
        project_id="",
        api_key="mock-gemini-key",
        auth_mode="api_key",
        transport=httpx.MockTransport(lambda _: httpx.Response(503)),
    )
    failing_service = ChildSafeDialogueService(curriculum=store, external_provider=failing_provider)
    err_res = asyncio.run(
        failing_service.handle_turn(
            DialogueTurnRequest(
                unit_id="unit_2_yummy_fruits",
                turn_index=1,
                child_utterance="apple",
            )
        )
    )
    assert err_res.provider == "curriculum_local"
    assert err_res.stars == 3


def test_dialogue_provider_resolution_priority(monkeypatch: pytest.MonkeyPatch) -> None:
    store = CurriculumStore()
    _clear_dialogue_env(monkeypatch)

    # Default with no env vars -> local curriculum engine
    service = build_dialogue_service(store)
    assert service.external_provider is None
    assert service.active_provider_name == "curriculum_local"

    # OpenAI-compatible only
    monkeypatch.setenv("SPROUT_LLM_API_KEY", "sk-mock")
    service = build_dialogue_service(store)
    assert isinstance(service.external_provider, OpenAICompatibleDialogueProvider)
    assert service.active_provider_name == "external_llm_safe"

    # Gemini API takes priority over OpenAI-compatible
    monkeypatch.setenv("GEMINI_API_KEY", "gem-key")
    service = build_dialogue_service(store)
    assert isinstance(service.external_provider, GeminiDialogueProvider)
    assert service.active_provider_name == "gemini_api_safe"

    # GCP Vertex AI takes priority over Gemini API and OpenAI-compatible
    monkeypatch.setenv("GOOGLE_CLOUD_PROJECT", "sprout-gcp")
    service = build_dialogue_service(store)
    assert isinstance(service.external_provider, GeminiDialogueProvider)
    assert service.active_provider_name == "gemini_vertex_safe"

    # Explicit override to openai / local
    monkeypatch.setenv("SPROUT_DIALOGUE_PROVIDER", "openai")
    service = build_dialogue_service(store)
    assert isinstance(service.external_provider, OpenAICompatibleDialogueProvider)

    monkeypatch.setenv("SPROUT_DIALOGUE_PROVIDER", "local")
    service = build_dialogue_service(store)
    assert service.external_provider is None


def test_enforce_child_safe_reply_limits_length() -> None:
    long_text = " ".join(["wonderful"] * 20)
    assert enforce_child_safe_reply(long_text, fallback_en="Great job!") == "Great job!"
    assert enforce_child_safe_reply("Yay! Red apple!", fallback_en="Great job!") == "Yay! Red apple!"
    assert len(build_viseme_timeline("Hello happy apple!", "AE_BIG_OPEN")) >= 3


def test_fastapi_endpoints_and_ipad_preview_page(monkeypatch: pytest.MonkeyPatch) -> None:
    _clear_dialogue_env(monkeypatch)
    monkeypatch.delenv("SPROUT_PRONUNCIATION_PROVIDER", raising=False)
    monkeypatch.delenv("AZURE_SPEECH_KEY", raising=False)
    monkeypatch.delenv("AZURE_SPEECH_REGION", raising=False)

    app = create_app()
    client = TestClient(app)

    # Health check
    health = client.get("/health")
    assert health.status_code == 200
    health_json = health.json()
    assert health_json["status"] == "ok"
    assert health_json["visemes_loaded"] == 10
    assert health_json["units_loaded"] == 3
    assert health_json["pronunciation_provider"] == "heuristic_local"
    assert health_json["dialogue_provider"] == "curriculum_local"

    # Phonemes endpoint
    phonemes = client.get("/api/v1/phonemes")
    assert phonemes.status_code == 200
    assert len(phonemes.json()["visemes"]) == 10

    # Lessons endpoint
    lessons = client.get("/api/v1/lessons")
    assert lessons.status_code == 200
    assert len(lessons.json()["units"]) == 3

    # Pronunciation assessment endpoint
    assess = client.post(
        "/api/v1/assess-pronunciation",
        json={
            "target_word": "fish",
            "recognized_text": "fish",
            "mouth_metrics": {
                "jawOpen": 0.16,
                "mouthRollLower": 0.62,
                "tracking_mode": "arkit_truedepth",
            },
        },
    )
    assert assess.status_code == 200
    assess_data = assess.json()
    assert assess_data["stars"] == 3
    assert assess_data["focus_viseme_id"] == "F_V_BITE"

    # Dialogue turn endpoint (valid + invalid unit)
    dlg = client.post(
        "/api/v1/dialogue/turn",
        json={
            "unit_id": "unit_2_yummy_fruits",
            "turn_index": 1,
            "child_utterance": "Apple, please!",
        },
    )
    assert dlg.status_code == 200
    dlg_data = dlg.json()
    assert dlg_data["stars"] == 3
    assert dlg_data["next_turn_index"] == 2
    assert dlg_data["is_unit_complete"] is False
    assert len(dlg_data["viseme_timeline"]) >= 2

    bad_dlg = client.post(
        "/api/v1/dialogue/turn",
        json={
            "unit_id": "unit_nonexistent",
            "turn_index": 1,
            "child_utterance": "hi",
        },
    )
    assert bad_dlg.status_code == 404

    # Static iPad interactive preview HTML
    preview = client.get("/")
    assert preview.status_code == 200
    assert "text/html" in preview.headers["content-type"]
    assert "Sprout" in preview.text
    assert "/api/v1/assess-pronunciation" in preview.text
    assert "/api/v1/dialogue/turn" in preview.text
