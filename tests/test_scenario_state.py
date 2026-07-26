from __future__ import annotations

import json
from pathlib import Path

import pytest

from pipeline.engine import StepExecutionEngine
from pipeline.scenario_state import (
    advance_scenario_state,
    create_initial_scenario_state,
    validate_scenario_state,
)
from pipeline.steps import build_minimal_steps
from pipeline.steps import GenerateSectionsStep


def _section() -> dict[str, object]:
    return {
        "chapter_no": 1,
        "section_no": 1,
        "section_title": "Arrival",
        "narrative_blocks": [
            {
                "block_id": "b-1-1-1",
                "type": "narration",
                "text": "The character arrives at the library.",
                "speaker_id": None,
            }
        ],
        "state_updates": {
            "character_locations": [
                {
                    "character_id": "c001",
                    "location_id": "loc-library",
                    "location": "library",
                }
            ],
            "possessions": [
                {"character_id": "c001", "items": ["key", "archive map"]}
            ],
            "known_information": ["the sealed archive reacts to the key"],
            "explained_concepts": ["the key activates the archive seal"],
            "demonstrated_claims": ["access requires both the key and the map"],
            "forbidden_restatements": ["the key alone is not enough"],
            "relationship_changes": ["c001 now relies on c002"],
            "introduced_entities": [
                {
                    "entity_id": "place-archive",
                    "type": "location",
                    "name": "Sealed Archive",
                    "description": "A restricted room beneath the library",
                }
            ],
            "unresolved_plot_threads": ["who sealed the archive"],
            "resolved_plot_threads": ["who sent the letter"],
            "state_change_evidence": [
                {
                    "state_change_id": "change-arrival",
                    "affected_state_fields": [
                        "possessions",
                        "known_information",
                        "relationship_changes",
                        "introduced_entities",
                        "unresolved_plot_threads",
                        "resolved_plot_threads",
                    ],
                    "description": "Arrival changes the durable archive state.",
                    "evidence_event_ids": ["phase-1-beat-1"],
                    "effective_event_id": "phase-1-beat-1",
                }
            ],
            "completed_event_ids": ["phase-1-beat-1"],
            "continuity_summary": "They reached the sealed archive with a new map.",
        },
    }


def test_scenario_state_merges_durable_updates_into_compact_state() -> None:
    initial = create_initial_scenario_state({"c002", "c001"})
    initial["character_locations"]["c001"] = "loc-station"
    initial["possessions"]["c001"] = ["key"]
    initial["known_information"].append("the archive is locked")
    initial["relationship_changes"].append("c001 now trusts c002")
    initial["unresolved_plot_threads"].append("who sent the letter")
    section = _section()

    state = advance_scenario_state(
        initial,
        chapter_no=1,
        subsection_no=1,
        outline_section={
            "section_no": 1,
            "key_events": [
                {
                    "event_id": "phase-1-beat-1",
                    "description": "They arrive at the library.",
                }
            ],
        },
        generated_section=section,
    )

    validate_scenario_state(state)
    assert state["character_locations"]["c001"] == "loc-library"
    assert state["possessions"]["c001"] == ["key", "archive map"]
    assert state["known_information"] == [
        "the archive is locked",
        "the sealed archive reacts to the key",
    ]
    assert state["explanation_ledger"] == {
        "explained_concepts": ["the key activates the archive seal"],
        "demonstrated_claims": ["access requires both the key and the map"],
        "forbidden_restatements": ["the key alone is not enough"],
    }
    assert state["relationship_changes"] == [
        "c001 now trusts c002",
        "c001 now relies on c002",
    ]
    assert state["unresolved_plot_threads"] == ["who sealed the archive"]
    assert state["introduced_entities"][0]["entity_id"] == "place-archive"
    assert state["occurred_events"][-1]["event_id"] == "phase-1-beat-1"
    assert state["state_change_history"][0]["state_change_id"] == "change-arrival"
    assert state["recent_context"] == (
        "They reached the sealed archive with a new map."
    )
    assert state["current_subsection"] == 1
    assert state["plan_progress"]["completed_event_ids"] == [
        "phase-1-beat-1"
    ]
    assert state["plan_progress"]["last_planned_state_summary"] is None


def test_scenario_state_rejects_evidence_for_an_unrecorded_event() -> None:
    state = create_initial_scenario_state({"c001"})
    state["state_change_history"] = [
        {
            "state_change_id": "change-unknown",
            "affected_state_fields": ["character_state"],
            "description": "An unsupported belief change.",
            "evidence_event_ids": ["phase-9-beat-9"],
            "effective_event_id": "phase-9-beat-9",
        }
    ]

    with pytest.raises(ValueError, match="absent from occurred_events"):
        validate_scenario_state(state)


def test_thread_opened_and_resolved_by_same_event_does_not_remain_open() -> None:
    section = _section()
    section["state_updates"]["unresolved_plot_threads"] = ["thread-one-beat"]
    section["state_updates"]["resolved_plot_threads"] = ["thread-one-beat"]
    outline_section = {
        "section_no": 1,
        "key_events": [
            {
                "event_id": "phase-1-beat-1",
                "description": "A self-contained question is answered.",
            }
        ],
        "subsections": [
            {
                "key_events": [
                    {
                        "event_id": "phase-1-beat-1",
                        "description": "A self-contained question is answered.",
                    }
                ],
                "planned_state_updates": {
                    "opened_thread_ids": ["thread-one-beat"],
                    "resolved_thread_ids": ["thread-one-beat"],
                    "planted_clue_ids": [],
                    "paid_off_clue_ids": [],
                    "character_arc_changes": [],
                    "resulting_state_summary": "The question is settled.",
                },
            }
        ],
    }

    state = advance_scenario_state(
        create_initial_scenario_state({"c001", "c002"}),
        chapter_no=1,
        subsection_no=1,
        outline_section=outline_section,
        generated_section=section,
    )

    assert state["unresolved_plot_threads"] == []
    assert state["plan_progress"]["open_thread_ids"] == []


def test_scenario_state_rejects_updates_for_unknown_characters() -> None:
    section = _section()
    section["state_updates"]["character_locations"] = [
        {
            "character_id": "c999",
            "location_id": "loc-elsewhere",
            "location": "elsewhere",
        }
    ]

    with pytest.raises(ValueError, match="unknown character 'c999'"):
        advance_scenario_state(
            create_initial_scenario_state({"c001", "c002"}),
            chapter_no=1,
            subsection_no=1,
            outline_section={
                "section_no": 1,
                "key_events": [
                    {
                        "event_id": "phase-1-beat-1",
                        "description": "They arrive.",
                    }
                ],
            },
            generated_section=section,
        )


def test_section_checkpoint_state_is_restored_and_passed_to_next_prompt(
    make_context,
) -> None:
    context, _ = make_context()
    context.shared_data["input"]["scenario_idea"]["target_length"] = {
        "chapter_count": 1,
        "sections_per_chapter": 2,
    }
    provider = context.text_generation_provider

    StepExecutionEngine(build_minimal_steps()).run(context)

    first_checkpoint = (
        Path(context.artifacts_dir)
        / "sections"
        / "chapter-001-section-001.json"
    )
    payload = json.loads(first_checkpoint.read_text(encoding="utf-8"))
    state = payload["state_after"]
    validate_scenario_state(state)
    assert state["recent_context"] == payload["section"]["state_updates"][
        "continuity_summary"
    ]
    assert state["current_subsection"] == 1
    assert len(state["occurred_events"]) == 1
    assert state["occurred_events"][0]["causal_link"]["event_id"] == (
        "phase-1-beat-1"
    )
    assert state["plan_progress"]["completed_event_ids"] == [
        "phase-1-beat-1"
    ]
    assert state["plan_progress"]["last_planned_state_summary"]
    assert "character_locations" in provider.requests[1].prompt
    assert payload["section"]["narrative_blocks"][0]["text"] not in (
        provider.requests[1].prompt
    )
    assert state["recent_context"] in provider.requests[1].prompt
    assert "explanation_ledger" in provider.requests[1].prompt


def test_forward_progress_rejects_repeated_explanation() -> None:
    previous_state = create_initial_scenario_state({"c001"})
    previous_state["explanation_ledger"]["explained_concepts"] = [
        "profit and cash are different"
    ]
    section = _section()
    section["state_updates"]["explained_concepts"] = [
        "profit and cash are different"
    ]

    with pytest.raises(ValueError, match="already explained"):
        GenerateSectionsStep._validate_forward_progress(
            section,
            previous_state=previous_state,
            target_section={
                "key_events": [
                    {
                        "event_id": "phase-1-beat-1",
                        "description": "A new decision is made.",
                    }
                ]
            },
        )


def test_forward_progress_rejects_forbidden_restatement_in_prose() -> None:
    previous_state = create_initial_scenario_state({"c001"})
    previous_state["explanation_ledger"]["forbidden_restatements"] = [
        "short-term success guarantees nothing"
    ]
    section = _section()
    section["narrative_blocks"][0]["text"] = (
        "They repeat that short-term success guarantees nothing."
    )

    with pytest.raises(ValueError, match="forbidden prior conclusions"):
        GenerateSectionsStep._validate_forward_progress(
            section,
            previous_state=previous_state,
            target_section={
                "key_events": [
                    {
                        "event_id": "phase-1-beat-1",
                        "description": "A new decision is made.",
                    }
                ]
            },
        )
