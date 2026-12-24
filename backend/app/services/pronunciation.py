from __future__ import annotations

import base64
import json
import os
from abc import ABC, abstractmethod
from difflib import SequenceMatcher

import httpx

from app.curriculum import CurriculumStore
from app.models import (
    MouthMetricsInput,
    PhonemeScoreResult,
    PhonemeVisemeSpec,
    PronunciationAssessRequest,
    PronunciationAssessResponse,
    VisemeID,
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
    @abstractmethod
    async def assess(self, request: PronunciationAssessRequest) -> PronunciationAssessResponse:
        """Assess a child's pronunciation and return positive-only star + viseme guidance."""


class HeuristicLocalAssessor(PronunciationAssessor):
    """Deterministic, zero-key pronunciation & mouth-shape assessor for offline/dev loops."""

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
                if expected_grapheme in target_clean and target_clean.replace(expected_grapheme, confused_grapheme) == recognized_clean:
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


class AzureSpeechAssessor(PronunciationAssessor):
    """Azure AI Speech Pronunciation Assessment REST adapter (IPA phoneme granularity).

    Reads `AZURE_SPEECH_KEY` and `AZURE_SPEECH_REGION` from environment variables.
    Falls back cleanly to `HeuristicLocalAssessor` if audio bytes are omitted.
    """

    def __init__(
        self,
        curriculum: CurriculumStore,
        speech_key: str | None = None,
        speech_region: str | None = None,
        fallback: HeuristicLocalAssessor | None = None,
        timeout_seconds: float = 10.0,
    ) -> None:
        self.curriculum = curriculum
        self.speech_key = speech_key or os.getenv("AZURE_SPEECH_KEY", "")
        self.speech_region = speech_region or os.getenv("AZURE_SPEECH_REGION", "")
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
        if not self.is_configured or not request.audio_base64:
            return await self.fallback.assess(request)

        try:
            audio_bytes = base64.b64decode(request.audio_base64)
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

        async with httpx.AsyncClient(timeout=self.timeout_seconds) as client:
            resp = await client.post(endpoint, headers=headers, content=audio_bytes)
            resp.raise_for_status()
            payload = resp.json()

        return self._parse_azure_response(payload, request)

    def _parse_azure_response(
        self,
        payload: dict,
        request: PronunciationAssessRequest,
    ) -> PronunciationAssessResponse:
        nbest = (payload.get("NBest") or [{}])[0]
        recognized_text = nbest.get("Display") or payload.get("DisplayText") or request.target_word
        pa = nbest.get("PronunciationAssessment") or {}
        overall_score = float(pa.get("PronScore") or pa.get("AccuracyScore") or 75.0)

        word_item = self.curriculum.find_word(request.target_word)
        default_viseme: VisemeID = (
            request.primary_viseme_id
            or (word_item.primary_viseme_id if word_item else infer_viseme_for_unknown_word(request.target_word))
        )

        phoneme_scores: list[PhonemeScoreResult] = []
        for word_entry in nbest.get("Words") or []:
            for ph in word_entry.get("Phonemes") or []:
                symbol = str(ph.get("Phoneme") or "").strip()
                acc = float((ph.get("PronunciationAssessment") or {}).get("AccuracyScore", overall_score))
                viseme_id = self.curriculum.map_ipa_to_viseme(symbol, default=default_viseme)
                phoneme_scores.append(
                    PhonemeScoreResult(
                        phoneme=f"/{symbol}/" if symbol else self.curriculum.get_viseme(viseme_id).ipa,
                        viseme_id=viseme_id,
                        accuracy_score=round(acc, 1),
                        needs_mouth_focus=acc < 80.0,
                    )
                )

        if not phoneme_scores:
            spec = self.curriculum.get_viseme(default_viseme)
            phoneme_scores.append(
                PhonemeScoreResult(
                    phoneme=spec.ipa,
                    viseme_id=default_viseme,
                    accuracy_score=round(overall_score, 1),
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
            overall_score=round(max(35.0, min(100.0, overall_score)), 1),
            stars=stars,
            praise_zh=praise_zh,
            praise_en=praise_en,
            focus_viseme_id=focus_viseme,
            mouth_tip_zh=focus_spec.kid_cue_zh,
            mouth_tip_en=focus_spec.kid_cue_en,
            phoneme_scores=phoneme_scores,
        )


def build_pronunciation_assessor(curriculum: CurriculumStore) -> PronunciationAssessor:
    azure = AzureSpeechAssessor(curriculum=curriculum)
    if azure.is_configured:
        return azure
    return HeuristicLocalAssessor(curriculum=curriculum)
