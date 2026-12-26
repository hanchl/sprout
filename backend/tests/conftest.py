from __future__ import annotations

import base64
import importlib.util
import json
import sys
from pathlib import Path
from typing import Any

import httpx
import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
SAMPLE_WAV_B64 = base64.b64encode(b"RIFF\x24\x00\x00\x00WAVEfmt \x10\x00\x00\x00").decode("ascii")

SPROUT_ENV_KEYS: tuple[str, ...] = (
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
    "SPROUT_LLM_BASE_URL",
    "SPROUT_LLM_MODEL",
)


def clear_sprout_env(monkeypatch: pytest.MonkeyPatch) -> None:
    """Clear all Sprout gateway, budget, and cloud provider environment variables."""
    for key in SPROUT_ENV_KEYS:
        monkeypatch.delenv(key, raising=False)


def load_script_module(module_name: str, script_path: Path) -> Any:
    """Dynamically load a standalone script from `scripts/` for unit testing."""
    spec = importlib.util.spec_from_file_location(module_name, script_path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def make_pronunciation_ok_response(
    recognized: str = "thanks",
    score: float = 90.0,
) -> httpx.Response:
    """Build a valid Gemini JSON candidate response for pronunciation assessment tests."""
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
