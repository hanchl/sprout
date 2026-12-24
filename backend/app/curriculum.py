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
                cleaned = ipa_token.strip().strip("/")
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
        if cleaned in self._ipa_to_viseme:
            return self._ipa_to_viseme[cleaned]
        # Handle common Azure IPA variations
        fallback_map: dict[str, VisemeID] = {
            "θ": "TH_TONGUE",
            "ð": "TH_TONGUE",
            "th": "TH_TONGUE",
            "f": "F_V_BITE",
            "v": "F_V_BITE",
            "æ": "AE_BIG_OPEN",
            "ɑ": "AE_BIG_OPEN",
            "a": "AE_BIG_OPEN",
            "i": "EE_WIDE_SMILE",
            "iː": "EE_WIDE_SMILE",
            "ɪ": "EE_WIDE_SMILE",
            "u": "OO_ROUND_LIPS",
            "uː": "OO_ROUND_LIPS",
            "ʊ": "OO_ROUND_LIPS",
            "r": "R_CURL",
            "ɹ": "R_CURL",
            "l": "L_TIP_UP",
            "s": "S_Z_TEETH",
            "z": "S_Z_TEETH",
            "m": "M_B_P_CLOSED",
            "b": "M_B_P_CLOSED",
            "p": "M_B_P_CLOSED",
            "ʃ": "SH_CH_FUNNEL",
            "tʃ": "SH_CH_FUNNEL",
            "dʒ": "SH_CH_FUNNEL",
        }
        return fallback_map.get(cleaned, default)
