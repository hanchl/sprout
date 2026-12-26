from __future__ import annotations

import base64
import json
import math
import os
import re
from abc import ABC, abstractmethod
from collections.abc import Sequence
from difflib import SequenceMatcher
from typing import Any, cast

import httpx

from app.curriculum import CurriculumStore
from app.models import (
    ALL_VISEME_IDS,
    MouthMetricsInput,
    PhonemeScoreResult,
    PhonemeVisemeSpec,
    PronunciationAssessRequest,
    PronunciationAssessResponse,
    VisemeID,
)
from app.services.budget_guard import GCPBudgetGuard
from app.services.gemini_client import (
    GeminiAuthMode,
    GeminiModelCooldownRegistry,
    GeminiRESTClient,
    TokenProvider,
)

# Common L1 (Mandarin) -> L2 (English) substitution patterns for 6-year-olds.
# Detecting these allows the heuristic engine to pinpoint the exact viseme to coach.
COMMON_SUBSTITUTION_HINTS: dict[VisemeID, tuple[tuple[str, str], ...]] = {
    "TH_TONGUE": (("th", "s"), ("th", "z"), ("th", "d")),
    "F_V_BITE": (("f", "h"), ("f", "p"), ("v", "w")),
    "R_CURL": (("r", "l"), ("r", "w")),
    "L_TIP_UP": (("l", "r"), ("l", "n")),
    "SH_CH_FUNNEL": (("sh", "s"), ("ch", "s")),
    "EE_WIDE_SMILE": (("ea", "i"), ("ee", "i")),
}

HARSH_FEEDBACK_TERMS: tuple[str, ...] = (
    "wrong",
    "fail",
    "bad",
    "terrible",
    "stupid",
    "dumb",
    "idiot",
    "ugly",
    "shut up",
    "错了",
    "不对",
    "失败",
    "太差",
    "真差",
    "笨",
)

VALID_VISEME_SET: frozenset[str] = frozenset(ALL_VISEME_IDS)


def range_match_score(observed: float, lower: float, upper: float) -> float:
    if lower <= observed <= upper:
        return 1.0
    distance = (lower - observed) if observed < lower else (observed - upper)
    return max(0.0, 1.0 - (distance / 0.55))


def evaluate_mouth_metrics(
    mouth_metrics: MouthMetricsInput,
    spec: PhonemeVisemeSpec,
) -> float:
    """Mirrors the iPad Swift MouthRuleEvaluator geometry scoring (returns 0.0...1.0)."""
    if not spec.blendshape_targets:
        return 0.85

    is_2d_fallback = mouth_metrics.tracking_mode == "vision_2d_fallback"
    total_weight = 0.0
    weighted_sum = 0.0

    for feature_key, target in spec.blendshape_targets.items():
        observed = mouth_metrics.get_feature(feature_key)
        if observed is None:
            continue

        weak_in_2d = feature_key in ("tongueOut", "mouthRollLower")
        if is_2d_fallback and weak_in_2d:
            weight = target.weight * 0.25
            score = max(0.72, range_match_score(observed, target.min, target.max))
        else:
            weight = target.weight
            score = range_match_score(observed, target.min, target.max)

        weighted_sum += score * weight
        total_weight += weight

    if total_weight <= 0:
        return 0.75
    return max(0.0, min(1.0, weighted_sum / total_weight))


def score_to_positive_feedback(score: float) -> tuple[int, str, str]:
    """Positive-only encouragement mapping (strictly 1-3 stars, never harsh failure)."""
    if score >= 82.0:
        return (
            3,
            "太棒啦！读得又清楚又好听，小嘴巴动作超级标准！",
            "Awesome job! Super clear voice and great mouth shape!",
        )
    if score >= 60.0:
        return (
            2,
            "已经很接近啦！你真勇敢，再看看口型放大镜微调一下吧！",
            "So close! Great try—check the mouth magnifier for one tiny tweak!",
        )
    return (
        1,
        "敢于大声开口就是小冠军！跟着小芽老师慢动作一起摆口型吧！",
        "Brave voice! Let's copy Miss Sprout's slow-motion mouth together!",
    )


def _is_child_safe_feedback(text: str | None) -> bool:
    if not text or not text.strip():
        return False
    lower = text.strip().lower()
    return not any(term in lower for term in HARSH_FEEDBACK_TERMS)


def _strip_json_code_fence(raw_text: str) -> str:
    cleaned = raw_text.strip()
    if cleaned.startswith("```"):
        cleaned = re.sub(r"^```(?:json)?\s*", "", cleaned, flags=re.IGNORECASE)
        cleaned = re.sub(r"\s*```$", "", cleaned)
    return cleaned.strip()


def _normalize_audio_base64(
    audio_base64: str | None,
    default_mime_type: str = "audio/wav",
) -> tuple[str, str, int] | None:
    """Validate and normalize Base64 audio (supports raw Base64 or data-URI prefix).

    Returns `(compact_base64, mime_type, decoded_byte_length)` or `None` if empty/invalid.
    """
    if not audio_base64:
        return None
    raw = audio_base64.strip()
    mime_type = (default_mime_type or "audio/wav").strip() or "audio/wav"

    if raw.startswith("data:"):
        if "," not in raw:
            return None
        header, payload = raw.split(",", 1)
        match = re.match(
            r"^data:([^;,]+)(?:;[^;,]*)*;base64$",
            header.strip(),
            flags=re.IGNORECASE,
        )
        if not match:
            return None
        extracted_mime = match.group(1).strip()
        if extracted_mime:
            mime_type = extracted_mime
        raw = payload.strip()

    compact = "".join(raw.split())
    if not compact:
        return None
    try:
        decoded = base64.b64decode(compact, validate=True)
    except Exception:
        return None
    if not decoded:
        return None
    return compact, mime_type, len(decoded)


def _first_numeric_score(*candidates: Any, default: float) -> float:
    """Return the first finite numeric score without treating `0` / `0.0` as falsy."""
    for value in candidates:
        if value is None or isinstance(value, bool):
            continue
        try:
            num = float(value)
        except (TypeError, ValueError):
            continue
        if math.isfinite(num):
            return num
    return default


def infer_viseme_for_unknown_word(word: str) -> VisemeID:
    lower = word.lower()
    if "th" in lower:
        return "TH_TONGUE"
    if "sh" in lower or "ch" in lower:
        return "SH_CH_FUNNEL"
    if "f" in lower or "v" in lower:
        return "F_V_BITE"
    if "ee" in lower or "ea" in lower:
        return "EE_WIDE_SMILE"
    if "oo" in lower or "ui" in lower:
        return "OO_ROUND_LIPS"
    if "r" in lower:
        return "R_CURL"
    if "l" in lower:
        return "L_TIP_UP"
    if "s" in lower or "z" in lower:
        return "S_Z_TEETH"
    if any(ch in lower for ch in ("m", "b", "p")):
        return "M_B_P_CLOSED"
    return "AE_BIG_OPEN"


class PronunciationAssessor(ABC):
    provider_name: str = "unknown"

    @abstractmethod
    async def assess(self, request: PronunciationAssessRequest) -> PronunciationAssessResponse:
        """Assess a child's pronunciation and return positive-only star + viseme guidance."""


class HeuristicLocalAssessor(PronunciationAssessor):
    """Deterministic, zero-key pronunciation & mouth-shape assessor for offline/dev loops."""

    provider_name: str = "heuristic_local"

    def __init__(self, curriculum: CurriculumStore) -> None:
        self.curriculum = curriculum

    async def assess(self, request: PronunciationAssessRequest) -> PronunciationAssessResponse:
        target_clean = request.target_word.strip().lower()
        word_item = self.curriculum.find_word(target_clean)

        primary_viseme: VisemeID = (
            request.primary_viseme_id
            or (word_item.primary_viseme_id if word_item else infer_viseme_for_unknown_word(target_clean))
        )
        viseme_sequence: list[VisemeID] = (
            list(word_item.viseme_sequence) if word_item else [primary_viseme]
        )
        if primary_viseme not in viseme_sequence:
            viseme_sequence.insert(0, primary_viseme)

        recognized_raw = (request.recognized_text or "").strip()
        recognized_clean = recognized_raw.lower()

        if recognized_clean:
            text_similarity = SequenceMatcher(None, target_clean, recognized_clean).ratio()
            text_score = 40.0 + text_similarity * 60.0
            if recognized_clean == target_clean:
                text_score = 95.0
        else:
            # Audio-only / simulator tap with no transcript yet: rely mostly on mouth metrics or warm baseline
            text_score = 86.0

        # Detect known L1 phoneme substitutions (e.g. "sanks" for "thanks")
        substitution_detected = False
        if recognized_clean and recognized_clean != target_clean:
            for expected_grapheme, confused_grapheme in COMMON_SUBSTITUTION_HINTS.get(primary_viseme, ()):
                if (
                    expected_grapheme in target_clean
                    and target_clean.replace(expected_grapheme, confused_grapheme) == recognized_clean
                ):
                    substitution_detected = True
                    text_score = min(text_score, 62.0)
                    break

        primary_spec = self.curriculum.get_viseme(primary_viseme)
        if request.mouth_metrics is not None:
            mouth_ratio = evaluate_mouth_metrics(request.mouth_metrics, primary_spec)
            mouth_score = mouth_ratio * 100.0
            overall_score = round(text_score * 0.55 + mouth_score * 0.45, 1)
        else:
            mouth_score = text_score
            overall_score = round(text_score, 1)

        overall_score = max(35.0, min(100.0, overall_score))

        # Build per-phoneme breakdown & pinpoint lowest phoneme -> Viseme
        phoneme_scores: list[PhonemeScoreResult] = []
        seen: set[VisemeID] = set()
        for idx, viseme_id in enumerate(viseme_sequence):
            if viseme_id in seen:
                continue
            seen.add(viseme_id)
            spec = self.curriculum.get_viseme(viseme_id)
            if viseme_id == primary_viseme:
                ph_score = (
                    round(min(overall_score - 10.0, 48.0), 1)
                    if substitution_detected
                    else round(mouth_score * 0.6 + text_score * 0.4, 1)
                )
            else:
                base_other = max(72.0, text_score + 10.0) if substitution_detected else text_score
                ph_score = round(min(98.0, max(55.0, base_other - idx * 2.5)), 1)
            phoneme_scores.append(
                PhonemeScoreResult(
                    phoneme=spec.ipa,
                    viseme_id=viseme_id,
                    accuracy_score=ph_score,
                    needs_mouth_focus=ph_score < 80.0,
                )
            )

        weakest = min(phoneme_scores, key=lambda item: item.accuracy_score)
        focus_viseme: VisemeID = weakest.viseme_id if weakest.accuracy_score < 82.0 else primary_viseme
        focus_spec = self.curriculum.get_viseme(focus_viseme)

        stars, praise_zh, praise_en = score_to_positive_feedback(overall_score)

        return PronunciationAssessResponse(
            provider="heuristic_local",
            target_word=request.target_word.strip(),
            recognized_text=recognized_raw or request.target_word.strip(),
            overall_score=overall_score,
            stars=stars,
            praise_zh=praise_zh,
            praise_en=praise_en,
            focus_viseme_id=focus_viseme,
            mouth_tip_zh=focus_spec.kid_cue_zh,
            mouth_tip_en=focus_spec.kid_cue_en,
            phoneme_scores=phoneme_scores,
        )


class GeminiAudioPronunciationAssessor(PronunciationAssessor):
    """Primary cloud assessor using GCP Vertex AI / Gemini native audio multimodality
    with automatic multi-model fallback chain (`gemini-3.5-flash-lite` default).

    Sends raw child audio (Base64 WAV/PCM) + target word/phonemes + iPad on-device
    mouth BlendShape metrics directly to Gemini native audio models so child
    mispronunciations are evaluated acoustically instead of being auto-corrected by STT.

    Official auth modes (env vars only; NEVER reuses `agy` Antigravity OAuth):
    1. GCP Vertex AI (priority): `GOOGLE_CLOUD_PROJECT` (+ optional `GOOGLE_CLOUD_LOCATION`,
       `VERTEX_ACCESS_TOKEN` or GCP ADC via `GOOGLE_APPLICATION_CREDENTIALS` / `gcloud`).
    2. Google AI Studio / Gemini API: `GEMINI_API_KEY` (+ optional `SPROUT_GEMINI_MODEL`
       and `SPROUT_GEMINI_FALLBACK_MODELS`).

    Gracefully falls back to `HeuristicLocalAssessor` when audio is omitted,
    credentials are absent, or all cloud models fail / exceed budget.
    """

    def __init__(
        self,
        curriculum: CurriculumStore,
        project_id: str | None = None,
        location: str | None = None,
        api_key: str | None = None,
        model: str | None = None,
        fallback_models: Sequence[str] | None = None,
        vertex_access_token: str | None = None,
        auth_mode: GeminiAuthMode = "auto",
        fallback: HeuristicLocalAssessor | None = None,
        timeout_seconds: float = 15.0,
        cooldown_registry: GeminiModelCooldownRegistry | None = None,
        token_provider: TokenProvider | None = None,
        transport: httpx.AsyncBaseTransport | None = None,
        client: GeminiRESTClient | None = None,
        budget_guard: GCPBudgetGuard | None = None,
    ) -> None:
        self.curriculum = curriculum
        self.fallback = fallback or HeuristicLocalAssessor(curriculum)
        self.budget_guard = budget_guard or GCPBudgetGuard.from_env()
        self.client = client or GeminiRESTClient(
            project_id=project_id,
            location=location,
            api_key=api_key,
            model=model,
            fallback_models=fallback_models,
            vertex_access_token=vertex_access_token,
            auth_mode=auth_mode,
            timeout_seconds=timeout_seconds,
            cooldown_registry=cooldown_registry,
            token_provider=token_provider,
            transport=transport,
        )

    @property
    def is_configured(self) -> bool:
        return self.client.is_configured

    @property
    def provider_name(self) -> str:  # type: ignore[override]
        if self.client.resolved_mode == "vertex":
            return "gemini_vertex_audio"
        if self.client.resolved_mode == "api_key":
            return "gemini_api_audio"
        return "heuristic_local"

    def build_multimodal_payload(
        self,
        request: PronunciationAssessRequest,
        normalized_audio_b64: str,
        mime_type: str = "audio/wav",
    ) -> dict[str, Any]:
        target_word = request.target_word.strip()
        word_item = self.curriculum.find_word(target_word)
        primary_viseme: VisemeID = (
            request.primary_viseme_id
            or (word_item.primary_viseme_id if word_item else infer_viseme_for_unknown_word(target_word))
        )
        viseme_sequence: list[VisemeID] = (
            list(word_item.viseme_sequence) if word_item else [primary_viseme]
        )
        if primary_viseme not in viseme_sequence:
            viseme_sequence.insert(0, primary_viseme)

        viseme_reference = [
            {
                "viseme_id": spec.viseme_id,
                "ipa": spec.ipa,
                "focus": spec.display_name_en,
            }
            for spec in self.curriculum.viseme_catalog.visemes
        ]

        context_payload: dict[str, Any] = {
            "target_word": target_word,
            "target_ipa": word_item.ipa if word_item else self.curriculum.get_viseme(primary_viseme).ipa,
            "phonics_chunks": word_item.phonics_chunks if word_item else [target_word],
            "primary_viseme_id": primary_viseme,
            "expected_viseme_sequence": viseme_sequence,
            "mouth_metrics": request.mouth_metrics.model_dump() if request.mouth_metrics else None,
            "recognized_text_hint": request.recognized_text,
            "allowed_viseme_ids": viseme_reference,
        }

        system_instruction = (
            "You are Miss Sprout, an expert English phonetics & articulation coach for a 6-year-old "
            "Chinese beginner. Listen directly to the raw child audio clip—DO NOT auto-correct or "
            "whitewash mispronunciations like a generic STT transcript. Carefully detect common "
            "Mandarin-to-English substitutions (e.g. /θ/->/s/, /f/->/h/, /æ/->/e/, /r/->/l/, /v/->/w/). "
            "Combine both the raw audio pronunciation AND the iPad on-device anonymized mouth BlendShape "
            "metrics (if tracking_mode is 'vision_2d_fallback', be gentle about tongueOut/mouthRollLower). "
            "POSITIVE-ONLY RULE: Never use harsh or negative words (never say wrong, fail, bad, 错了, 不对). "
            "Always award 1 to 3 stars and warm, playful bilingual (zh + en) mouth-shape cues. "
            "Return STRICT JSON only."
        )

        user_prompt = (
            "Assess the attached child audio clip using the target pronunciation context and iPad "
            "mouth BlendShape metrics below.\n"
            f"Context JSON:\n{json.dumps(context_payload, ensure_ascii=False)}\n\n"
            "Return ONLY a single JSON object with this exact schema:\n"
            "{\n"
            '  "recognized_text": "what the child actually sounded like (e.g. sanks or thanks)",\n'
            '  "overall_score": 0 to 100 number,\n'
            '  "stars": 1 | 2 | 3,\n'
            '  "focus_viseme_id": "one of the allowed viseme_id strings",\n'
            '  "praise_zh": "warm 6yo-friendly Chinese praise",\n'
            '  "praise_en": "short warm 6yo-friendly English praise",\n'
            '  "mouth_tip_zh": "playful Chinese mouth-shape tip for focus_viseme_id",\n'
            '  "mouth_tip_en": "short playful English mouth-shape tip for focus_viseme_id",\n'
            '  "phoneme_scores": [\n'
            '    {"phoneme": "/θ/", "viseme_id": "TH_TONGUE", "accuracy_score": 52.0, "needs_mouth_focus": true}\n'
            "  ]\n"
            "}"
        )

        return {
            "systemInstruction": {
                "parts": [{"text": system_instruction}],
            },
            "contents": [
                {
                    "role": "user",
                    "parts": [
                        {"text": user_prompt},
                        {
                            "inlineData": {
                                "mimeType": mime_type,
                                "data": normalized_audio_b64,
                            }
                        },
                    ],
                }
            ],
            "generationConfig": {
                "temperature": 0.2,
                "responseMimeType": "application/json",
            },
        }

    async def assess(self, request: PronunciationAssessRequest) -> PronunciationAssessResponse:
        if not self.is_configured:
            return await self.fallback.assess(request)

        normalized_audio = _normalize_audio_base64(
            request.audio_base64,
            default_mime_type=request.audio_mime_type,
        )
        if normalized_audio is None:
            return await self.fallback.assess(request)

        audio_b64, mime_type, audio_bytes_len = normalized_audio
        if not self.budget_guard.is_audio_within_limit(audio_bytes_len):
            fallback_res = await self.fallback.assess(request)
            return fallback_res.model_copy(update={"budget_fallback": True})

        if not self.budget_guard.try_consume_call():
            fallback_res = await self.fallback.assess(request)
            return fallback_res.model_copy(update={"budget_fallback": True})

        payload = self.build_multimodal_payload(request, audio_b64, mime_type=mime_type)

        try:
            raw_response, model_used = await self.client.generate_content_with_model(payload)
            return self._parse_gemini_response(raw_response, request, model_used=model_used)
        except Exception:
            return await self.fallback.assess(request)

    def _resolve_viseme_id(self, candidate: Any, phoneme_hint: str, default: VisemeID) -> VisemeID:
        if isinstance(candidate, str):
            trimmed = candidate.strip()
            if trimmed in VALID_VISEME_SET:
                return cast(VisemeID, trimmed)
            if trimmed:
                mapped = self.curriculum.map_ipa_to_viseme(trimmed, default=default)
                if mapped in VALID_VISEME_SET:
                    return mapped
        if phoneme_hint:
            return self.curriculum.map_ipa_to_viseme(phoneme_hint, default=default)
        return default

    def _parse_gemini_response(
        self,
        raw_response: dict[str, Any],
        request: PronunciationAssessRequest,
        model_used: str | None = None,
    ) -> PronunciationAssessResponse:
        text = GeminiRESTClient.extract_text(raw_response)
        if not text:
            raise ValueError("Empty text response from Gemini")

        parsed = json.loads(_strip_json_code_fence(text))
        if not isinstance(parsed, dict):
            raise ValueError("Gemini assessment payload must be a JSON object")

        target_word = request.target_word.strip()
        word_item = self.curriculum.find_word(target_word)
        default_viseme: VisemeID = (
            request.primary_viseme_id
            or (word_item.primary_viseme_id if word_item else infer_viseme_for_unknown_word(target_word))
        )

        raw_score = parsed.get("overall_score", 78.0)
        overall_score = round(max(35.0, min(100.0, float(raw_score))), 1)

        phoneme_scores: list[PhonemeScoreResult] = []
        raw_phonemes = parsed.get("phoneme_scores")
        if isinstance(raw_phonemes, list):
            for entry in raw_phonemes:
                if not isinstance(entry, dict):
                    continue
                symbol = str(entry.get("phoneme") or "").strip()
                viseme_id = self._resolve_viseme_id(entry.get("viseme_id"), symbol, default_viseme)
                spec = self.curriculum.get_viseme(viseme_id)
                acc = round(max(0.0, min(100.0, float(entry.get("accuracy_score", overall_score)))), 1)
                needs_focus = bool(entry.get("needs_mouth_focus", acc < 80.0)) or acc < 80.0
                phoneme_scores.append(
                    PhonemeScoreResult(
                        phoneme=symbol or spec.ipa,
                        viseme_id=viseme_id,
                        accuracy_score=acc,
                        needs_mouth_focus=needs_focus,
                    )
                )

        if not phoneme_scores:
            spec = self.curriculum.get_viseme(default_viseme)
            phoneme_scores.append(
                PhonemeScoreResult(
                    phoneme=spec.ipa,
                    viseme_id=default_viseme,
                    accuracy_score=overall_score,
                    needs_mouth_focus=overall_score < 80.0,
                )
            )

        weakest = min(phoneme_scores, key=lambda item: item.accuracy_score)
        fallback_focus: VisemeID = weakest.viseme_id if weakest.accuracy_score < 82.0 else default_viseme
        raw_focus = parsed.get("focus_viseme_id")
        if isinstance(raw_focus, str) and raw_focus.strip() in VALID_VISEME_SET:
            focus_viseme = cast(VisemeID, raw_focus.strip())
        else:
            focus_viseme = fallback_focus

        focus_spec = self.curriculum.get_viseme(focus_viseme)
        default_stars, default_praise_zh, default_praise_en = score_to_positive_feedback(overall_score)

        raw_stars = parsed.get("stars")
        if isinstance(raw_stars, int) and not isinstance(raw_stars, bool) and 1 <= raw_stars <= 3:
            stars = raw_stars
        else:
            stars = default_stars

        praise_zh_raw = str(parsed.get("praise_zh") or "").strip()
        praise_en_raw = str(parsed.get("praise_en") or "").strip()
        mouth_tip_zh_raw = str(parsed.get("mouth_tip_zh") or "").strip()
        mouth_tip_en_raw = str(parsed.get("mouth_tip_en") or "").strip()

        praise_zh = praise_zh_raw if _is_child_safe_feedback(praise_zh_raw) else default_praise_zh
        praise_en = praise_en_raw if _is_child_safe_feedback(praise_en_raw) else default_praise_en
        mouth_tip_zh = mouth_tip_zh_raw if _is_child_safe_feedback(mouth_tip_zh_raw) else focus_spec.kid_cue_zh
        mouth_tip_en = mouth_tip_en_raw if _is_child_safe_feedback(mouth_tip_en_raw) else focus_spec.kid_cue_en

        recognized_text = str(parsed.get("recognized_text") or "").strip() or (
            (request.recognized_text or "").strip() or target_word
        )

        return PronunciationAssessResponse(
            provider=self.provider_name,
            target_word=target_word,
            recognized_text=recognized_text,
            overall_score=overall_score,
            stars=stars,
            praise_zh=praise_zh,
            praise_en=praise_en,
            focus_viseme_id=focus_viseme,
            mouth_tip_zh=mouth_tip_zh,
            mouth_tip_en=mouth_tip_en,
            phoneme_scores=phoneme_scores,
            model_used=model_used,
        )


class AzureSpeechAssessor(PronunciationAssessor):
    """Optional Azure AI Speech Pronunciation Assessment REST adapter (IPA phoneme granularity).

    Reads `AZURE_SPEECH_KEY` and `AZURE_SPEECH_REGION` from environment variables.
    Falls back cleanly to `HeuristicLocalAssessor` if audio bytes are omitted or errors occur.
    """

    provider_name: str = "azure_speech"

    def __init__(
        self,
        curriculum: CurriculumStore,
        speech_key: str | None = None,
        speech_region: str | None = None,
        fallback: HeuristicLocalAssessor | None = None,
        timeout_seconds: float = 10.0,
    ) -> None:
        self.curriculum = curriculum
        self.speech_key = (
            os.getenv("AZURE_SPEECH_KEY", "") if speech_key is None else speech_key
        ).strip()
        self.speech_region = (
            os.getenv("AZURE_SPEECH_REGION", "") if speech_region is None else speech_region
        ).strip()
        self.fallback = fallback or HeuristicLocalAssessor(curriculum)
        self.timeout_seconds = timeout_seconds

    @property
    def is_configured(self) -> bool:
        return bool(self.speech_key and self.speech_region)

    def _build_assessment_header(self, reference_text: str) -> str:
        config = {
            "ReferenceText": reference_text,
            "GradingSystem": "HundredMark",
            "Granularity": "Phoneme",
            "Dimension": "Comprehensive",
            "PhonemeAlphabet": "IPA",
        }
        return base64.b64encode(json.dumps(config).encode("utf-8")).decode("ascii")

    async def assess(self, request: PronunciationAssessRequest) -> PronunciationAssessResponse:
        if not self.is_configured:
            return await self.fallback.assess(request)

        normalized_audio = _normalize_audio_base64(
            request.audio_base64,
            default_mime_type=request.audio_mime_type,
        )
        if normalized_audio is None:
            return await self.fallback.assess(request)

        compact_b64, _, _ = normalized_audio
        try:
            audio_bytes = base64.b64decode(compact_b64, validate=True)
        except Exception:
            return await self.fallback.assess(request)

        endpoint = (
            f"https://{self.speech_region}.stt.speech.microsoft.com/"
            "speech/recognition/conversation/cognitiveservices/v1?language=en-US&format=detailed"
        )
        headers = {
            "Ocp-Apim-Subscription-Key": self.speech_key,
            "Content-Type": "audio/wav; codecs=audio/pcm; samplerate=16000",
            "Accept": "application/json",
            "Pronunciation-Assessment": self._build_assessment_header(request.target_word),
        }

        try:
            async with httpx.AsyncClient(timeout=self.timeout_seconds) as client:
                resp = await client.post(endpoint, headers=headers, content=audio_bytes)
                resp.raise_for_status()
                payload = resp.json()
            return self._parse_azure_response(payload, request)
        except Exception:
            return await self.fallback.assess(request)

    def _parse_azure_response(
        self,
        payload: dict,
        request: PronunciationAssessRequest,
    ) -> PronunciationAssessResponse:
        nbest_list = payload.get("NBest")
        nbest = nbest_list[0] if isinstance(nbest_list, list) and nbest_list and isinstance(nbest_list[0], dict) else {}
        recognized_text = nbest.get("Display") or payload.get("DisplayText") or request.target_word
        pa_raw = nbest.get("PronunciationAssessment")
        pa = pa_raw if isinstance(pa_raw, dict) else {}
        raw_overall = _first_numeric_score(
            pa.get("PronScore"),
            pa.get("AccuracyScore"),
            default=75.0,
        )
        overall_score = round(max(35.0, min(100.0, raw_overall)), 1)

        word_item = self.curriculum.find_word(request.target_word)
        default_viseme: VisemeID = (
            request.primary_viseme_id
            or (word_item.primary_viseme_id if word_item else infer_viseme_for_unknown_word(request.target_word))
        )

        phoneme_scores: list[PhonemeScoreResult] = []
        for word_entry in nbest.get("Words") or []:
            if not isinstance(word_entry, dict):
                continue
            for ph in word_entry.get("Phonemes") or []:
                if not isinstance(ph, dict):
                    continue
                symbol = str(ph.get("Phoneme") or "").strip()
                ph_pa = ph.get("PronunciationAssessment")
                raw_acc = _first_numeric_score(
                    ph_pa.get("AccuracyScore") if isinstance(ph_pa, dict) else None,
                    default=raw_overall,
                )
                acc = round(max(0.0, min(100.0, raw_acc)), 1)
                viseme_id = self.curriculum.map_ipa_to_viseme(symbol, default=default_viseme)
                phoneme_scores.append(
                    PhonemeScoreResult(
                        phoneme=f"/{symbol}/" if symbol else self.curriculum.get_viseme(viseme_id).ipa,
                        viseme_id=viseme_id,
                        accuracy_score=acc,
                        needs_mouth_focus=acc < 80.0,
                    )
                )

        if not phoneme_scores:
            spec = self.curriculum.get_viseme(default_viseme)
            phoneme_scores.append(
                PhonemeScoreResult(
                    phoneme=spec.ipa,
                    viseme_id=default_viseme,
                    accuracy_score=overall_score,
                    needs_mouth_focus=overall_score < 80.0,
                )
            )

        weakest = min(phoneme_scores, key=lambda item: item.accuracy_score)
        focus_viseme: VisemeID = weakest.viseme_id if weakest.accuracy_score < 82.0 else default_viseme
        focus_spec = self.curriculum.get_viseme(focus_viseme)
        stars, praise_zh, praise_en = score_to_positive_feedback(overall_score)

        return PronunciationAssessResponse(
            provider="azure_speech",
            target_word=request.target_word.strip(),
            recognized_text=recognized_text,
            overall_score=overall_score,
            stars=stars,
            praise_zh=praise_zh,
            praise_en=praise_en,
            focus_viseme_id=focus_viseme,
            mouth_tip_zh=focus_spec.kid_cue_zh,
            mouth_tip_en=focus_spec.kid_cue_en,
            phoneme_scores=phoneme_scores,
        )


def build_pronunciation_assessor(
    curriculum: CurriculumStore,
    budget_guard: GCPBudgetGuard | None = None,
    cooldown_registry: GeminiModelCooldownRegistry | None = None,
) -> PronunciationAssessor:
    """Resolve active pronunciation assessor by priority:

    1. Explicit `SPROUT_PRONUNCIATION_PROVIDER` (`vertex` / `gemini` / `gemini_api` / `azure` / `local`)
    2. GCP Vertex AI (`GOOGLE_CLOUD_PROJECT`)
    3. Google AI Studio / Gemini API (`GEMINI_API_KEY`)
    4. Azure AI Speech (`AZURE_SPEECH_KEY` + `AZURE_SPEECH_REGION`)
    5. Zero-key offline `HeuristicLocalAssessor`
    """
    explicit = os.getenv("SPROUT_PRONUNCIATION_PROVIDER", "").strip().lower()
    if explicit:
        if explicit in ("local", "heuristic", "heuristic_local"):
            return HeuristicLocalAssessor(curriculum=curriculum)
        if explicit in ("vertex", "gcp", "gemini_vertex", "vertex_ai"):
            vertex_assessor = GeminiAudioPronunciationAssessor(
                curriculum=curriculum,
                auth_mode="vertex",
                budget_guard=budget_guard,
                cooldown_registry=cooldown_registry,
            )
            return vertex_assessor if vertex_assessor.is_configured else HeuristicLocalAssessor(curriculum=curriculum)
        if explicit in ("gemini_api", "ai_studio", "aistudio"):
            api_assessor = GeminiAudioPronunciationAssessor(
                curriculum=curriculum,
                auth_mode="api_key",
                budget_guard=budget_guard,
                cooldown_registry=cooldown_registry,
            )
            return api_assessor if api_assessor.is_configured else HeuristicLocalAssessor(curriculum=curriculum)
        if explicit == "gemini":
            gemini_assessor = GeminiAudioPronunciationAssessor(
                curriculum=curriculum,
                auth_mode="auto",
                budget_guard=budget_guard,
                cooldown_registry=cooldown_registry,
            )
            return gemini_assessor if gemini_assessor.is_configured else HeuristicLocalAssessor(curriculum=curriculum)
        if explicit in ("azure", "azure_speech"):
            azure_assessor = AzureSpeechAssessor(curriculum=curriculum)
            return azure_assessor if azure_assessor.is_configured else HeuristicLocalAssessor(curriculum=curriculum)

    gemini_vertex = GeminiAudioPronunciationAssessor(
        curriculum=curriculum,
        auth_mode="vertex",
        budget_guard=budget_guard,
        cooldown_registry=cooldown_registry,
    )
    if gemini_vertex.is_configured:
        return gemini_vertex

    gemini_api = GeminiAudioPronunciationAssessor(
        curriculum=curriculum,
        auth_mode="api_key",
        budget_guard=budget_guard,
        cooldown_registry=cooldown_registry,
    )
    if gemini_api.is_configured:
        return gemini_api

    azure = AzureSpeechAssessor(curriculum=curriculum)
    if azure.is_configured:
        return azure

    return HeuristicLocalAssessor(curriculum=curriculum)
