from __future__ import annotations

from copy import deepcopy
from typing import Any


STATE_VERSION = 8


def create_initial_scenario_state(
    character_ids: set[str],
    *,
    causal_debts: dict[str, Any] | None = None,
    traceability: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Create the compact cumulative state passed into scenario generation."""
    if (causal_debts is None) != (traceability is None):
        raise ValueError(
            "Causal debts and scenario outline traceability must be supplied together"
        )
    return {
        "state_version": STATE_VERSION,
        "current_section": None,
        "current_subsection": None,
        "character_locations": {
            character_id: None for character_id in sorted(character_ids)
        },
        "possessions": {character_id: [] for character_id in sorted(character_ids)},
        "known_information": [],
        "explanation_ledger": {
            "explained_concepts": [],
            "demonstrated_claims": [],
            "forbidden_restatements": [],
        },
        "relationship_changes": [],
        "introduced_entities": [],
        "occurred_events": [],
        "state_change_history": [],
        "causal_debt_queue": (
            _initialize_causal_debt_queue(causal_debts, traceability)
            if causal_debts is not None and traceability is not None
            else []
        ),
        "unresolved_plot_threads": [],
        "plan_progress": {
            "completed_event_ids": [],
            "open_thread_ids": [],
            "planted_clue_ids": [],
            "paid_off_clue_ids": [],
            "character_arc_changes": [],
            "last_planned_state_summary": None,
        },
        "recent_context": None,
    }


def advance_scenario_state(
    previous_state: dict[str, Any],
    *,
    chapter_no: int,
    subsection_no: int,
    outline_section: dict[str, Any],
    generated_section: dict[str, Any],
) -> dict[str, Any]:
    """Merge explicit output updates into compact cumulative story state."""
    state = deepcopy(previous_state)
    state["state_version"] = STATE_VERSION
    state["current_section"] = {
        "chapter_no": chapter_no,
        "section_no": outline_section["section_no"],
    }
    state["current_subsection"] = subsection_no
    updates = generated_section["state_updates"]
    character_ids = set(state["character_locations"])

    for location_update in updates["character_locations"]:
        character_id = location_update["character_id"]
        if character_id not in character_ids:
            raise ValueError(
                f"Scenario state update contains unknown character {character_id!r}"
            )
        state["character_locations"][character_id] = location_update["location_id"]

    for possession_update in updates["possessions"]:
        character_id = possession_update["character_id"]
        if character_id not in character_ids:
            raise ValueError(
                f"Scenario state update contains unknown character {character_id!r}"
            )
        state["possessions"][character_id] = _unique_strings(
            possession_update["items"]
        )

    state["known_information"] = _merge_strings(
        state["known_information"], updates["known_information"]
    )
    ledger = state["explanation_ledger"]
    for field in (
        "explained_concepts",
        "demonstrated_claims",
        "forbidden_restatements",
    ):
        ledger[field] = _merge_strings(ledger[field], updates.get(field, []))
    state["relationship_changes"] = _merge_strings(
        state["relationship_changes"], updates["relationship_changes"]
    )
    state["introduced_entities"] = _merge_entities(
        state["introduced_entities"], updates["introduced_entities"]
    )

    occurred_events = list(state["occurred_events"])
    completed_event_id_list = updates["completed_event_ids"]
    completed_event_ids = set(completed_event_id_list)
    causal_links_by_event = {
        link["event_id"]: link for link in outline_section.get("causal_links", [])
    }
    for event in outline_section["key_events"]:
        if event["event_id"] not in completed_event_ids:
            continue
        event_record = {
            "chapter_no": chapter_no,
            "section_no": outline_section["section_no"],
            "subsection_no": subsection_no,
            "event_id": event["event_id"],
            "description": event["description"],
            "causal_link": deepcopy(causal_links_by_event.get(event["event_id"])),
        }
        if event_record not in occurred_events:
            occurred_events.append(event_record)
    state["occurred_events"] = occurred_events
    state["state_change_history"] = _merge_state_change_evidence(
        state["state_change_history"], updates["state_change_evidence"]
    )

    resolved = set(updates["resolved_plot_threads"])
    state["unresolved_plot_threads"] = [
        thread
        for thread in _merge_strings(
            state["unresolved_plot_threads"],
            updates["unresolved_plot_threads"],
        )
        if thread not in resolved
    ]
    planned = _planned_updates_for_completed_events(
        outline_section, completed_event_ids
    )
    progress = state["plan_progress"]
    progress["completed_event_ids"] = _merge_strings(
        progress["completed_event_ids"], completed_event_id_list
    )
    state["causal_debt_queue"] = _advance_causal_debt_queue(
        state["causal_debt_queue"],
        completed_event_ids=set(progress["completed_event_ids"]),
        current_event_ids=completed_event_id_list,
    )
    resolved_planned = set(planned["resolved_thread_ids"])
    progress["open_thread_ids"] = [
        item
        for item in _merge_strings(
            progress["open_thread_ids"],
            planned["opened_thread_ids"],
        )
        if item not in resolved_planned
    ]
    progress["planted_clue_ids"] = _merge_strings(
        progress["planted_clue_ids"], planned["planted_clue_ids"]
    )
    progress["paid_off_clue_ids"] = _merge_strings(
        progress["paid_off_clue_ids"], planned["paid_off_clue_ids"]
    )
    progress["character_arc_changes"] = _merge_arc_changes(
        progress["character_arc_changes"], planned["character_arc_changes"]
    )
    if planned["resulting_state_summary"] is not None:
        progress["last_planned_state_summary"] = planned[
            "resulting_state_summary"
        ]
    state["recent_context"] = updates["continuity_summary"]
    validate_scenario_state(state, expected_character_ids=character_ids)
    return state


def validate_scenario_state(
    state: dict[str, Any],
    *,
    expected_character_ids: set[str] | None = None,
) -> None:
    """Reject incomplete or structurally unsafe persisted state."""
    required = {
        "state_version",
        "current_section",
        "current_subsection",
        "character_locations",
        "possessions",
        "known_information",
        "explanation_ledger",
        "relationship_changes",
        "introduced_entities",
        "occurred_events",
        "state_change_history",
        "causal_debt_queue",
        "unresolved_plot_threads",
        "plan_progress",
        "recent_context",
    }
    if not isinstance(state, dict) or set(state) != required:
        raise ValueError("Scenario state has missing or unknown fields")
    if state["state_version"] != STATE_VERSION:
        raise ValueError("Unsupported scenario state version")
    if not isinstance(state["character_locations"], dict):
        raise ValueError("Scenario character_locations must be an object")
    if not isinstance(state["possessions"], dict) or any(
        not isinstance(items, list) for items in state["possessions"].values()
    ):
        raise ValueError("Scenario possessions must map character IDs to arrays")
    if expected_character_ids is not None:
        if set(state["character_locations"]) != expected_character_ids:
            raise ValueError("Scenario character_locations has inconsistent character IDs")
        if set(state["possessions"]) != expected_character_ids:
            raise ValueError("Scenario possessions has inconsistent character IDs")
    for field in (
        "known_information",
        "relationship_changes",
        "introduced_entities",
        "occurred_events",
        "state_change_history",
        "causal_debt_queue",
        "unresolved_plot_threads",
    ):
        if not isinstance(state[field], list):
            raise ValueError(f"Scenario {field} must be an array")
    state_change_ids: set[str] = set()
    required_change_fields = {
        "state_change_id",
        "affected_state_fields",
        "description",
        "evidence_event_ids",
        "effective_event_id",
    }
    for item in state["state_change_history"]:
        if not isinstance(item, dict) or set(item) != required_change_fields:
            raise ValueError("Scenario state_change_history contains an invalid item")
        change_id = item["state_change_id"]
        if change_id in state_change_ids:
            raise ValueError("Scenario state_change_history contains duplicate IDs")
        state_change_ids.add(change_id)
        if item["effective_event_id"] not in item["evidence_event_ids"]:
            raise ValueError(
                "Scenario state change effective event must be one of its evidence events"
            )
    occurred_event_ids = {
        item["event_id"] for item in state["occurred_events"]
    }
    for item in state["state_change_history"]:
        unknown_evidence = set(item["evidence_event_ids"]) - occurred_event_ids
        if unknown_evidence:
            raise ValueError(
                "Scenario state change cites events absent from occurred_events: "
                f"{sorted(unknown_evidence)}"
            )
    _validate_causal_debt_queue(
        state["causal_debt_queue"],
        occurred_event_ids=occurred_event_ids,
    )
    ledger = state["explanation_ledger"]
    ledger_fields = {
        "explained_concepts",
        "demonstrated_claims",
        "forbidden_restatements",
    }
    if not isinstance(ledger, dict) or set(ledger) != ledger_fields:
        raise ValueError("Scenario explanation_ledger has missing or unknown fields")
    if any(not isinstance(ledger[field], list) for field in ledger_fields):
        raise ValueError("Scenario explanation_ledger fields must be arrays")
    if state["current_section"] is not None and not isinstance(
        state["current_section"], dict
    ):
        raise ValueError("Scenario current_section must be an object or null")
    if state["current_subsection"] is not None and (
        not isinstance(state["current_subsection"], int)
        or state["current_subsection"] <= 0
    ):
        raise ValueError("Scenario current_subsection must be a positive integer or null")
    if state["recent_context"] is not None and not isinstance(
        state["recent_context"], str
    ):
        raise ValueError("Scenario recent_context must be a string or null")
    progress = state["plan_progress"]
    progress_fields = {
        "completed_event_ids",
        "open_thread_ids",
        "planted_clue_ids",
        "paid_off_clue_ids",
        "character_arc_changes",
        "last_planned_state_summary",
    }
    if not isinstance(progress, dict) or set(progress) != progress_fields:
        raise ValueError("Scenario plan_progress has missing or unknown fields")
    for field in progress_fields - {"last_planned_state_summary"}:
        if not isinstance(progress[field], list):
            raise ValueError(f"Scenario plan_progress.{field} must be an array")
    if any(
        not isinstance(item, dict)
        or set(item) != {"character_id", "description"}
        for item in progress["character_arc_changes"]
    ):
        raise ValueError(
            "Scenario plan_progress.character_arc_changes contains an invalid item"
        )
    if progress["last_planned_state_summary"] is not None and not isinstance(
        progress["last_planned_state_summary"], str
    ):
        raise ValueError(
            "Scenario plan_progress.last_planned_state_summary must be a string or null"
        )


def _planned_updates_for_completed_events(
    outline_section: dict[str, Any], completed_event_ids: set[str]
) -> dict[str, Any]:
    combined: dict[str, Any] = {
        "opened_thread_ids": [],
        "resolved_thread_ids": [],
        "planted_clue_ids": [],
        "paid_off_clue_ids": [],
        "character_arc_changes": [],
        "resulting_state_summary": None,
    }
    for subsection in outline_section.get("subsections", []):
        subsection_event_ids = {
            event["event_id"] for event in subsection["key_events"]
        }
        if not subsection_event_ids.intersection(completed_event_ids):
            continue
        updates = subsection["planned_state_updates"]
        for field in (
            "opened_thread_ids",
            "resolved_thread_ids",
            "planted_clue_ids",
            "paid_off_clue_ids",
            "character_arc_changes",
        ):
            if field == "character_arc_changes":
                combined[field] = _merge_arc_changes(
                    combined[field], updates[field]
                )
            else:
                combined[field] = _merge_strings(combined[field], updates[field])
        combined["resulting_state_summary"] = updates["resulting_state_summary"]
    return combined


def _unique_strings(items: list[str]) -> list[str]:
    return list(dict.fromkeys(items))


def _merge_strings(existing: list[str], updates: list[str]) -> list[str]:
    return _unique_strings([*existing, *updates])


def _merge_arc_changes(
    existing: list[dict[str, str]], updates: list[dict[str, str]]
) -> list[dict[str, str]]:
    result = deepcopy(existing)
    for item in updates:
        if item not in result:
            result.append(deepcopy(item))
    return result


def _merge_entities(
    existing: list[dict[str, Any]], updates: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    by_id = {item["entity_id"]: deepcopy(item) for item in existing}
    for item in updates:
        by_id[item["entity_id"]] = deepcopy(item)
    return list(by_id.values())


def _merge_state_change_evidence(
    existing: list[dict[str, Any]], updates: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    by_id = {item["state_change_id"]: deepcopy(item) for item in existing}
    for item in updates:
        change_id = item["state_change_id"]
        if change_id in by_id and by_id[change_id] != item:
            raise ValueError(
                f"State change evidence ID {change_id!r} was reused with different data"
            )
        by_id[change_id] = deepcopy(item)
    return list(by_id.values())


def _initialize_causal_debt_queue(
    causal_debts: dict[str, Any],
    traceability: dict[str, Any],
) -> list[dict[str, Any]]:
    if causal_debts["plot_id"] != traceability["plot_id"]:
        raise ValueError("Causal debt plan and traceability plot IDs differ")
    beat_event_ids: dict[str, list[str]] = {}
    seen_event_ids: set[str] = set()
    for chapter in traceability["chapters"]:
        for section in chapter["sections"]:
            for mapping in section["beat_event_mappings"]:
                event_id = mapping["event_id"]
                if event_id in seen_event_ids:
                    raise ValueError(
                        f"Traceability contains duplicate event ID {event_id!r}"
                    )
                seen_event_ids.add(event_id)
                beat_event_ids.setdefault(mapping["beat_id"], []).append(event_id)

    queue: list[dict[str, Any]] = []
    seen_debt_ids: set[str] = set()
    for debt in causal_debts["causal_debts"]:
        debt_id = debt["causal_debt_id"]
        if debt_id in seen_debt_ids:
            raise ValueError(f"Duplicate causal debt ID {debt_id!r}")
        seen_debt_ids.add(debt_id)

        def events_for(beat_id: str | None, field: str) -> list[str]:
            if beat_id is None:
                return []
            if beat_id not in beat_event_ids:
                raise ValueError(
                    f"Causal debt {debt_id!r} {field} references beat "
                    f"{beat_id!r} without runtime events"
                )
            return list(beat_event_ids[beat_id])

        condition_event_ids: list[str] = []
        manual_conditions: list[dict[str, str]] = []
        for condition in debt["manifestation_conditions"]:
            if condition["condition_type"] == "beat_completed":
                condition_event_ids = _merge_strings(
                    condition_event_ids,
                    events_for(condition["reference_id"], "condition"),
                )
            else:
                manual_conditions.append(deepcopy(condition))

        queue.append(
            {
                "causal_debt_id": debt_id,
                "delayed_consequence": debt["delayed_consequence"],
                "planned_ending_status": debt["planned_ending_status"],
                "runtime_status": "scheduled",
                "source_event_ids": events_for(
                    debt["source_beat_id"], "source_beat_id"
                ),
                "earliest_manifestation_event_ids": events_for(
                    debt["earliest_manifestation_beat_id"],
                    "earliest_manifestation_beat_id",
                ),
                "manifestation_condition_event_ids": condition_event_ids,
                "manual_manifestation_conditions": manual_conditions,
                "deadline_event_ids": events_for(
                    debt["deadline_beat_id"], "deadline_beat_id"
                ),
                "payoff_event_ids": events_for(
                    debt["planned_payoff_beat_id"],
                    "planned_payoff_beat_id",
                ),
                "registered_event_id": None,
                "manifested_event_id": None,
                "resolved_event_id": None,
                "deadline_passed": False,
                "schedule_deviations": [],
            }
        )
    return queue


def _advance_causal_debt_queue(
    queue: list[dict[str, Any]],
    *,
    completed_event_ids: set[str],
    current_event_ids: list[str],
) -> list[dict[str, Any]]:
    advanced = deepcopy(queue)
    current_event_id = current_event_ids[-1] if current_event_ids else None
    for debt in advanced:
        source_complete = set(debt["source_event_ids"]) <= completed_event_ids
        if debt["runtime_status"] == "scheduled" and source_complete:
            debt["runtime_status"] = "pending"
            debt["registered_event_id"] = current_event_id

        earliest_complete = (
            not debt["earliest_manifestation_event_ids"]
            or set(debt["earliest_manifestation_event_ids"])
            <= completed_event_ids
        )
        conditions_complete = (
            not debt["manual_manifestation_conditions"]
            and set(debt["manifestation_condition_event_ids"])
            <= completed_event_ids
        )
        if (
            debt["runtime_status"] == "pending"
            and earliest_complete
            and conditions_complete
        ):
            debt["runtime_status"] = "manifested"
            debt["manifested_event_id"] = current_event_id

        payoff_complete = (
            bool(debt["payoff_event_ids"])
            and set(debt["payoff_event_ids"]) <= completed_event_ids
        )
        if payoff_complete and debt["runtime_status"] != "resolved":
            if debt["manifested_event_id"] is None:
                debt["manifested_event_id"] = current_event_id
            debt["runtime_status"] = "resolved"
            debt["resolved_event_id"] = current_event_id

        deadline_complete = (
            bool(debt["deadline_event_ids"])
            and set(debt["deadline_event_ids"]) <= completed_event_ids
        )
        if deadline_complete and debt["runtime_status"] != "resolved":
            debt["deadline_passed"] = True
            if "deadline_passed_unresolved" not in debt["schedule_deviations"]:
                debt["schedule_deviations"].append(
                    "deadline_passed_unresolved"
                )
    return advanced


def _validate_causal_debt_queue(
    queue: list[dict[str, Any]],
    *,
    occurred_event_ids: set[str],
) -> None:
    required_fields = {
        "causal_debt_id",
        "delayed_consequence",
        "planned_ending_status",
        "runtime_status",
        "source_event_ids",
        "earliest_manifestation_event_ids",
        "manifestation_condition_event_ids",
        "manual_manifestation_conditions",
        "deadline_event_ids",
        "payoff_event_ids",
        "registered_event_id",
        "manifested_event_id",
        "resolved_event_id",
        "deadline_passed",
        "schedule_deviations",
    }
    valid_statuses = {"scheduled", "pending", "manifested", "resolved"}
    seen_ids: set[str] = set()
    for debt in queue:
        if not isinstance(debt, dict) or set(debt) != required_fields:
            raise ValueError("Scenario causal_debt_queue contains an invalid item")
        debt_id = debt["causal_debt_id"]
        if debt_id in seen_ids:
            raise ValueError("Scenario causal_debt_queue contains duplicate IDs")
        seen_ids.add(debt_id)
        if debt["runtime_status"] not in valid_statuses:
            raise ValueError(f"Causal debt {debt_id!r} has an invalid runtime status")
        for field in (
            "source_event_ids",
            "earliest_manifestation_event_ids",
            "manifestation_condition_event_ids",
            "deadline_event_ids",
            "payoff_event_ids",
            "schedule_deviations",
        ):
            if not isinstance(debt[field], list):
                raise ValueError(f"Causal debt {debt_id!r} {field} must be an array")
        if not isinstance(debt["manual_manifestation_conditions"], list):
            raise ValueError(
                f"Causal debt {debt_id!r} manual conditions must be an array"
            )
        if not isinstance(debt["deadline_passed"], bool):
            raise ValueError(
                f"Causal debt {debt_id!r} deadline_passed must be a boolean"
            )
        for field in (
            "registered_event_id",
            "manifested_event_id",
            "resolved_event_id",
        ):
            event_id = debt[field]
            if event_id is not None and event_id not in occurred_event_ids:
                raise ValueError(
                    f"Causal debt {debt_id!r} {field} references an event "
                    "absent from occurred_events"
                )
        if debt["runtime_status"] != "scheduled" and debt["registered_event_id"] is None:
            raise ValueError(f"Causal debt {debt_id!r} is active but unregistered")
        if debt["runtime_status"] == "scheduled" and any(
            debt[field] is not None
            for field in (
                "registered_event_id",
                "manifested_event_id",
                "resolved_event_id",
            )
        ):
            raise ValueError(
                f"Causal debt {debt_id!r} is scheduled but has runtime events"
            )
        if debt["runtime_status"] == "pending" and any(
            debt[field] is not None
            for field in ("manifested_event_id", "resolved_event_id")
        ):
            raise ValueError(
                f"Causal debt {debt_id!r} is pending but has later runtime events"
            )
        if (
            debt["runtime_status"] == "manifested"
            and debt["manifested_event_id"] is None
        ):
            raise ValueError(
                f"Causal debt {debt_id!r} is manifested without an event"
            )
        if debt["runtime_status"] == "resolved" and debt["resolved_event_id"] is None:
            raise ValueError(f"Causal debt {debt_id!r} is resolved without an event")
