from __future__ import annotations

from app.curriculum import CurriculumStore
from app.models import ALL_VISEME_IDS


def test_curriculum_loads_all_ten_core_visemes() -> None:
    store = CurriculumStore()
    viseme_ids = [v.viseme_id for v in store.viseme_catalog.visemes]

    assert len(viseme_ids) == 10
    assert set(viseme_ids) == set(ALL_VISEME_IDS)

    for spec in store.viseme_catalog.visemes:
        assert spec.ipa.startswith("/") and spec.ipa.endswith("/")
        assert spec.kid_cue_zh and spec.kid_cue_en
        assert spec.blendshape_targets, f"{spec.viseme_id} must define blendshape targets"
        for feature, bounds in spec.blendshape_targets.items():
            assert 0.0 <= bounds.min <= bounds.max <= 1.0, f"Invalid range for {spec.viseme_id}.{feature}"
            assert bounds.weight > 0.0


def test_curriculum_units_words_and_dialogues_integrity() -> None:
    store = CurriculumStore()
    units = store.curriculum_catalog.units

    assert len(units) == 3
    all_words = [w for u in units for w in u.words]
    assert 12 <= len(all_words) <= 15

    covered_primary_visemes = set()
    known_visemes = set(ALL_VISEME_IDS)

    for unit in units:
        assert len(unit.dialogue_turns) == 3
        for idx, turn in enumerate(unit.dialogue_turns, start=1):
            assert turn.turn_index == idx
            assert turn.target_viseme_id in known_visemes
            assert turn.expected_keywords
            assert turn.sample_child_replies

        for word in unit.words:
            assert word.primary_viseme_id in known_visemes
            assert word.viseme_sequence
            for seq_viseme in word.viseme_sequence:
                assert seq_viseme in known_visemes
            assert word.phonics_chunks
            covered_primary_visemes.add(word.primary_viseme_id)

    # Every one of the 10 core visemes should be practiced as a primary target across Units 1-3
    assert covered_primary_visemes == known_visemes
