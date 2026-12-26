from __future__ import annotations

import json
from pathlib import Path

from app.models import (
    CurriculumCatalog,
    LessonUnit,
    PhonemeVisemeCatalog,
    PhonemeVisemeSpec,
    VisemeID,
    WordItem,
)

# Shared child-safety harsh/negative term blocklist across pronunciation & dialogue guardrails.
CHILD_UNSAFE_TERMS: frozenset[str] = frozenset(
    {
        "wrong",
        "fail",
        "bad",
        "terrible",
        "stupid",
        "dumb",
        "idiot",
        "ugly",
        "hate",
        "kill",
        "shut up",
        "错了",
        "不对",
        "失败",
        "太差",
        "真差",
        "笨",
    }
)

# Non-overlapping Azure Speech IPA aliases not present in `phoneme_visemes.json`.
_AZURE_IPA_ALIASES: dict[str, VisemeID] = {
    "th": "TH_TONGUE",
    "ɑ": "AE_BIG_OPEN",
    "a": "AE_BIG_OPEN",
    "i": "EE_WIDE_SMILE",
    "ɪ": "EE_WIDE_SMILE",
    "u": "OO_ROUND_LIPS",
    "ʊ": "OO_ROUND_LIPS",
    "dʒ": "SH_CH_FUNNEL",
}


def infer_primary_viseme(word: str, default: VisemeID = "AE_BIG_OPEN") -> VisemeID:
    """Heuristic grapheme-to-VisemeID mapper for words outside the curated curriculum."""
    lower = word.strip().lower()
    if "th" in lower:
        return "TH_TONGUE"
    if "sh" in lower or "ch" in lower:
        return "SH_CH_FUNNEL"
    if "f" in lower or "v" in lower:
        return "F_V_BITE"
    if "ee" in lower or "ea" in lower or lower in ("me", "we", "see", "please", "sweet"):
        return "EE_WIDE_SMILE"
    if "oo" in lower or "ui" in lower or lower in ("you", "to", "too", "blue", "zoo"):
        return "OO_ROUND_LIPS"
    if "r" in lower:
        return "R_CURL"
    if "l" in lower:
        return "L_TIP_UP"
    if "s" in lower or "z" in lower:
        return "S_Z_TEETH"
    if any(ch in lower for ch in ("m", "b", "p")):
        return "M_B_P_CLOSED"
    if "a" in lower:
        return "AE_BIG_OPEN"
    return default


def default_curriculum_dir() -> Path:
    return Path(__file__).resolve().parents[2] / "curriculum"


class CurriculumStore:
    """Loads shared curriculum JSON files and validates all phoneme/viseme cross-references."""

    def __init__(self, curriculum_dir: Path | None = None) -> None:
        self.curriculum_dir = curriculum_dir or default_curriculum_dir()
        visemes_raw = json.loads((self.curriculum_dir / "phoneme_visemes.json").read_text(encoding="utf-8"))
        units_raw = json.loads((self.curriculum_dir / "units.json").read_text(encoding="utf-8"))

        self.viseme_catalog = PhonemeVisemeCatalog.model_validate(visemes_raw)
        self.curriculum_catalog = CurriculumCatalog.model_validate(units_raw)

        self._visemes_by_id: dict[VisemeID, PhonemeVisemeSpec] = {
            v.viseme_id: v for v in self.viseme_catalog.visemes
        }
        self._ipa_to_viseme: dict[str, VisemeID] = {}
        for spec in self.viseme_catalog.visemes:
            for ipa_token in [spec.ipa, *spec.ipa_variants]:
                cleaned = ipa_token.strip().strip("/").lower()
                self._ipa_to_viseme[cleaned] = spec.viseme_id

        self._units_by_id: dict[str, LessonUnit] = {
            u.unit_id: u for u in self.curriculum_catalog.units
        }
        self._words_by_lower: dict[str, WordItem] = {
            w.word.lower(): w for u in self.curriculum_catalog.units for w in u.words
        }

    def get_viseme(self, viseme_id: VisemeID) -> PhonemeVisemeSpec:
        return self._visemes_by_id[viseme_id]

    def get_unit(self, unit_id: str) -> LessonUnit | None:
        return self._units_by_id.get(unit_id)

    def find_word(self, word: str) -> WordItem | None:
        return self._words_by_lower.get(word.strip().lower())

    def map_ipa_to_viseme(self, ipa_symbol: str, default: VisemeID = "AE_BIG_OPEN") -> VisemeID:
        cleaned = ipa_symbol.strip().strip("/").lower()
        return self._ipa_to_viseme.get(cleaned) or _AZURE_IPA_ALIASES.get(cleaned, default)
