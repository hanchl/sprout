from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field

VisemeID = Literal[
    "TH_TONGUE",
    "F_V_BITE",
    "AE_BIG_OPEN",
    "EE_WIDE_SMILE",
    "OO_ROUND_LIPS",
    "R_CURL",
    "L_TIP_UP",
    "S_Z_TEETH",
    "M_B_P_CLOSED",
    "SH_CH_FUNNEL",
]

ALL_VISEME_IDS: tuple[VisemeID, ...] = (
    "TH_TONGUE",
    "F_V_BITE",
    "AE_BIG_OPEN",
    "EE_WIDE_SMILE",
    "OO_ROUND_LIPS",
    "R_CURL",
    "L_TIP_UP",
    "S_Z_TEETH",
    "M_B_P_CLOSED",
    "SH_CH_FUNNEL",
)


class BlendShapeTargetRange(BaseModel):
    min: float = Field(ge=0.0, le=1.0)
    max: float = Field(ge=0.0, le=1.0)
    weight: float = Field(gt=0.0, le=1.0)


class PhonemeVisemeSpec(BaseModel):
    viseme_id: VisemeID
    ipa: str
    ipa_variants: list[str]
    display_name_en: str
    display_name_zh: str
    example_words: list[str]
    kid_cue_zh: str
    kid_cue_en: str
    common_cn_pitfall_zh: str
    visual_focus: str
    blendshape_targets: dict[str, BlendShapeTargetRange]


class PhonemeVisemeCatalog(BaseModel):
    schema_version: str
    visemes: list[PhonemeVisemeSpec]


class WordItem(BaseModel):
    word_id: str
    word: str
    zh_meaning: str
    emoji: str
    ipa: str
    phonics_chunks: list[str]
    primary_viseme_id: VisemeID
    viseme_sequence: list[VisemeID]
    example_sentence: str
    example_sentence_zh: str


class DialogueTurnScript(BaseModel):
    turn_index: int = Field(ge=1)
    teacher_prompt_en: str
    teacher_prompt_zh: str
    expected_keywords: list[str]
    target_viseme_id: VisemeID
    sample_child_replies: list[str]
    gentle_recast_en: str
    gentle_recast_zh: str
    praise_en: str
    praise_zh: str


class LessonUnit(BaseModel):
    unit_id: str
    unit_number: int = Field(ge=1)
    title_en: str
    title_zh: str
    theme_color_hex: str
    icon_emoji: str
    summary_zh: str
    words: list[WordItem]
    dialogue_turns: list[DialogueTurnScript]


class CurriculumCatalog(BaseModel):
    schema_version: str
    target_age: int
    recommended_session_minutes: int
    eye_care_break_minutes: int
    units: list[LessonUnit]


# MARK: - API Payloads


class MouthMetricsInput(BaseModel):
    """Anonymized numeric blendshape coefficients only (never images or raw landmarks)."""

    jawOpen: float = Field(default=0.0, ge=0.0, le=1.0)
    tongueOut: float = Field(default=0.0, ge=0.0, le=1.0)
    mouthPucker: float = Field(default=0.0, ge=0.0, le=1.0)
    mouthFunnel: float = Field(default=0.0, ge=0.0, le=1.0)
    mouthSmile: float = Field(default=0.0, ge=0.0, le=1.0)
    mouthClose: float = Field(default=0.0, ge=0.0, le=1.0)
    mouthRollLower: float = Field(default=0.0, ge=0.0, le=1.0)
    tracking_mode: Literal["arkit_truedepth", "vision_2d_fallback", "simulated"] = "arkit_truedepth"

    def get_feature(self, key: str) -> float | None:
        return getattr(self, key, None)


class PronunciationAssessRequest(BaseModel):
    target_word: str = Field(min_length=1, max_length=64)
    unit_id: str | None = None
    primary_viseme_id: VisemeID | None = None
    recognized_text: str | None = Field(default=None, max_length=128)
    audio_base64: str | None = None
    audio_mime_type: str = Field(default="audio/wav", max_length=64)
    mouth_metrics: MouthMetricsInput | None = None


class PhonemeScoreResult(BaseModel):
    phoneme: str
    viseme_id: VisemeID
    accuracy_score: float = Field(ge=0.0, le=100.0)
    needs_mouth_focus: bool


class PronunciationAssessResponse(BaseModel):
    provider: str
    target_word: str
    recognized_text: str
    overall_score: float = Field(ge=0.0, le=100.0)
    stars: int = Field(ge=1, le=3)
    praise_zh: str
    praise_en: str
    focus_viseme_id: VisemeID
    mouth_tip_zh: str
    mouth_tip_en: str
    phoneme_scores: list[PhonemeScoreResult]
    model_used: str | None = None
    budget_fallback: bool = False


class DialogueTurnRequest(BaseModel):
    unit_id: str = Field(min_length=1)
    turn_index: int = Field(ge=1, le=10)
    child_utterance: str = Field(default="", max_length=200)


class VisemeTimelineCue(BaseModel):
    start_ms: int = Field(ge=0)
    duration_ms: int = Field(gt=0)
    viseme_id: VisemeID
    intensity: float = Field(ge=0.0, le=1.0)


class DialogueTurnResponse(BaseModel):
    unit_id: str
    turn_index: int
    next_turn_index: int | None
    is_unit_complete: bool
    teacher_reply_en: str
    teacher_reply_zh: str
    praise_en: str
    praise_zh: str
    stars: int = Field(ge=1, le=3)
    focus_viseme_id: VisemeID
    viseme_timeline: list[VisemeTimelineCue]
    provider: str
    model_used: str | None = None
    budget_fallback: bool = False
