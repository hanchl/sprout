from __future__ import annotations

import asyncio
import base64
import json

import httpx
import pytest

from app.curriculum import CurriculumStore
from app.models import MouthMetricsInput, PronunciationAssessRequest
from app.services.pronunciation import (
    AzureSpeechAssessor,
    GeminiAudioPronunciationAssessor,
    HeuristicLocalAssessor,
    build_pronunciation_assessor,
    evaluate_mouth_metrics,
)

SAMPLE_WAV_B64 = base64.b64encode(b"RIFF\x24\x00\x00\x00WAVEfmt \x10\x00\x00\x00").decode("ascii")


def _clear_provider_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for key in (
        "SPROUT_GCP_DAILY_CALL_LIMIT",
        "SPROUT_MAX_AUDIO_BYTES",
        "SPROUT_PRONUNCIATION_PROVIDER",
        "GOOGLE_CLOUD_PROJECT",
        "GOOGLE_CLOUD_LOCATION",
        "VERTEX_ACCESS_TOKEN",
        "GEMINI_API_KEY",
        "SPROUT_GEMINI_MODEL",
        "SPROUT_GEMINI_FALLBACK_MODELS",
        "AZURE_SPEECH_KEY",
        "AZURE_SPEECH_REGION",
    ):
        monkeypatch.delenv(key, raising=False)


def test_mouth_geometry_evaluator_rewards_target_and_relaxes_vision_2d() -> None:
    store = CurriculumStore()
    th_spec = store.get_viseme("TH_TONGUE")
    ae_spec = store.get_viseme("AE_BIG_OPEN")

    ideal_th = MouthMetricsInput(jawOpen=0.25, tongueOut=0.65, tracking_mode="arkit_truedepth")
    missed_th = MouthMetricsInput(jawOpen=0.20, tongueOut=0.0, tracking_mode="arkit_truedepth")
    vision_2d_th = MouthMetricsInput(jawOpen=0.25, tongueOut=0.0, tracking_mode="vision_2d_fallback")

    assert evaluate_mouth_metrics(ideal_th, th_spec) == 1.0
    assert evaluate_mouth_metrics(missed_th, th_spec) < 0.65
    # Vision 2D cannot measure deep tongueOut, so it gently relaxes tongueOut weight
    assert evaluate_mouth_metrics(vision_2d_th, th_spec) > 0.85

    ideal_ae = MouthMetricsInput(jawOpen=0.78, mouthSmile=0.45, tracking_mode="arkit_truedepth")
    small_ae = MouthMetricsInput(jawOpen=0.10, mouthSmile=0.10, tracking_mode="arkit_truedepth")
    assert evaluate_mouth_metrics(ideal_ae, ae_spec) == 1.0
    assert evaluate_mouth_metrics(small_ae, ae_spec) < 0.5


def test_heuristic_assessor_gives_three_stars_on_clear_pronunciation() -> None:
    store = CurriculumStore()
    assessor = HeuristicLocalAssessor(store)

    req = PronunciationAssessRequest(
        target_word="thanks",
        recognized_text="thanks",
        mouth_metrics=MouthMetricsInput(jawOpen=0.25, tongueOut=0.68),
    )
    res = asyncio.run(assessor.assess(req))

    assert res.provider == "heuristic_local"
    assert res.stars == 3
    assert res.overall_score >= 85.0
    assert res.focus_viseme_id == "TH_TONGUE"
    assert res.mouth_tip_zh == store.get_viseme("TH_TONGUE").kid_cue_zh


def test_heuristic_assessor_maps_l1_substitution_to_viseme_with_positive_feedback() -> None:
    store = CurriculumStore()
    assessor = HeuristicLocalAssessor(store)

    # Classic 6yo Chinese learner pitfall: "thanks" pronounced as "sanks" without tongue protrusion
    req = PronunciationAssessRequest(
        target_word="thanks",
        recognized_text="sanks",
        mouth_metrics=MouthMetricsInput(jawOpen=0.18, tongueOut=0.0),
    )
    res = asyncio.run(assessor.assess(req))

    assert res.focus_viseme_id == "TH_TONGUE"
    assert 1 <= res.stars <= 2
    assert any(p.viseme_id == "TH_TONGUE" and p.needs_mouth_focus for p in res.phoneme_scores)
    # Positive-only guarantee: no harsh negative words
    combined_text = f"{res.praise_en} {res.praise_zh}".lower()
    assert "wrong" not in combined_text
    assert "fail" not in combined_text


def test_gemini_vertex_assessor_sends_multimodal_audio_and_mouth_metrics() -> None:
    store = CurriculumStore()
    captured: dict[str, object] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured["url"] = str(request.url)
        captured["headers"] = dict(request.headers)
        captured["body"] = json.loads(request.content.decode("utf-8"))
        gemini_json = {
            "recognized_text": "sanks",
            "overall_score": 68.5,
            "stars": 2,
            "focus_viseme_id": "TH_TONGUE",
            "praise_zh": "好勇敢！声音很响亮，再把小舌头轻轻探出一点点就满分啦！",
            "praise_en": "Brave voice! Peek your tiny tongue out just a bit!",
            "mouth_tip_zh": "小舌头轻轻探出上下牙之间，像小蛇吐舌头一样发 /θ/！",
            "mouth_tip_en": "Let your tongue peek gently between your teeth for /θ/!",
            "phoneme_scores": [
                {
                    "phoneme": "/θ/",
                    "viseme_id": "TH_TONGUE",
                    "accuracy_score": 52.0,
                    "needs_mouth_focus": True,
                },
                {
                    "phoneme": "/æ/",
                    "viseme_id": "AE_BIG_OPEN",
                    "accuracy_score": 88.0,
                    "needs_mouth_focus": False,
                },
            ],
        }
        return httpx.Response(
            200,
            json={
                "candidates": [
                    {
                        "content": {
                            "parts": [{"text": json.dumps(gemini_json, ensure_ascii=False)}],
                        }
                    }
                ]
            },
        )

    assessor = GeminiAudioPronunciationAssessor(
        curriculum=store,
        project_id="sprout-gcp-proj",
        location="asia-southeast1",
        vertex_access_token="mock-vertex-token",
        model="gemini-3.5-flash-lite",
        auth_mode="vertex",
        transport=httpx.MockTransport(handler),
    )
    assert assessor.is_configured
    assert assessor.provider_name == "gemini_vertex_audio"

    req = PronunciationAssessRequest(
        target_word="thanks",
        audio_base64=SAMPLE_WAV_B64,
        audio_mime_type="audio/wav",
        mouth_metrics=MouthMetricsInput(jawOpen=0.22, tongueOut=0.05, tracking_mode="arkit_truedepth"),
    )
    res = asyncio.run(assessor.assess(req))

    # Verify Vertex AI endpoint routing & bearer auth
    assert captured["url"] == (
        "https://asia-southeast1-aiplatform.googleapis.com/v1/projects/sprout-gcp-proj/"
        "locations/asia-southeast1/publishers/google/models/gemini-3.5-flash-lite:generateContent"
    )
    headers = captured["headers"]
    assert isinstance(headers, dict)
    assert headers["authorization"] == "Bearer mock-vertex-token"

    # Verify multimodal payload contains BOTH text context (word + mouth metrics) AND raw audio inlineData
    body = captured["body"]
    assert isinstance(body, dict)
    parts = body["contents"][0]["parts"]
    assert len(parts) == 2
    text_part = parts[0]["text"]
    audio_part = parts[1]["inlineData"]
    assert '"target_word": "thanks"' in text_part
    assert '"tongueOut": 0.05' in text_part
    assert '"tracking_mode": "arkit_truedepth"' in text_part
    assert audio_part["mimeType"] == "audio/wav"
    assert audio_part["data"] == SAMPLE_WAV_B64
    assert body["generationConfig"]["responseMimeType"] == "application/json"

    # Verify parsed structured response
    assert res.provider == "gemini_vertex_audio"
    assert res.recognized_text == "sanks"
    assert res.overall_score == 68.5
    assert res.stars == 2
    assert res.focus_viseme_id == "TH_TONGUE"
    assert res.phoneme_scores[0].viseme_id == "TH_TONGUE"
    assert res.phoneme_scores[0].needs_mouth_focus is True


def test_gemini_api_studio_routing_and_positive_only_sanitization() -> None:
    store = CurriculumStore()
    captured: dict[str, object] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured["url"] = str(request.url)
        captured["headers"] = dict(request.headers)
        fenced_json = (
            "```json\n"
            + json.dumps(
                {
                    "recognized_text": "hish",
                    "overall_score": 55.0,
                    "stars": 1,
                    "focus_viseme_id": "F_V_BITE",
                    # Harsh model output must be stripped and replaced with positive child-safe cues
                    "praise_zh": "错了，你读得太差了！",
                    "praise_en": "Wrong! That was a bad fail!",
                    "mouth_tip_zh": "上牙轻轻碰下唇，像小兔子吹微风！",
                    "mouth_tip_en": "Touch your bottom lip gently with top teeth like a bunny!",
                    "phoneme_scores": [
                        {"phoneme": "/f/", "viseme_id": "F_V_BITE", "accuracy_score": 45.0}
                    ],
                },
                ensure_ascii=False,
            )
            + "\n```"
        )
        return httpx.Response(
            200,
            json={"candidates": [{"content": {"parts": [{"text": fenced_json}]}}]},
        )

    assessor = GeminiAudioPronunciationAssessor(
        curriculum=store,
        project_id="",
        api_key="mock-ai-studio-key",
        model="gemini-3.5-flash-lite",
        auth_mode="api_key",
        transport=httpx.MockTransport(handler),
    )
    assert assessor.is_configured
    assert assessor.provider_name == "gemini_api_audio"

    res = asyncio.run(
        assessor.assess(
            PronunciationAssessRequest(
                target_word="fish",
                audio_base64=f"data:audio/wav;base64,{SAMPLE_WAV_B64}",
                mouth_metrics=MouthMetricsInput(jawOpen=0.14, mouthRollLower=0.10),
            )
        )
    )

    assert captured["url"] == (
        "https://generativelanguage.googleapis.com/v1beta/models/gemini-3.5-flash-lite:generateContent"
    )
    headers = captured["headers"]
    assert isinstance(headers, dict)
    assert headers["x-goog-api-key"] == "mock-ai-studio-key"

    assert res.provider == "gemini_api_audio"
    assert res.focus_viseme_id == "F_V_BITE"
    assert res.stars == 1
    assert "wrong" not in res.praise_en.lower()
    assert "fail" not in res.praise_en.lower()
    assert "错了" not in res.praise_zh
    assert "小兔子" in res.mouth_tip_zh


def test_gemini_assessor_graceful_fallback_on_missing_creds_audio_or_errors() -> None:
    store = CurriculumStore()

    # 1. Unconfigured credentials -> HeuristicLocalAssessor
    unconfigured = GeminiAudioPronunciationAssessor(curriculum=store, project_id="", api_key="")
    assert not unconfigured.is_configured
    res_no_creds = asyncio.run(
        unconfigured.assess(
            PronunciationAssessRequest(
                target_word="apple",
                recognized_text="apple",
                audio_base64=SAMPLE_WAV_B64,
            )
        )
    )
    assert res_no_creds.provider == "heuristic_local"
    assert res_no_creds.stars == 3

    # 2. Configured, but no audio -> HeuristicLocalAssessor
    configured_no_call = GeminiAudioPronunciationAssessor(
        curriculum=store,
        project_id="",
        api_key="mock-key",
        transport=httpx.MockTransport(lambda _: httpx.Response(500)),
    )
    res_no_audio = asyncio.run(
        configured_no_call.assess(
            PronunciationAssessRequest(target_word="apple", recognized_text="apple", audio_base64=None)
        )
    )
    assert res_no_audio.provider == "heuristic_local"

    # 3. Configured, invalid base64 -> HeuristicLocalAssessor
    res_bad_b64 = asyncio.run(
        configured_no_call.assess(
            PronunciationAssessRequest(
                target_word="apple",
                recognized_text="apple",
                audio_base64="!!!not-valid-base64!!!",
            )
        )
    )
    assert res_bad_b64.provider == "heuristic_local"

    # 4. Configured, HTTP 503 error -> HeuristicLocalAssessor
    res_http_err = asyncio.run(
        configured_no_call.assess(
            PronunciationAssessRequest(
                target_word="apple",
                recognized_text="apple",
                audio_base64=SAMPLE_WAV_B64,
            )
        )
    )
    assert res_http_err.provider == "heuristic_local"

    # 5. Configured, malformed non-JSON model text -> HeuristicLocalAssessor
    malformed = GeminiAudioPronunciationAssessor(
        curriculum=store,
        project_id="",
        api_key="mock-key",
        transport=httpx.MockTransport(
            lambda _: httpx.Response(
                200,
                json={"candidates": [{"content": {"parts": [{"text": "not json at all"}]}}]},
            )
        ),
    )
    res_bad_json = asyncio.run(
        malformed.assess(
            PronunciationAssessRequest(
                target_word="apple",
                recognized_text="apple",
                audio_base64=SAMPLE_WAV_B64,
            )
        )
    )
    assert res_bad_json.provider == "heuristic_local"


def test_pronunciation_provider_resolution_priority(monkeypatch: pytest.MonkeyPatch) -> None:
    store = CurriculumStore()
    _clear_provider_env(monkeypatch)

    # Default with no env vars -> offline HeuristicLocalAssessor
    assert isinstance(build_pronunciation_assessor(store), HeuristicLocalAssessor)

    # Azure only -> AzureSpeechAssessor
    monkeypatch.setenv("AZURE_SPEECH_KEY", "az-key")
    monkeypatch.setenv("AZURE_SPEECH_REGION", "eastasia")
    assert isinstance(build_pronunciation_assessor(store), AzureSpeechAssessor)

    # Gemini API overrides Azure
    monkeypatch.setenv("GEMINI_API_KEY", "gem-key")
    assessor = build_pronunciation_assessor(store)
    assert isinstance(assessor, GeminiAudioPronunciationAssessor)
    assert assessor.provider_name == "gemini_api_audio"

    # GCP Vertex AI overrides Gemini API & Azure
    monkeypatch.setenv("GOOGLE_CLOUD_PROJECT", "my-gcp-project")
    assessor = build_pronunciation_assessor(store)
    assert isinstance(assessor, GeminiAudioPronunciationAssessor)
    assert assessor.provider_name == "gemini_vertex_audio"

    # Explicit SPROUT_PRONUNCIATION_PROVIDER=azure overrides GCP/Gemini
    monkeypatch.setenv("SPROUT_PRONUNCIATION_PROVIDER", "azure")
    assert isinstance(build_pronunciation_assessor(store), AzureSpeechAssessor)

    # Explicit SPROUT_PRONUNCIATION_PROVIDER=gemini_api selects AI Studio over Vertex
    monkeypatch.setenv("SPROUT_PRONUNCIATION_PROVIDER", "gemini_api")
    assessor = build_pronunciation_assessor(store)
    assert isinstance(assessor, GeminiAudioPronunciationAssessor)
    assert assessor.provider_name == "gemini_api_audio"

    # Explicit SPROUT_PRONUNCIATION_PROVIDER=local forces offline heuristic
    monkeypatch.setenv("SPROUT_PRONUNCIATION_PROVIDER", "local")
    assert isinstance(build_pronunciation_assessor(store), HeuristicLocalAssessor)


def test_azure_assessor_parses_ipa_phonemes_and_falls_back_without_keys() -> None:
    store = CurriculumStore()
    assessor = AzureSpeechAssessor(curriculum=store, speech_key="", speech_region="")
    assert not assessor.is_configured

    # Without env keys, gracefully falls back to local heuristic
    fallback_res = asyncio.run(
        assessor.assess(PronunciationAssessRequest(target_word="apple", recognized_text="apple"))
    )
    assert fallback_res.provider == "heuristic_local"
    assert fallback_res.stars == 3

    # Verify Azure IPA JSON parsing pinpoints the weakest phoneme back to VisemeID
    sample_azure_payload = {
        "DisplayText": "Thanks",
        "NBest": [
            {
                "Display": "Thanks",
                "PronunciationAssessment": {"PronScore": 72.0, "AccuracyScore": 72.0},
                "Words": [
                    {
                        "Word": "thanks",
                        "Phonemes": [
                            {"Phoneme": "θ", "PronunciationAssessment": {"AccuracyScore": 48.0}},
                            {"Phoneme": "æ", "PronunciationAssessment": {"AccuracyScore": 88.0}},
                            {"Phoneme": "s", "PronunciationAssessment": {"AccuracyScore": 92.0}},
                        ],
                    }
                ],
            }
        ],
    }
    parsed = assessor._parse_azure_response(
        sample_azure_payload,
        PronunciationAssessRequest(target_word="thanks"),
    )
    assert parsed.provider == "azure_speech"
    assert parsed.stars == 2
    assert parsed.focus_viseme_id == "TH_TONGUE"
    assert parsed.phoneme_scores[0].viseme_id == "TH_TONGUE"
    assert parsed.phoneme_scores[0].needs_mouth_focus is True


def test_azure_assessor_strips_data_uri_headers_and_preserves_wav_bytes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    store = CurriculumStore()
    raw_wav = b"RIFF\x24\x00\x00\x00WAVEfmt \x10\x00\x00\x00"
    b64_wav = base64.b64encode(raw_wav).decode("ascii")
    received_bodies: list[bytes] = []

    def handler(request: httpx.Request) -> httpx.Response:
        received_bodies.append(request.content)
        return httpx.Response(
            200,
            json={
                "DisplayText": "Thanks",
                "NBest": [
                    {
                        "Display": "Thanks",
                        "PronunciationAssessment": {"PronScore": 88.0, "AccuracyScore": 88.0},
                        "Words": [],
                    }
                ],
            },
        )

    orig_async_client = httpx.AsyncClient

    def mock_client_factory(*args: object, **kwargs: object) -> httpx.AsyncClient:
        kwargs["transport"] = httpx.MockTransport(handler)
        return orig_async_client(*args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(httpx, "AsyncClient", mock_client_factory)

    assessor = AzureSpeechAssessor(
        curriculum=store,
        speech_key="mock-azure-key",
        speech_region="southeastasia",
    )

    # Test both 19-char (`data:audio/wav;base64,`) and 20-char (`data:audio/webm;base64,`, 0 mod 4) prefixes
    for prefix in ("data:audio/wav;base64,", "data:audio/webm;base64,", "data:audio/wav;codecs=pcm;base64,"):
        res = asyncio.run(
            assessor.assess(
                PronunciationAssessRequest(
                    target_word="thanks",
                    audio_base64=f"{prefix}{b64_wav}",
                )
            )
        )
        assert res.provider == "azure_speech"
        assert res.stars == 3

    assert received_bodies == [raw_wav, raw_wav, raw_wav]


def test_azure_assessor_preserves_zero_score_and_clamps_invalid_phoneme_accuracy() -> None:
    store = CurriculumStore()
    assessor = AzureSpeechAssessor(
        curriculum=store,
        speech_key="mock-azure-key",
        speech_region="southeastasia",
    )

    # Numeric 0.0 from Azure on silence/unintelligible speech must NOT inflate to 75.0 (2 stars)
    zero_payload = {
        "DisplayText": "",
        "NBest": [
            {
                "Display": "",
                "PronunciationAssessment": {"PronScore": 0.0, "AccuracyScore": 0.0},
                "Words": [
                    {
                        "Word": "thanks",
                        "Phonemes": [
                            {"Phoneme": "θ", "PronunciationAssessment": {"AccuracyScore": -1.0}},
                            {"Phoneme": "æ", "PronunciationAssessment": {"AccuracyScore": None}},
                            {"Phoneme": "s", "PronunciationAssessment": {"AccuracyScore": 135.0}},
                        ],
                    }
                ],
            }
        ],
    }
    parsed = assessor._parse_azure_response(
        zero_payload,
        PronunciationAssessRequest(target_word="thanks"),
    )
    assert parsed.provider == "azure_speech"
    assert parsed.overall_score == 35.0
    assert parsed.stars == 1
    assert [p.accuracy_score for p in parsed.phoneme_scores] == [0.0, 0.0, 100.0]
