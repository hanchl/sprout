from __future__ import annotations

import importlib.util
import json
import struct
import sys
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app.curriculum import CurriculumStore
from app.main import create_app

REPO_ROOT = Path(__file__).resolve().parents[2]
ASSETS_DIR = REPO_ROOT / "assets"
MANIFEST_PATH = ASSETS_DIR / "manifest.json"
SYNC_SCRIPT_PATH = REPO_ROOT / "scripts" / "sync_drive_assets.py"

EXPECTED_TEACHER_FILES = [
    "teacher/teacher_sunny_sprout.png",
    "teacher/teacher_expressions_sheet.png",
]
EXPECTED_ANIMATION_FILES = [
    "animations/reward_sun_burst.gif",
]
EXPECTED_BGM_FILES = [
    "bgm/garden_classroom_bgm.mp3",
    "bgm/sfx_sun_collect.mp3",
    "bgm/sfx_leaf_wiggle_try_again.mp3",
]
EXPECTED_EXPRESSION_SPRITES = [
    "teacher/expressions/idle.png",
    "teacher/expressions/listening.png",
    "teacher/expressions/cheering.png",
    "teacher/expressions/viseme_ae.png",
    "teacher/expressions/viseme_th.png",
    "teacher/expressions/viseme_f.png",
]


def _load_sync_module() -> Any:
    spec = importlib.util.spec_from_file_location("sync_drive_assets", SYNC_SCRIPT_PATH)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def _expected_21_asset_paths() -> list[str]:
    store = CurriculumStore()
    card_paths = [
        f"cards/{word.word_id}.png"
        for unit in store.curriculum_catalog.units
        for word in unit.words
    ]
    assert len(card_paths) == 15
    paths = EXPECTED_TEACHER_FILES + card_paths + EXPECTED_ANIMATION_FILES + EXPECTED_BGM_FILES
    assert len(paths) == 21
    return paths


def _assert_valid_binary_header(path: Path, raw: bytes) -> None:
    ext = path.suffix.lower()
    if ext == ".png":
        assert len(raw) >= 24, f"PNG too small: {path}"
        assert raw[:8] == b"\x89PNG\r\n\x1a\n", f"Invalid PNG magic: {path}"
        assert raw[12:16] == b"IHDR", f"Missing PNG IHDR: {path}"
        width, height = struct.unpack(">II", raw[16:24])
        assert width > 0 and height > 0, f"Invalid PNG dimensions: {path}"
    elif ext == ".gif":
        assert len(raw) >= 10, f"GIF too small: {path}"
        assert raw[:6] in (b"GIF87a", b"GIF89a"), f"Invalid GIF magic: {path}"
        width, height = struct.unpack("<HH", raw[6:10])
        assert width > 0 and height > 0, f"Invalid GIF dimensions: {path}"
    elif ext == ".mp3":
        assert len(raw) > 1000, f"MP3 too small: {path}"
        has_id3 = raw[:3] == b"ID3"
        has_sync = raw[0] == 0xFF and (raw[1] & 0xE0) == 0xE0
        assert has_id3 or has_sync, f"Invalid MP3 header: {path}"
    else:
        raise AssertionError(f"Unexpected asset extension: {path}")


def test_all_21_drive_assets_and_sliced_expressions_exist_with_valid_headers() -> None:
    assert MANIFEST_PATH.is_file(), "assets/manifest.json must exist"
    manifest_text = MANIFEST_PATH.read_text(encoding="utf-8")
    # Ensure zero OAuth secrets or private Drive folder IDs ever leak into manifest.json
    for forbidden in ("refresh_token", "client_secret", "access_token", "client_id", "source_folder_id"):
        assert forbidden not in manifest_text

    manifest = json.loads(manifest_text)
    assert manifest["asset_count"] == 21
    assert set(manifest["categories"]) == {"teacher", "cards", "animations", "bgm"}

    expected_paths = _expected_21_asset_paths()
    items = manifest["items"]
    assert set(expected_paths).issubset(set(items.keys()))

    for rel_path in expected_paths:
        disk_path = ASSETS_DIR / rel_path
        assert disk_path.is_file(), f"Missing synced Drive asset: {disk_path}"
        raw = disk_path.read_bytes()
        _assert_valid_binary_header(disk_path, raw)

        entry = items[rel_path]
        assert entry["url"] == f"/assets/{rel_path}"
        assert entry["file_size_bytes"] == len(raw)
        assert entry["format_valid"] is True

    # Verify the 6 sliced expression sprites from teacher_expressions_sheet.png
    for rel_path in EXPECTED_EXPRESSION_SPRITES:
        disk_path = ASSETS_DIR / rel_path
        assert disk_path.is_file(), f"Missing sliced expression sprite: {disk_path}"
        raw = disk_path.read_bytes()
        _assert_valid_binary_header(disk_path, raw)
        width, height = struct.unpack(">II", raw[16:24])
        assert width == 416 and height == 416


def test_all_21_drive_assets_served_http_200_via_fastapi_assets(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    token = "sg-drive-assets-test-token"
    monkeypatch.setenv("SPROUT_GATEWAY_TOKEN", token)

    app = create_app(gateway_token=token)
    client = TestClient(app)

    # Manifest and all 21 assets + 6 sliced expressions return HTTP 200 anonymously via /assets
    manifest_resp = client.get("/assets/manifest.json")
    assert manifest_resp.status_code == 200
    assert manifest_resp.json()["asset_count"] == 21

    for rel_path in _expected_21_asset_paths() + EXPECTED_EXPRESSION_SPRITES:
        resp = client.get(f"/assets/{rel_path}")
        assert resp.status_code == 200, f"Expected HTTP 200 for /assets/{rel_path}"
        assert len(resp.content) > 0
        _assert_valid_binary_header(Path(rel_path), resp.content)

    # Preview HTML references real teacher art, expression sprites, word cards, reward gif, and BGM/SFX
    preview = client.get("/")
    assert preview.status_code == 200
    for expected_ref in (
        "/assets/teacher/teacher_sunny_sprout.png",
        "/assets/teacher/expressions/listening.png",
        "/assets/teacher/expressions/cheering.png",
        "/assets/teacher/expressions/viseme_th.png",
        "/assets/cards/",
        "/assets/animations/reward_sun_burst.gif",
        "/assets/bgm/garden_classroom_bgm.mp3",
        "/assets/bgm/sfx_sun_collect.mp3",
        "/assets/bgm/sfx_leaf_wiggle_try_again.mp3",
        "bgmToggleBtn",
    ):
        assert expected_ref in preview.text, f"Missing preview reference: {expected_ref}"


def test_sync_drive_assets_header_validator_rejects_corrupt_files(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    mod = _load_sync_module()
    assert mod.validate_asset_bytes("bad.png", b"not-a-png")["valid"] is False
    assert mod.validate_asset_bytes("bad.gif", b"not-a-gif")["valid"] is False
    assert mod.validate_asset_bytes("bad.mp3", b"tiny")["valid"] is False
    assert mod.validate_asset_bytes("ok.mp3", b"ID3" + (b"\x00" * 300))["valid"] is True

    monkeypatch.delenv("SPROUT_DRIVE_FOLDER_ID", raising=False)
    with pytest.raises(ValueError, match="SPROUT_DRIVE_FOLDER_ID"):
        mod.sync_drive_assets(folder_id="")


def test_ipad_preview_has_live2d_face_mouth_overlay_and_analyser_lipsync() -> None:
    app = create_app(gateway_token="")
    client = TestClient(app)

    preview = client.get("/")
    assert preview.status_code == 200
    html = preview.text

    # 1. Live2D-style face mouth overlay + feathered skin patch + blink + multi-stage strip
    for marker in (
        "teacherFaceMouthOverlay",
        "teacherFaceMouthGroup",
        "faceMouthFeatherMask",
        "teacherFaceBlinkOverlay",
        "wordStageStrip",
        "mouthDemoBtn",
        "left: 50.4%",
        "top: 40.4%",
        "rotate(-6deg)",
        "#fdd853",
        "#f5bd43",
        "#5a3318",
        "#7a2431",
        "#ff8fa3",
    ):
        assert marker in html, f"Missing Live2D mouth overlay marker: {marker}"

    # 2. Dual-driven AnalyserNode RMS + 60fps parametric lerp engine covering all 10 visemes
    for marker in (
        "createAnalyser",
        "createMediaElementSource",
        "getByteTimeDomainData",
        "ensureSpeechAnalyserConnected",
        "sampleSpeechAnalyserRms",
        "buildParametricMouthSvg",
        "VISEME_POSES",
        "AE_BIG_OPEN",
        "TH_TONGUE",
        "F_V_BITE",
        "OO_ROUND_LIPS",
        "EE_WIDE_SMILE",
        "M_B_P_CLOSED",
        "L_TIP_UP",
        "S_Z_TEETH",
        "R_CURL",
        "SH_CH_FUNNEL",
    ):
        assert marker in html, f"Missing dual-driven lip-sync marker: {marker}"
