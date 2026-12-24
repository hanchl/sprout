from __future__ import annotations

import asyncio

from app.curriculum import CurriculumStore
from app.models import MouthMetricsInput, PronunciationAssessRequest
from app.services.pronunciation import (
    AzureSpeechAssessor,
    HeuristicLocalAssessor,
    evaluate_mouth_metrics,
)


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
