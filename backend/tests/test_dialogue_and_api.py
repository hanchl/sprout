from __future__ import annotations

import asyncio

from fastapi.testclient import TestClient

from app.curriculum import CurriculumStore
from app.main import create_app
from app.models import ALL_VISEME_IDS, DialogueTurnRequest, DialogueTurnScript, LessonUnit
from app.services.dialogue import ChildSafeDialogueService, build_viseme_timeline, enforce_child_safe_reply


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


def test_enforce_child_safe_reply_limits_length() -> None:
    long_text = " ".join(["wonderful"] * 20)
    assert enforce_child_safe_reply(long_text, fallback_en="Great job!") == "Great job!"
    assert enforce_child_safe_reply("Yay! Red apple!", fallback_en="Great job!") == "Yay! Red apple!"
    assert len(build_viseme_timeline("Hello happy apple!", "AE_BIG_OPEN")) >= 3


def test_fastapi_endpoints_and_ipad_preview_page() -> None:
    app = create_app()
    client = TestClient(app)

    # Health check
    health = client.get("/health")
    assert health.status_code == 200
    health_json = health.json()
    assert health_json["status"] == "ok"
    assert health_json["visemes_loaded"] == 10
    assert health_json["units_loaded"] == 3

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
