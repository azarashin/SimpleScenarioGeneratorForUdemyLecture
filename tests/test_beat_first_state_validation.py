from __future__ import annotations

import json
from copy import deepcopy
from pathlib import Path

import pytest

from pipeline.beat_first_outline_conversion import convert_beat_first_outline
from pipeline.beat_first_state_validation import (
    BeatFirstStateValidationError,
    validate_final_beat_first_state,
    validate_section_state_realization,
    validate_subsection_state_realization,
)
from pipeline.scenario_state import (
    advance_scenario_state,
    create_initial_scenario_state,
)


EXAMPLES = Path(__file__).resolve().parent.parent / "examples" / "beat-first"


def _load(name: str):
    return json.loads((EXAMPLES / name).read_text(encoding="utf-8"))


@pytest.fixture
def converted():
    return convert_beat_first_outline(
        requirements=_load("story-requirements.json"),
        beats=_load("story-beats.reviewed.json"),
        plot=_load("story-plot.reviewed.json"),
        design=_load("story-design.json"),
        dynamics=_load("character-interaction-dynamics.json"),
        scenes=_load("story-scenes.reviewed.json"),
        chapters=_load("story-chapters.reviewed.json"),
    )


def _generated_for(subsection):
    planned = subsection["planned_state_updates"]
    event_ids = [
        event["event_id"] for event in subsection["key_events"]
    ]
    return {
        "state_updates": {
            "character_locations": [],
            "possessions": [],
            "known_information": list(planned["known_information"]),
            "relationship_changes": list(planned["relationship_changes"]),
            "introduced_entities": [],
            "unresolved_plot_threads": list(planned["opened_thread_ids"]),
            "resolved_plot_threads": list(planned["resolved_thread_ids"]),
            "state_change_evidence": [
                {
                    "state_change_id": (
                        f"change-{event_ids[-1].removeprefix('phase-')}"
                    ),
                    "affected_state_fields": ["character_state"],
                    "description": planned["resulting_state_summary"],
                    "evidence_event_ids": event_ids,
                    "effective_event_id": event_ids[-1],
                }
            ],
            "completed_event_ids": event_ids,
            "continuity_summary": (
                f"状態変化を完了した。{planned['resulting_state_summary']}"
            ),
        }
    }


def test_subsection_requires_planned_information_and_result_summary(converted):
    outline, _traceability = converted
    subsection = outline["chapters"][0]["sections"][0]["subsections"][0]
    generated = _generated_for(subsection)
    generated["state_updates"]["known_information"] = []

    with pytest.raises(BeatFirstStateValidationError, match="known_information"):
        validate_subsection_state_realization(
            subsection=subsection,
            generated_section=generated,
        )

    generated = _generated_for(subsection)
    generated["state_updates"]["continuity_summary"] = "イベントIDは完了した。"
    with pytest.raises(BeatFirstStateValidationError, match="resulting state"):
        validate_subsection_state_realization(
            subsection=subsection,
            generated_section=generated,
        )


def test_subsection_state_validation_reports_all_mismatches(converted):
    outline, _traceability = converted
    subsection = outline["chapters"][0]["sections"][0]["subsections"][0]
    generated = _generated_for(subsection)
    generated["state_updates"]["completed_event_ids"] = []
    generated["state_updates"]["known_information"] = []
    generated["state_updates"]["continuity_summary"] = "unrelated state"

    with pytest.raises(BeatFirstStateValidationError) as caught:
        validate_subsection_state_realization(
            subsection=subsection,
            generated_section=generated,
        )

    assert len(caught.value.issues) >= 3
    message = str(caught.value)
    assert "completed event IDs" in message
    assert "known_information" in message
    assert "continuity_summary" in message


def test_final_state_matches_all_planned_transitions(converted):
    outline, traceability = converted
    character_ids = {
        character_id
        for chapter in outline["chapters"]
        for section in chapter["sections"]
        for character_id in section["participating_characters"]
    }
    state = create_initial_scenario_state(character_ids)
    for chapter in outline["chapters"]:
        for section in chapter["sections"]:
            for subsection in section["subsections"]:
                target = {
                    **section,
                    "key_events": subsection["key_events"],
                    "causal_links": [
                        link
                        for link in section["causal_links"]
                        if link["event_id"]
                        in {
                            event["event_id"]
                            for event in subsection["key_events"]
                        }
                    ],
                    "subsections": [subsection],
                }
                state = advance_scenario_state(
                    state,
                    chapter_no=chapter["chapter_no"],
                    subsection_no=subsection["subsection_no"],
                    outline_section=target,
                    generated_section=_generated_for(subsection),
                )

    validate_final_beat_first_state(
        outline=outline,
        traceability=traceability,
        final_state=state,
    )

    invalid = deepcopy(state)
    invalid["plan_progress"]["completed_event_ids"].pop()
    with pytest.raises(BeatFirstStateValidationError, match="completed events"):
        validate_final_beat_first_state(
            outline=outline,
            traceability=traceability,
            final_state=invalid,
        )


def test_merged_section_cannot_drop_an_earlier_beat_state_update(converted):
    outline, _traceability = converted
    section = outline["chapters"][0]["sections"][1]
    generated_parts = [
        _generated_for(subsection) for subsection in section["subsections"]
    ]
    merged = deepcopy(generated_parts[-1])
    merged["state_updates"]["completed_event_ids"] = [
        event["event_id"]
        for subsection in section["subsections"]
        for event in subsection["key_events"]
    ]
    merged["state_updates"]["known_information"] = [
        value
        for part in generated_parts
        for value in part["state_updates"]["known_information"]
    ]
    for field in (
        "relationship_changes",
        "unresolved_plot_threads",
        "resolved_plot_threads",
    ):
        merged["state_updates"][field] = [
            value
            for part in generated_parts
            for value in part["state_updates"][field]
        ]

    validate_section_state_realization(
        outline_section=section,
        generated_section=merged,
    )

    merged["state_updates"]["known_information"] = generated_parts[-1][
        "state_updates"
    ]["known_information"]
    with pytest.raises(BeatFirstStateValidationError, match="known_information"):
        validate_section_state_realization(
            outline_section=section,
            generated_section=merged,
        )


def test_merged_section_may_omit_thread_resolved_in_same_section(converted):
    outline, _traceability = converted
    section = deepcopy(outline["chapters"][0]["sections"][0])
    subsection = section["subsections"][0]
    planned = subsection["planned_state_updates"]
    planned["opened_thread_ids"] = ["thread-one-beat"]
    planned["resolved_thread_ids"] = ["thread-one-beat"]
    generated = _generated_for(subsection)
    generated["state_updates"]["unresolved_plot_threads"] = []

    validate_section_state_realization(
        outline_section=section,
        generated_section=generated,
    )
