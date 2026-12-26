from __future__ import annotations

import importlib.util
import io
import json
import os
import re
import stat
import struct
import subprocess
import sys
import urllib.request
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


def test_sync_drive_assets_refreshes_both_token_and_access_token_keys(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    mod = _load_sync_module()
    token_file = tmp_path / "token.json"
    token_file.write_text(
        json.dumps(
            {
                "token": "expired-token-a",
                "access_token": "expired-token-a",
                "refresh_token": "mock-refresh-token",
                "client_id": "mock-client-id",
                "client_secret": "mock-client-secret",
                "expiry": "2020-01-01T00:00:00Z",
            }
        ),
        encoding="utf-8",
    )

    class FakeRefreshResp:
        def __enter__(self) -> FakeRefreshResp:
            return self

        def __exit__(self, *args: object) -> None:
            return None

        def read(self) -> bytes:
            return json.dumps({"access_token": "fresh-oauth-token-999", "expires_in": 3600}).encode("utf-8")

    monkeypatch.setattr(urllib.request, "urlopen", lambda req, timeout=60.0: FakeRefreshResp())

    client = mod.GoogleDriveClient(token_path=token_file)
    resolved = client._get_access_token()
    assert resolved == "fresh-oauth-token-999"

    saved = json.loads(token_file.read_text(encoding="utf-8"))
    assert saved["token"] == "fresh-oauth-token-999"
    assert saved["access_token"] == "fresh-oauth-token-999"
    assert stat.S_IMODE(os.stat(token_file).st_mode) == 0o600


def test_sync_drive_assets_sanitizes_slashes_and_blocks_path_traversal(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    mod = _load_sync_module()

    for unsafe in ("", ".", "..", "../escape.png", "../../etc/passwd", "sub/../escape.png", "\x00"):
        with pytest.raises(ValueError):
            mod.sanitize_drive_entry_name(unsafe)

    assert mod.sanitize_drive_entry_name("Garden/Card.png") == "Garden_Card.png"
    assert mod.sanitize_drive_entry_name("Garden\\Card.png") == "Garden_Card.png"

    valid_png = (ASSETS_DIR / "teacher" / "teacher_sunny_sprout.png").read_bytes()

    class FakeDriveClientTraversal:
        def __init__(self, token_path: Path, timeout_sec: float = 60.0) -> None:
            pass

        def list_children(self, folder_id: str) -> list[dict[str, Any]]:
            if folder_id == "root-id":
                return [{"id": "cards-id", "name": "cards", "mimeType": mod.FOLDER_MIME}]
            return [{"id": "evil-id", "name": "../../outside.png", "mimeType": "image/png"}]

        def download_file(self, file_id: str) -> bytes:
            return valid_png

    monkeypatch.setattr(mod, "GoogleDriveClient", FakeDriveClientTraversal)
    out_dir = tmp_path / "synced_assets"
    with pytest.raises(ValueError, match="Unsafe"):
        mod.sync_drive_assets(folder_id="root-id", output_dir=out_dir, categories=("cards",))
    assert not (tmp_path / "outside.png").exists()

    class FakeDriveClientSlashTitle:
        def __init__(self, token_path: Path, timeout_sec: float = 60.0) -> None:
            pass

        def list_children(self, folder_id: str) -> list[dict[str, Any]]:
            if folder_id == "root-id":
                return [{"id": "cards-id", "name": "cards", "mimeType": mod.FOLDER_MIME}]
            return [{"id": "slash-id", "name": "unit1/hello.png", "mimeType": "image/png"}]

        def download_file(self, file_id: str) -> bytes:
            return valid_png

    monkeypatch.setattr(mod, "GoogleDriveClient", FakeDriveClientSlashTitle)
    manifest = mod.sync_drive_assets(folder_id="root-id", output_dir=out_dir, categories=("cards",))
    assert "cards/unit1_hello.png" in manifest["items"]
    assert (out_dir / "cards" / "unit1_hello.png").is_file()
    assert not (out_dir / "cards" / "unit1").exists()


def test_ipad_preview_inline_js_runtime_audio_resume_mic_race_and_error_handling() -> None:
    html_path = REPO_ROOT / "backend" / "app" / "static" / "ipad-preview" / "index.html"
    html = html_path.read_text(encoding="utf-8")
    scripts = re.findall(r"<script>(.*?)</script>", html, flags=re.S)
    assert len(scripts) == 1
    inline_js = scripts[0].replace("bootstrap();", "// bootstrap suppressed for unit harness")

    harness = """
const assert = require("node:assert");

function makeEl(id) {
  return {
    id,
    textContent: "",
    innerHTML: "",
    value: "",
    src: "",
    checked: false,
    paused: true,
    volume: 1,
    currentTime: 0,
    dataset: {},
    style: { display: "", width: "0%", transform: "", setProperty() {} },
    classList: {
      _set: new Set(),
      add(...xs) { xs.forEach(x => this._set.add(x)); },
      remove(...xs) { xs.forEach(x => this._set.delete(x)); },
      toggle(x, force) {
        const on = force === undefined ? !this._set.has(x) : Boolean(force);
        if (on) this._set.add(x); else this._set.delete(x);
      },
      contains(x) { return this._set.has(x); }
    },
    listeners: {},
    addEventListener(ev, fn) {
      this.listeners[ev] = this.listeners[ev] || [];
      this.listeners[ev].push(fn);
    },
    dispatch(ev, arg = { preventDefault() {} }) {
      (this.listeners[ev] || []).forEach(fn => fn(arg));
    },
    play() { this.paused = false; return Promise.resolve(); },
    pause() { this.paused = true; },
    appendChild() {},
    querySelector() { return makeEl("child"); },
    getBoundingClientRect() { return { left: 0, bottom: 0, width: 100 }; },
    remove() {}
  };
}

const elements = new Map();
function getEl(id) {
  if (!elements.has(id)) elements.set(id, makeEl(id));
  return elements.get(id);
}

let fakeNow = 1000;
global.performance = { now: () => fakeNow };
global.localStorage = { getItem: () => null, setItem() {}, removeItem() {} };
global.requestAnimationFrame = () => 1;
global.Image = class { set src(_) {} };

let resumeCalls = [];
class FakeAudioContext {
  constructor() {
    this.state = "running";
    this.sampleRate = 16000;
    this.currentTime = 0;
    this.destination = {};
  }
  resume() {
    resumeCalls.push(this.state);
    this.state = "running";
    return Promise.resolve();
  }
  close() {
    this.state = "closed";
    return Promise.resolve();
  }
  createMediaElementSource() { return { connect() {} }; }
  createAnalyser() { return { fftSize: 512, smoothingTimeConstant: 0.5, connect() {}, getByteTimeDomainData() {} }; }
  createMediaStreamSource() { return { connect() {}, disconnect() {} }; }
  createScriptProcessor() { return { connect() {}, disconnect() {}, onaudioprocess: null }; }
  createGain() { return { gain: { setValueAtTime() {}, setTargetAtTime() {} }, connect() {} }; }
  createBufferSource() { return { connect() {}, start() {}, stop() {}, disconnect() {} }; }
}

let gumCalls = 0;
let pendingGumResolvers = [];
let createdTracks = [];

global.window = global;
global.window.AudioContext = FakeAudioContext;
Object.defineProperty(globalThis, "navigator", {
  configurable: true,
  value: {
    mediaDevices: {
      getUserMedia() {
        gumCalls += 1;
        return new Promise((resolve) => {
          pendingGumResolvers.push(() => {
            const track = { stopped: false, stop() { this.stopped = true; } };
            createdTracks.push(track);
            resolve({ getTracks: () => [track] });
          });
        });
      }
    }
  }
});
global.document = {
  hidden: false,
  body: makeEl("body"),
  getElementById: getEl,
  querySelectorAll: () => [],
  createElement: (tag) => makeEl(tag),
  addEventListener() {}
};

let nextFetchImpl = async () => ({ ok: true, status: 200, json: async () => ({}) });
global.fetch = (...args) => nextFetchImpl(...args);

""" + inline_js + """

(async () => {
  state.units = [{
    unit_id: "unit_1_hello_feelings",
    title_zh: "你好",
    words: [{ word_id: "u1_thanks", word: "thanks", primary_viseme_id: "TH_TONGUE", viseme_sequence: ["TH_TONGUE"] }],
    dialogue_turns: [{ turn_index: 1, teacher_prompt_en: "Hi!", teacher_prompt_zh: "你好", sample_child_replies: ["Hello!"] }]
  }];

  // 1) [B033] Both 'suspended' AND WebKit 'interrupted' AudioContext states must trigger resume()
  ensureSpeechAnalyserConnected();
  speechAnalyser.ctx.state = "interrupted";
  resumeCalls = [];
  ensureSpeechAnalyserConnected();
  assert.deepStrictEqual(resumeCalls, ["interrupted"], "B033: interrupted AudioContext must call resume()");

  speechAnalyser.ctx.state = "suspended";
  resumeCalls = [];
  ensureSpeechAnalyserConnected();
  assert.deepStrictEqual(resumeCalls, ["suspended"], "B033: suspended AudioContext must call resume()");

  // 2a) [B032] Double-tap during pending getUserMedia must not call getUserMedia twice and must stop tracks
  gumCalls = 0;
  pendingGumResolvers = [];
  createdTracks = [];
  const mic = getEl("micRecordBtn");
  mic.dispatch("pointerdown");
  assert.strictEqual(rec.isStarting, true);
  assert.strictEqual(gumCalls, 1);

  // Second pointerdown while getUserMedia is still pending cancels pending start instead of leaking stream
  mic.dispatch("pointerdown");
  assert.strictEqual(gumCalls, 1, "B032: second tap must not spawn second getUserMedia");
  pendingGumResolvers.shift()();
  await new Promise(r => setTimeout(r, 10));
  assert.strictEqual(rec.isStarting, false);
  assert.strictEqual(rec.isRecording, false);
  assert.strictEqual(createdTracks.length, 1);
  assert.strictEqual(createdTracks[0].stopped, true, "B032: cancelled stream track must be stopped immediately");

  // 2b) [B032] Press-and-hold (>=380ms) released before getUserMedia resolves must stop tracks immediately
  gumCalls = 0;
  pendingGumResolvers = [];
  createdTracks = [];
  fakeNow = 2000;
  mic.dispatch("pointerdown");
  fakeNow = 2450; // 450ms hold >= 380ms
  mic.dispatch("pointerup");
  pendingGumResolvers.shift()();
  await new Promise(r => setTimeout(r, 10));
  assert.strictEqual(rec.isRecording, false, "B032: early press-and-hold release must not start 6s recording");
  assert.strictEqual(createdTracks[0].stopped, true, "B032: early press-and-hold release must stop MediaStream track");

  // 2c) [B032] Direct stopRealRecordingAndSubmit() while getUserMedia is pending also stops MediaStream track
  gumCalls = 0;
  pendingGumResolvers = [];
  createdTracks = [];
  startRealRecording();
  assert.strictEqual(rec.isStarting, true);
  await stopRealRecordingAndSubmit();
  pendingGumResolvers.shift()();
  await new Promise(r => setTimeout(r, 10));
  assert.strictEqual(rec.isStarting, false);
  assert.strictEqual(rec.isRecording, false);
  assert.strictEqual(createdTracks[0].stopped, true, "B032: stopRealRecordingAndSubmit during pending start must stop track");

  // 3) [B034] Error fallback on assess-pronunciation hides stale sun/score/tip, and submitDialogue catches rejections
  getEl("fbSunBonus").textContent = "+75 ☀️ 阳光";
  getEl("fbScore").textContent = "得分 95";
  nextFetchImpl = async () => ({ ok: false, status: 502, json: async () => ({}) });
  await submitPronunciationPayload({ target_word: "thanks" });
  assert.strictEqual(getEl("fbSunBonus").textContent, "");
  assert.strictEqual(getEl("fbSunBonus").style.display, "none");
  assert.strictEqual(getEl("fbScore").textContent, "");
  assert.strictEqual(getEl("fbScore").style.display, "none");
  assert.strictEqual(getEl("fbTipBox").style.display, "none");

  nextFetchImpl = async () => { throw new Error("offline"); };
  await submitDialogue("Hello!");
  assert.strictEqual(getEl("dlgSunBonus").style.display, "none");
  assert.strictEqual(getEl("dlgNextBtn").style.display, "none");
  assert.strictEqual(getEl("dlgFeedback").classList.contains("visible"), true);
  assert.strictEqual(state.dlgSubmitting, false);
})().catch((err) => {
  console.error(err);
  process.exit(1);
});
"""
    res = subprocess.run(
        ["node", "-e", harness],
        capture_output=True,
        text=True,
        check=False,
    )
    assert res.returncode == 0, f"Node runtime harness failed:\nSTDOUT:\n{res.stdout}\nSTDERR:\n{res.stderr}"
