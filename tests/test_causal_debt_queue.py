from __future__ import annotations

import pytest

from pipeline.scenario_state import (
    advance_scenario_state,
    create_initial_scenario_state,
    validate_scenario_state,
)


def _traceability() -> dict:
    return {
        "plot_id": "plot-test",
        "chapters": [
            {
                "chapter_no": 1,
                "chapter_id": "chapter-test",
                "sections": [
                    {
                        "section_no": index,
                        "scene_id": f"scene-{index}",
                        "beat_event_mappings": [
                            {
                                "beat_id": f"beat-{index}",
                                "scene_functions": ["execution"],
                                "event_id": f"phase-{index}-beat-1",
                            }
                        ],
                    }
                    for index in range(1, 4)
                ],
            }
        ],
    }


def _debt(*, intentionally_open: bool = False) -> dict:
    return {
        "plot_id": "plot-test",
        "causal_debts": [
            {
                "causal_debt_id": "debt-test",
                "source_beat_id": "beat-1",
                "source_decision": "Act now.",
                "immediate_result": "The action succeeds.",
                "delayed_consequence": "The cost appears later.",
                "earliest_manifestation_beat_id": "beat-2",
                "deadline_beat_id": "beat-3",
                "manifestation_conditions": [
                    {
                        "condition_type": "beat_completed",
                        "reference_id": "beat-2",
                        "description": "The second beat completes.",
                    }
                ],
                "planned_payoff_beat_id": None if intentionally_open else "beat-3",
                "affected_state_fields": ["character_state"],
                "planned_ending_status": (
                    "intentionally_open" if intentionally_open else "resolved"
                ),
                "ending_intent": "Keep or collect the delayed cost.",
            }
        ],
    }


def _advance(state: dict, index: int) -> dict:
    event_id = f"phase-{index}-beat-1"
    return advance_scenario_state(
        state,
        chapter_no=1,
        subsection_no=1,
        outline_section={
            "section_no": index,
            "key_events": [
                {
                    "event_id": event_id,
                    "description": f"Complete beat {index}.",
                }
            ],
        },
        generated_section={
            "state_updates": {
                "character_locations": [],
                "possessions": [],
                "known_information": [],
                "explained_concepts": [],
                "demonstrated_claims": [],
                "forbidden_restatements": [],
                "relationship_changes": [],
                "introduced_entities": [],
                "unresolved_plot_threads": [],
                "resolved_plot_threads": [],
                "state_change_evidence": [
                    {
                        "state_change_id": f"change-{index}",
                        "affected_state_fields": ["character_state"],
                        "description": f"Beat {index} changes the state.",
                        "evidence_event_ids": [event_id],
                        "effective_event_id": event_id,
                    }
                ],
                "completed_event_ids": [event_id],
                "continuity_summary": f"Beat {index} completed.",
            }
        },
    )


def test_causal_debt_queue_advances_by_completed_event_ids() -> None:
    state = create_initial_scenario_state(
        {"c001"},
        causal_debts=_debt(),
        traceability=_traceability(),
    )
    assert state["causal_debt_queue"][0]["runtime_status"] == "scheduled"

    state = _advance(state, 1)
    assert state["causal_debt_queue"][0]["runtime_status"] == "pending"
    assert (
        state["causal_debt_queue"][0]["registered_event_id"]
        == "phase-1-beat-1"
    )

    state = _advance(state, 2)
    assert state["causal_debt_queue"][0]["runtime_status"] == "manifested"

    state = _advance(state, 3)
    debt = state["causal_debt_queue"][0]
    assert debt["runtime_status"] == "resolved"
    assert debt["resolved_event_id"] == "phase-3-beat-1"
    assert debt["deadline_passed"] is False


def test_unpaid_debt_records_deadline_deviation_without_stopping() -> None:
    state = create_initial_scenario_state(
        {"c001"},
        causal_debts=_debt(intentionally_open=True),
        traceability=_traceability(),
    )
    for index in range(1, 4):
        state = _advance(state, index)

    debt = state["causal_debt_queue"][0]
    assert debt["runtime_status"] == "manifested"
    assert debt["deadline_passed"] is True
    assert debt["schedule_deviations"] == ["deadline_passed_unresolved"]


def test_queue_initialization_rejects_a_beat_without_runtime_events() -> None:
    causal_debts = _debt()
    causal_debts["causal_debts"][0]["source_beat_id"] = "beat-missing"

    with pytest.raises(ValueError, match="without runtime events"):
        create_initial_scenario_state(
            {"c001"},
            causal_debts=causal_debts,
            traceability=_traceability(),
        )


def test_queue_checkpoint_rejects_unknown_runtime_event_reference() -> None:
    state = create_initial_scenario_state(
        {"c001"},
        causal_debts=_debt(),
        traceability=_traceability(),
    )
    state["causal_debt_queue"][0]["runtime_status"] = "pending"
    state["causal_debt_queue"][0]["registered_event_id"] = "phase-9-beat-9"

    with pytest.raises(ValueError, match="absent from occurred_events"):
        validate_scenario_state(state)
