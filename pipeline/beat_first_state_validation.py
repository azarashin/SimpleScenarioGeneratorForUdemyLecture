from __future__ import annotations

import re
from typing import Any


class BeatFirstStateValidationError(ValueError):
    def __init__(self, issues: list[str]) -> None:
        if not issues:
            raise ValueError(
                "BeatFirstStateValidationError requires at least one issue"
            )
        self.issues = tuple(issues)
        super().__init__(
            f"Beat-first state validation failed ({len(issues)} issue(s)): "
            + "; ".join(issues)
        )


def validate_subsection_state_realization(
    *,
    subsection: dict[str, Any],
    generated_section: dict[str, Any],
) -> None:
    """Require structured evidence for every beat-first state commitment."""
    issues: list[str] = []
    planned = subsection["planned_state_updates"]
    actual = generated_section["state_updates"]
    expected_event_ids = [
        event["event_id"] for event in subsection["key_events"]
    ]
    if actual["completed_event_ids"] != expected_event_ids:
        issues.append(
            "completed event IDs differ from the target subsection"
        )
    _require_values(
        planned["known_information"],
        actual["known_information"],
        "known_information",
        issues,
    )
    _require_values(
        planned["relationship_changes"],
        actual["relationship_changes"],
        "relationship_changes",
        issues,
    )
    _require_values(
        planned["opened_thread_ids"],
        actual["unresolved_plot_threads"],
        "opened plot threads",
        issues,
    )
    _require_values(
        planned["resolved_thread_ids"],
        actual["resolved_plot_threads"],
        "resolved plot threads",
        issues,
    )
    planned_summary = _normalize(planned["resulting_state_summary"])
    actual_summary = _normalize(actual["continuity_summary"])
    if planned_summary not in actual_summary:
        issues.append(
            "continuity_summary does not attest the planned resulting state"
        )
    _raise_if_issues(issues)


def validate_section_state_realization(
    *,
    outline_section: dict[str, Any],
    generated_section: dict[str, Any],
) -> None:
    """Validate the merged or reviewed section against all subsection contracts."""
    issues: list[str] = []
    subsections = outline_section.get("subsections", [])
    actual = generated_section["state_updates"]
    expected_event_ids = [
        event["event_id"]
        for subsection in subsections
        for event in subsection["key_events"]
    ]
    if actual["completed_event_ids"] != expected_event_ids:
        issues.append(
            "section completed event IDs differ from subsection contracts"
        )
    all_resolved_thread_ids = {
        value
        for subsection in subsections
        for value in subsection["planned_state_updates"]["resolved_thread_ids"]
    }
    for planned_field, actual_field in (
        ("known_information", "known_information"),
        ("relationship_changes", "relationship_changes"),
        ("opened_thread_ids", "unresolved_plot_threads"),
        ("resolved_thread_ids", "resolved_plot_threads"),
    ):
        expected = [
            value
            for subsection in subsections
            for value in subsection["planned_state_updates"][planned_field]
        ]
        if planned_field == "opened_thread_ids":
            expected = [
                value for value in expected
                if value not in all_resolved_thread_ids
            ]
        _require_values(
            expected,
            actual[actual_field],
            planned_field,
            issues,
        )
    final_summary = subsections[-1]["planned_state_updates"][
        "resulting_state_summary"
    ]
    if _normalize(final_summary) not in _normalize(actual["continuity_summary"]):
        issues.append(
            "section continuity_summary omits its final resulting state"
        )
    _raise_if_issues(issues)


def validate_final_beat_first_state(
    *,
    outline: dict[str, Any],
    traceability: dict[str, Any],
    final_state: dict[str, Any],
) -> None:
    issues: list[str] = []
    expected_event_ids = [
        mapping["event_id"]
        for chapter in traceability["chapters"]
        for section in chapter["sections"]
        for mapping in section["beat_event_mappings"]
    ]
    progress = final_state["plan_progress"]
    if progress["completed_event_ids"] != expected_event_ids:
        issues.append(
            "cumulative completed events differ from traceability"
        )
    occurred_event_ids = [
        item["event_id"] for item in final_state["occurred_events"]
    ]
    if occurred_event_ids != expected_event_ids:
        issues.append(
            "cumulative occurred events differ from traceability"
        )

    plan = outline["story_plan"]
    expected_open_threads = [
        item["thread_id"]
        for item in plan["plot_threads"]
        if item["resolve_event_id"] is None
    ]
    if progress["open_thread_ids"] != expected_open_threads:
        issues.append(
            "cumulative open plot threads differ from the story plan"
        )
    expected_planted = [item["clue_id"] for item in plan["foreshadowing"]]
    if set(progress["planted_clue_ids"]) != set(expected_planted):
        issues.append(
            "cumulative planted clues differ from the story plan"
        )
    if set(progress["paid_off_clue_ids"]) != set(expected_planted):
        issues.append(
            "cumulative paid-off clues differ from the story plan"
        )

    expected_arc_changes = [
        {
            "character_id": arc["character_id"],
            "description": update["description"],
        }
        for arc in plan["character_arcs"]
        for chapter in outline["chapters"]
        for section in chapter["sections"]
        for subsection in section.get("subsections", [])
        for update in subsection["planned_state_updates"][
            "character_arc_changes"
        ]
        if update["character_id"] == arc["character_id"]
    ]
    if {
        (item["character_id"], item["description"])
        for item in progress["character_arc_changes"]
    } != {
        (item["character_id"], item["description"])
        for item in _unique_dicts(expected_arc_changes)
    }:
        issues.append(
            "cumulative character arc changes differ from the outline"
        )

    all_subsections = [
        subsection
        for chapter in outline["chapters"]
        for section in chapter["sections"]
        for subsection in section.get("subsections", [])
    ]
    expected_final_summary = all_subsections[-1]["planned_state_updates"][
        "resulting_state_summary"
    ]
    if progress["last_planned_state_summary"] != expected_final_summary:
        issues.append(
            "cumulative final planned state summary is stale"
        )

    expected_information = [
        value
        for subsection in all_subsections
        for value in subsection["planned_state_updates"]["known_information"]
    ]
    _require_values(
        expected_information,
        final_state["known_information"],
        "cumulative known information",
        issues,
    )
    expected_relationships = [
        value
        for subsection in all_subsections
        for value in subsection["planned_state_updates"]["relationship_changes"]
    ]
    _require_values(
        expected_relationships,
        final_state["relationship_changes"],
        "cumulative relationship changes",
        issues,
    )
    _raise_if_issues(issues)


def _require_values(
    expected: list[str],
    actual: list[str],
    label: str,
    issues: list[str],
) -> None:
    missing = [item for item in expected if item not in actual]
    if missing:
        issues.append(f"{label} omit planned values: {missing}")


def _normalize(value: str) -> str:
    return re.sub(r"\s+", "", value).casefold()


def _unique_dicts(items: list[dict[str, str]]) -> list[dict[str, str]]:
    result: list[dict[str, str]] = []
    for item in items:
        if item not in result:
            result.append(item)
    return result


def _raise_if_issues(issues: list[str]) -> None:
    if issues:
        raise BeatFirstStateValidationError(issues)
