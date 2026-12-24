from __future__ import annotations

import asyncio
import base64
import json
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import httpx
import pytest
from fastapi.testclient import TestClient

from app.curriculum import CurriculumStore
from app.main import create_app
from app.models import DialogueTurnRequest, MouthMetricsInput, PronunciationAssessRequest
from app.services.budget_guard import (
    BUDGET_TIMEZONE_NAME,
    DEFAULT_GCP_DAILY_CALL_LIMIT,
    DEFAULT_MAX_AUDIO_BYTES,
    GCPBudgetGuard,
)
from app.services.dialogue import ChildSafeDialogueService, GeminiDialogueProvider
from app.services.pronunciation import GeminiAudioPronunciationAssessor

SMALL_WAV_B64 = base64.b64encode(b"RIFF\x24\x00\x00\x00WAVEfmt \x10\x00\x00\x00").decode("ascii")


def _clear_gateway_and_provider_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for key in (
        "SPROUT_GATEWAY_TOKEN",
        "SPROUT_GCP_DAILY_CALL_LIMIT",
        "SPROUT_MAX_AUDIO_BYTES",
        "SPROUT_ASSETS_DIR",
        "SPROUT_PRONUNCIATION_PROVIDER",
        "SPROUT_DIALOGUE_PROVIDER",
        "GOOGLE_CLOUD_PROJECT",
        "GOOGLE_CLOUD_LOCATION",
        "VERTEX_ACCESS_TOKEN",
        "GEMINI_API_KEY",
        "SPROUT_GEMINI_MODEL",
        "SPROUT_GEMINI_FALLBACK_MODELS",
        "AZURE_SPEECH_KEY",
        "AZURE_SPEECH_REGION",
        "SPROUT_LLM_API_KEY",
    ):
        monkeypatch.delenv(key, raising=False)


def test_budget_guard_env_defaults_and_shanghai_daily_rollover(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _clear_gateway_and_provider_env(monkeypatch)

    # Defaults when env vars are unset
    default_guard = GCPBudgetGuard.from_env()
    snap = default_guard.snapshot()
    assert snap["timezone"] == BUDGET_TIMEZONE_NAME == "Asia/Shanghai"
    assert snap["daily_call_limit"] == DEFAULT_GCP_DAILY_CALL_LIMIT == 60
    assert snap["max_audio_bytes"] == DEFAULT_MAX_AUDIO_BYTES == 512_000
    assert snap["calls_used_today"] == 0
    assert snap["calls_remaining_today"] == 60

    # Env overrides + Shanghai midnight rollover
    monkeypatch.setenv("SPROUT_GCP_DAILY_CALL_LIMIT", "2")
    monkeypatch.setenv("SPROUT_MAX_AUDIO_BYTES", "1024")

    shanghai = ZoneInfo("Asia/Shanghai")
    # 2026-12-24 23:59:30 Asia/Shanghai
    fake_now = [datetime(2026, 12, 24, 23, 59, 30, tzinfo=shanghai)]
    guard = GCPBudgetGuard.from_env(clock=lambda: fake_now[0])

    assert guard.is_audio_within_limit(1024) is True
    assert guard.is_audio_within_limit(1025) is False

    assert guard.try_consume_call() is True
    assert guard.try_consume_call() is True
    assert guard.try_consume_call() is False
    assert guard.snapshot() == {
        "timezone": "Asia/Shanghai",
        "date": "2026-12-24",
        "daily_call_limit": 2,
        "calls_used_today": 2,
        "calls_remaining_today": 0,
        "max_audio_bytes": 1024,
    }

    # Advance across Asia/Shanghai midnight -> counter resets automatically
    fake_now[0] = datetime(2026, 12, 25, 0, 0, 5, tzinfo=shanghai)
    assert guard.remaining_calls() == 2
    assert guard.try_consume_call() is True
    assert guard.snapshot()["date"] == "2026-12-25"
    assert guard.snapshot()["calls_used_today"] == 1
    assert guard.snapshot()["calls_remaining_today"] == 1


def test_pronunciation_budget_guard_audio_cap_and_daily_limit_fallback() -> None:
    store = CurriculumStore()
    cloud_calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal cloud_calls
        cloud_calls += 1
        gemini_json = {
            "recognized_text": "thanks",
            "overall_score": 91.0,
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
                    "accuracy_score": 91.0,
                    "needs_mouth_focus": False,
                }
            ],
        }
        return httpx.Response(
            200,
            json={"candidates": [{"content": {"parts": [{"text": json.dumps(gemini_json)}]}}]},
        )

    guard = GCPBudgetGuard(daily_call_limit=1, max_audio_bytes=64)
    assessor = GeminiAudioPronunciationAssessor(
        curriculum=store,
        project_id="sprout-gcp-proj",
        location="us-central1",
        vertex_access_token="mock-token",
        auth_mode="vertex",
        transport=httpx.MockTransport(handler),
        budget_guard=guard,
    )

    # 1. Oversized audio (> 64 bytes) skips cloud WITHOUT consuming daily quota
    oversized_b64 = base64.b64encode(b"A" * 128).decode("ascii")
    res_oversized = asyncio.run(
        assessor.assess(
            PronunciationAssessRequest(
                target_word="thanks",
                recognized_text="thanks",
                audio_base64=oversized_b64,
                mouth_metrics=MouthMetricsInput(jawOpen=0.25, tongueOut=0.65),
            )
        )
    )
    assert cloud_calls == 0
    assert res_oversized.provider == "heuristic_local"
    assert res_oversized.budget_fallback is True
    assert 1 <= res_oversized.stars <= 3
    assert guard.remaining_calls() == 1

    # 2. Within-limit audio consumes the 1 daily slot and hits Gemini cloud
    res_cloud = asyncio.run(
        assessor.assess(
            PronunciationAssessRequest(
                target_word="thanks",
                recognized_text="thanks",
                audio_base64=SMALL_WAV_B64,
                mouth_metrics=MouthMetricsInput(jawOpen=0.25, tongueOut=0.65),
            )
        )
    )
    assert cloud_calls == 1
    assert res_cloud.provider == "gemini_vertex_audio"
    assert res_cloud.budget_fallback is False
    assert guard.remaining_calls() == 0

    # 3. Daily quota exhausted -> skips cloud and degrades gracefully to HeuristicLocalAssessor
    res_exhausted = asyncio.run(
        assessor.assess(
            PronunciationAssessRequest(
                target_word="thanks",
                recognized_text="sanks",
                audio_base64=SMALL_WAV_B64,
                mouth_metrics=MouthMetricsInput(jawOpen=0.20, tongueOut=0.05),
            )
        )
    )
    assert cloud_calls == 1  # No extra cloud call
    assert res_exhausted.provider == "heuristic_local"
    assert res_exhausted.budget_fallback is True
    assert res_exhausted.focus_viseme_id == "TH_TONGUE"
    assert 1 <= res_exhausted.stars <= 3


def test_dialogue_budget_guard_degrades_to_local_curriculum_when_exhausted() -> None:
    store = CurriculumStore()
    cloud_calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal cloud_calls
        cloud_calls += 1
        return httpx.Response(
            200,
            json={
                "candidates": [
                    {"content": {"parts": [{"text": "Yay! A big red apple! Say apple!"}]}}
                ]
            },
        )

    guard = GCPBudgetGuard(daily_call_limit=1, max_audio_bytes=512_000)
    provider = GeminiDialogueProvider(
        project_id="sprout-gcp-proj",
        vertex_access_token="mock-token",
        auth_mode="vertex",
        transport=httpx.MockTransport(handler),
    )
    service = ChildSafeDialogueService(
        curriculum=store,
        external_provider=provider,
        budget_guard=guard,
    )

    # First call succeeds via Gemini
    res_1 = asyncio.run(
        service.handle_turn(
            DialogueTurnRequest(
                unit_id="unit_2_yummy_fruits",
                turn_index=1,
                child_utterance="Apple, please!",
            )
        )
    )
    assert cloud_calls == 1
    assert res_1.provider == "gemini_vertex_safe"
    assert res_1.budget_fallback is False
    assert guard.remaining_calls() == 0

    # Second call exceeds daily budget -> skips cloud and returns local curriculum reply
    res_2 = asyncio.run(
        service.handle_turn(
            DialogueTurnRequest(
                unit_id="unit_2_yummy_fruits",
                turn_index=2,
                child_utterance="Fish!",
            )
        )
    )
    assert cloud_calls == 1
    assert res_2.provider == "curriculum_local"
    assert res_2.budget_fallback is True
    assert res_2.stars >= 2
    assert len(res_2.viseme_timeline) >= 2


def test_gateway_bearer_auth_and_health_and_assets_serving(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    _clear_gateway_and_provider_env(monkeypatch)
    secret_token = "sg-relay-super-secret-token"
    monkeypatch.setenv("SPROUT_GATEWAY_TOKEN", secret_token)
    monkeypatch.setenv("SPROUT_GCP_DAILY_CALL_LIMIT", "15")
    monkeypatch.setenv("SPROUT_MAX_AUDIO_BYTES", "256000")

    store = CurriculumStore()
    guard = GCPBudgetGuard.from_env()

    def gemini_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "candidates": [
                    {"content": {"parts": [{"text": "Yay! Happy hello!"}]}}
                ]
            },
        )

    dlg_service = ChildSafeDialogueService(
        curriculum=store,
        external_provider=GeminiDialogueProvider(
            project_id="sprout-gcp-proj",
            vertex_access_token="mock-token",
            auth_mode="vertex",
            transport=httpx.MockTransport(gemini_handler),
        ),
        budget_guard=guard,
    )

    app = create_app(
        curriculum=store,
        dialogue_service=dlg_service,
        budget_guard=guard,
    )
    client = TestClient(app)

    # 1. /health stays anonymous, exposes daily quota telemetry, and NEVER leaks gateway token
    health = client.get("/health")
    assert health.status_code == 200
    health_data = health.json()
    assert health_data["status"] == "ok"
    assert health_data["gateway_auth_enabled"] is True
    assert health_data["assets_mounted"] is True
    assert secret_token not in health.text
    assert health_data["gcp_budget"]["timezone"] == "Asia/Shanghai"
    assert health_data["gcp_budget"]["daily_call_limit"] == 15
    assert health_data["gcp_budget"]["calls_used_today"] == 0
    assert health_data["gcp_budget"]["calls_remaining_today"] == 15
    assert health_data["gcp_budget"]["max_audio_bytes"] == 256_000

    # 2. /api/v1/* rejects missing or invalid Bearer tokens with 401
    assert client.get("/api/v1/phonemes").status_code == 401
    assert client.get("/api/v1/lessons", headers={"Authorization": "Bearer wrong-token"}).status_code == 401
    assert client.get("/api/v1/lessons", headers={"Authorization": f"Basic {secret_token}"}).status_code == 401
    assert (
        client.post(
            "/api/v1/assess-pronunciation",
            json={"target_word": "apple", "recognized_text": "apple"},
        ).status_code
        == 401
    )

    # 3. Valid Authorization: Bearer <token> passes through on /api/v1/*
    auth_headers = {"Authorization": f"Bearer {secret_token}"}
    assert client.get("/api/v1/phonemes", headers=auth_headers).status_code == 200
    assert client.get("/api/v1/lessons", headers=auth_headers).status_code == 200

    dlg_resp = client.post(
        "/api/v1/dialogue/turn",
        headers=auth_headers,
        json={
            "unit_id": "unit_1_hello_feelings",
            "turn_index": 1,
            "child_utterance": "Hello!",
        },
    )
    assert dlg_resp.status_code == 200
    assert dlg_resp.json()["provider"] == "gemini_vertex_safe"
    assert dlg_resp.json()["budget_fallback"] is False

    # /health now reflects 1 consumed cloud call and 14 remaining
    health_after = client.get("/health").json()
    assert health_after["gcp_budget"]["calls_used_today"] == 1
    assert health_after["gcp_budget"]["calls_remaining_today"] == 14

    # 4. /assets serves repository offline assets anonymously with zero GCP consumption
    asset_readme = client.get("/assets/README.md")
    assert asset_readme.status_code == 200
    assert "Offline-First" in asset_readme.text
    assert client.get("/health").json()["gcp_budget"]["calls_used_today"] == 1

    # 5. Custom assets_dir serving check (e.g. teacher/card static files)
    custom_assets = tmp_path / "assets"
    (custom_assets / "teacher").mkdir(parents=True)
    (custom_assets / "teacher" / "miss_sprout.txt").write_text("offline-teacher-art", encoding="utf-8")
    custom_app = create_app(gateway_token="", assets_dir=custom_assets)
    custom_client = TestClient(custom_app)

    # Without gateway token configured, /api/v1/* allows local dev access
    assert custom_client.get("/api/v1/phonemes").status_code == 200
    assert custom_client.get("/health").json()["gateway_auth_enabled"] is False
    teacher_asset = custom_client.get("/assets/teacher/miss_sprout.txt")
    assert teacher_asset.status_code == 200
    assert teacher_asset.text == "offline-teacher-art"
