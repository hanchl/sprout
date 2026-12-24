from __future__ import annotations

import asyncio
import importlib.util
import json
import sys
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app.curriculum import CurriculumStore
from app.main import create_app
from app.models import ALL_VISEME_IDS

REPO_ROOT = Path(__file__).resolve().parents[2]
AUDIO_DIR = REPO_ROOT / "assets" / "audio"
MANIFEST_PATH = AUDIO_DIR / "manifest.json"
SCRIPT_PATH = REPO_ROOT / "scripts" / "generate_lesson_audio.py"


def _load_generator_module() -> Any:
    spec = importlib.util.spec_from_file_location("generate_lesson_audio", SCRIPT_PATH)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def test_offline_audio_manifest_covers_all_units_words_and_dialogues() -> None:
    assert MANIFEST_PATH.is_file(), "assets/audio/manifest.json must be generated"
    manifest = json.loads(MANIFEST_PATH.read_text(encoding="utf-8"))

    assert manifest["engine"] == "edge"
    assert manifest["voice"] == "en-US-AnaNeural"
    assert manifest["generated_at"].endswith("Z")

    items: dict[str, dict[str, Any]] = manifest["items"]
    store = CurriculumStore()
    known_visemes = set(ALL_VISEME_IDS)

    expected_ids: set[str] = set()
    for unit in store.curriculum_catalog.units:
        for word in unit.words:
            expected_ids.add(f"word:{word.word_id}:normal")
            expected_ids.add(f"word:{word.word_id}:slow")
            expected_ids.add(f"sentence:{word.word_id}")
        for turn in unit.dialogue_turns:
            expected_ids.add(f"dialogue:{unit.unit_id}:turn_{turn.turn_index}")

    assert expected_ids.issubset(set(items.keys()))
    assert manifest["track_count"] == len(items)
    assert len(items) == 54  # 15*2 words + 15 sentences + 9 dialogue prompts

    total_disk_bytes = 0
    for audio_id in expected_ids:
        entry = items[audio_id]
        assert entry["url"].startswith("/assets/audio/")
        assert entry["url"].endswith(".mp3")
        assert entry["duration_ms"] > 0
        assert entry["focus_viseme_id"] in known_visemes

        mp3_path = AUDIO_DIR / entry["relative_path"]
        assert mp3_path.is_file(), f"Missing MP3 file for {audio_id}: {mp3_path}"
        raw = mp3_path.read_bytes()
        assert len(raw) > 500, f"MP3 file too small/empty for {audio_id}"
        assert len(raw) == entry["file_size_bytes"]
        # Valid MPEG sync word (0xFF 0xE0..) or ID3v2 header
        assert (raw[0] == 0xFF and (raw[1] & 0xE0) == 0xE0) or raw[:3] == b"ID3"
        total_disk_bytes += len(raw)

        # Verify millisecond viseme timeline integrity
        timeline = entry["viseme_timeline"]
        assert len(timeline) >= 1
        last_start = -1
        for cue in timeline:
            assert cue["start_ms"] >= last_start
            assert cue["duration_ms"] > 0
            assert cue["viseme_id"] in known_visemes
            assert 0.0 < cue["intensity"] <= 1.0
            last_start = cue["start_ms"]

    # Keep total offline audio bundle lightweight (< 5 MB)
    assert 100_000 < total_disk_bytes < 5_000_000


def test_audio_static_assets_anonymous_and_api_manifest_bearer_protected(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    token = "sg-audio-test-token"
    monkeypatch.setenv("SPROUT_GATEWAY_TOKEN", token)

    app = create_app(gateway_token=token)
    client = TestClient(app)

    # 1. Static /assets/audio/manifest.json & MP3s are served anonymously with 200 (0 latency, 0 GCP cost)
    static_manifest = client.get("/assets/audio/manifest.json")
    assert static_manifest.status_code == 200
    data = static_manifest.json()
    sample_url = data["items"]["word:u1_thanks:slow"]["url"]

    mp3_resp = client.get(sample_url)
    assert mp3_resp.status_code == 200
    assert len(mp3_resp.content) > 500

    # 2. Protected /api/v1/audio-manifest requires Bearer token when configured
    assert client.get("/api/v1/audio-manifest").status_code == 401
    api_manifest = client.get(
        "/api/v1/audio-manifest",
        headers={"Authorization": f"Bearer {token}"},
    )
    assert api_manifest.status_code == 200
    assert api_manifest.json()["track_count"] == 54

    # 3. Upgraded Safari HTML preview references offline manifest, WAV recording, sunflower theme & Bearer auth
    preview = client.get("/")
    assert preview.status_code == 200
    assert "/assets/audio/manifest.json" in preview.text
    assert "sprout_gateway_token" in preview.text
    assert "audio/wav" in preview.text
    assert "sunflowerHeadGroup" in preview.text


def test_generate_lesson_audio_viseme_alignment_and_incremental_skip(tmp_path: Path) -> None:
    gen = _load_generator_module()
    valid_visemes = set(ALL_VISEME_IDS)
    word_lookup = {
        "thanks": ["TH_TONGUE", "AE_BIG_OPEN", "S_Z_TEETH"],
        "fish": ["F_V_BITE", "EE_WIDE_SMILE", "SH_CH_FUNNEL"],
    }

    # 1. Single-word alignment distributes curated viseme_sequence across WordBoundary window
    wb_single = [gen.WordBoundary(text="thanks", start_ms=100, duration_ms=600)]
    cues_single = gen.align_viseme_timeline(
        text="thanks",
        word_boundaries=wb_single,
        focus_viseme_id="TH_TONGUE",
        word_viseme_lookup=word_lookup,
        valid_visemes=valid_visemes,
        hint_viseme_sequence=("TH_TONGUE", "AE_BIG_OPEN", "S_Z_TEETH"),
        is_single_word=True,
        audio_duration_ms=900,
    )
    assert [c["viseme_id"] for c in cues_single] == ["TH_TONGUE", "AE_BIG_OPEN", "S_Z_TEETH"]
    assert cues_single[0]["start_ms"] == 100
    assert sum(c["duration_ms"] for c in cues_single) == 600
    assert cues_single[0]["intensity"] == 1.0

    # 2. Multi-word sentence alignment maps real WordBoundaries monotonically
    wb_sentence = [
        gen.WordBoundary(text="Thanks", start_ms=80, duration_ms=420),
        gen.WordBoundary(text="my", start_ms=540, duration_ms=180),
        gen.WordBoundary(text="friend", start_ms=760, duration_ms=440),
    ]
    cues_sent = gen.align_viseme_timeline(
        text="Thanks, my friend!",
        word_boundaries=wb_sentence,
        focus_viseme_id="TH_TONGUE",
        word_viseme_lookup=word_lookup,
        valid_visemes=valid_visemes,
        is_single_word=False,
        audio_duration_ms=1400,
    )
    assert len(cues_sent) >= 4
    assert cues_sent[0]["viseme_id"] == "TH_TONGUE"
    assert all(c["viseme_id"] in valid_visemes for c in cues_sent)
    assert all(cues_sent[i]["start_ms"] <= cues_sent[i + 1]["start_ms"] for i in range(len(cues_sent) - 1))

    # 3. Empty boundaries fallback still yields valid non-empty timeline
    cues_fallback = gen.align_viseme_timeline(
        text="Little fish swim",
        word_boundaries=[],
        focus_viseme_id="F_V_BITE",
        word_viseme_lookup=word_lookup,
        valid_visemes=valid_visemes,
        is_single_word=False,
        audio_duration_ms=1200,
    )
    assert len(cues_fallback) >= 3
    assert all(c["viseme_id"] in valid_visemes and c["duration_ms"] > 0 for c in cues_fallback)

    # 4. End-to-end incremental skip with a mock synthesizer (zero network calls)
    class _MockTTS:
        engine_name = "edge"

        def __init__(self) -> None:
            self.calls = 0

        async def synthesize(self, text: str, voice: str, rate: str) -> Any:
            self.calls += 1
            # Minimal valid-looking MPEG frame bytes
            fake_mp3 = b"\xff\xf3\x64\xc4" + (b"\x00" * 140)
            return gen.SynthesisResult(
                audio_bytes=fake_mp3,
                word_boundaries=[gen.WordBoundary(text=text.split()[0], start_ms=50, duration_ms=300)],
            )

    mock_tts = _MockTTS()
    out_dir = tmp_path / "audio"
    manifest_1 = asyncio.run(
        gen.generate_all_audio(
            curriculum_dir=REPO_ROOT / "curriculum",
            output_dir=out_dir,
            engine="edge",
            voice="en-US-AnaNeural",
            force=False,
            synthesizer=mock_tts,
        )
    )
    assert manifest_1["track_count"] == 54
    assert mock_tts.calls == 54

    # Second run without --force skips all 54 tracks!
    asyncio.run(
        gen.generate_all_audio(
            curriculum_dir=REPO_ROOT / "curriculum",
            output_dir=out_dir,
            engine="edge",
            voice="en-US-AnaNeural",
            force=False,
            synthesizer=mock_tts,
        )
    )
    assert mock_tts.calls == 54

    # Third run with --force regenerates all 54 tracks
    asyncio.run(
        gen.generate_all_audio(
            curriculum_dir=REPO_ROOT / "curriculum",
            output_dir=out_dir,
            engine="edge",
            voice="en-US-AnaNeural",
            force=True,
            synthesizer=mock_tts,
        )
    )
    assert mock_tts.calls == 108

    # Kokoro extension hook exists and raises clear NotImplementedError
    kokoro = gen.build_synthesizer("kokoro")
    with pytest.raises(NotImplementedError):
        asyncio.run(kokoro.synthesize("hello", voice="af_heart", rate="-12%"))
