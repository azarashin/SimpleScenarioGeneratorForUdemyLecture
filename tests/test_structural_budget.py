from __future__ import annotations

import pytest

from pipeline.errors import ConsistencyCheckError
from pipeline.scenario_quality import (
    LocallyRepairableScenarioQualityError,
    ScenarioBodyQualityChecker,
)
from pipeline.scenario_validators import (
    ScenarioSectionValidationContext,
    StructuralBudgetValidator,
    aggregate_structural_budget_ratios,
)
from pipeline.steps import GenerateSectionsStep


def _outline_section() -> dict:
    return {
        "participating_characters": ["c001"],
        "participant_presence": [
            {
                "character_id": "c001",
                "presence_mode": "in_person",
                "participation_status": "active",
            }
        ],
        "scene_location_id": "loc-room",
        "key_events": [{"event_id": "phase-1-beat-1"}],
        "subsections": [
            {
                "structural_budget": {
                    "target_characters": 20,
                    "beat_count": 1,
                    "scene_count": 1,
                    "dialogue_ratio": 0.5,
                    "narration_ratio": 0.5,
                    "state_changes_required": 1,
                    "major_decisions_required": 1,
                    "unresolved_elements_required": 1,
                }
            }
        ],
    }


def _generated_section() -> dict:
    return {
        "chapter_no": 1,
        "section_no": 1,
        "narrative_blocks": [
            {
                "block_id": "n1",
                "type": "narration",
                "text": "abcdefghij",
                "speaker_id": None,
            },
            {
                "block_id": "d1",
                "type": "dialogue",
                "text": "abcdefghij",
                "speaker_id": "c001",
            },
        ],
        "structure_metrics": {
            "scene_count": 1,
            "state_change_count": 1,
            "major_decision_count": 1,
        },
        "state_updates": {
            "character_locations": [
                {
                    "character_id": "c001",
                    "location": "Room",
                    "location_id": "loc-room",
                }
            ],
            "possessions": [],
            "known_information": [],
            "relationship_changes": [],
            "introduced_entities": [],
            "completed_event_ids": ["phase-1-beat-1"],
            "unresolved_plot_threads": ["What follows?"],
            "resolved_plot_threads": [],
            "state_change_evidence": [
                {
                    "state_change_id": "change-question",
                    "affected_state_fields": ["unresolved_plot_threads"],
                    "description": "The event opens a new question.",
                    "evidence_event_ids": ["phase-1-beat-1"],
                    "effective_event_id": "phase-1-beat-1",
                }
            ],
        },
    }


def _check(generated: dict) -> None:
    ScenarioBodyQualityChecker().check_section(
        generated_section=generated,
        outline_section=_outline_section(),
        valid_character_ids={"c001"},
        min_characters=1,
        max_characters=100,
        require_event_mentions=True,
    )


def test_structural_budget_accepts_realized_counts_and_ratios() -> None:
    _check(_generated_section())


def test_section_generation_repairs_persisted_unresolved_budget() -> None:
    subsection = _outline_section()["subsections"][0]
    subsection["structural_budget"]["unresolved_elements_required"] = 2
    subsection["planned_state_updates"] = {"opened_thread_ids": []}

    GenerateSectionsStep._reconcile_unresolved_element_budget(subsection)

    assert subsection["structural_budget"]["unresolved_elements_required"] == 0


def test_structural_budget_rejects_missing_major_decision() -> None:
    generated = _generated_section()
    generated["structure_metrics"]["major_decision_count"] = 0

    with pytest.raises(
        ConsistencyCheckError,
        match="major_decision_count",
    ) as caught:
        _check(generated)
    assert not isinstance(
        caught.value,
        LocallyRepairableScenarioQualityError,
    )


def test_structural_budget_rejects_unbalanced_prose_ratio() -> None:
    generated = _generated_section()
    generated["narrative_blocks"][1]["text"] = "a"

    with pytest.raises(
        LocallyRepairableScenarioQualityError,
        match="dialogue ratio",
    ):
        _check(generated)


def test_multi_subsection_budget_rejects_all_narration() -> None:
    outline = _outline_section()
    outline["subsections"].append(
        {
            "structural_budget": {
                **outline["subsections"][0]["structural_budget"],
                "target_characters": 20,
            }
        }
    )
    generated = _generated_section()
    generated["narrative_blocks"] = [
        {
            "block_id": "n1",
            "type": "narration",
            "text": "a" * 40,
            "speaker_id": None,
        }
    ]
    context = ScenarioSectionValidationContext(
        generated_section=generated,
        outline_section=outline,
        valid_character_ids={"c001"},
        min_characters=1,
        max_characters=100,
        require_event_mentions=False,
    )

    with pytest.raises(
        ConsistencyCheckError,
        match="dialogue ratio.*got 0.00",
    ):
        StructuralBudgetValidator().validate(context)


def test_multi_subsection_ratio_uses_target_character_weights() -> None:
    outline = _outline_section()
    outline["subsections"][0]["structural_budget"].update(
        {
            "target_characters": 20,
            "dialogue_ratio": 0.5,
            "narration_ratio": 0.5,
        }
    )
    second_budget = {
        **outline["subsections"][0]["structural_budget"],
        "target_characters": 60,
        "dialogue_ratio": 0.0,
        "narration_ratio": 1.0,
    }
    outline["subsections"].append(
        {"structural_budget": second_budget}
    )

    assert aggregate_structural_budget_ratios(outline) == (
        pytest.approx(0.125),
        pytest.approx(0.875),
    )
