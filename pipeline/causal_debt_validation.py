from __future__ import annotations

from typing import Any


class CausalDebtValidationError(ValueError):
    pass


def restore_causal_debt_source_decisions(
    *,
    beats: dict[str, Any],
    causal_debts: dict[str, Any],
) -> None:
    """Restore decision text copied from each selected source beat."""
    beat_by_id = {beat["beat_id"]: beat for beat in beats["beats"]}
    for debt in causal_debts["causal_debts"]:
        source_beat = beat_by_id.get(debt["source_beat_id"])
        if source_beat is not None:
            debt["source_decision"] = source_beat.get("decision")


def normalize_terminal_causal_debts(
    *,
    plot: dict[str, Any],
    causal_debts: dict[str, Any],
) -> None:
    """Keep debts sourced by the final beat open beyond the planned story."""
    ordered_ids = plot["main_beat_ids"]
    if not ordered_ids:
        return
    terminal_beat_id = ordered_ids[-1]
    for debt in causal_debts["causal_debts"]:
        if debt["source_beat_id"] != terminal_beat_id:
            continue
        debt["earliest_manifestation_beat_id"] = None
        debt["deadline_beat_id"] = None
        debt["planned_payoff_beat_id"] = None
        debt["planned_ending_status"] = "intentionally_open"


def validate_story_causal_debts(
    *,
    beats: dict[str, Any],
    plot: dict[str, Any],
    causal_debts: dict[str, Any],
) -> None:
    if causal_debts["plot_id"] != plot["plot_id"]:
        _fail("plot_id must match the reviewed story plot")

    beat_by_id = {beat["beat_id"]: beat for beat in beats["beats"]}
    ordered_ids = plot["main_beat_ids"]
    order = {beat_id: index for index, beat_id in enumerate(ordered_ids)}
    debt_ids: set[str] = set()
    source_ids: set[str] = set()

    for debt in causal_debts["causal_debts"]:
        debt_id = debt["causal_debt_id"]
        if debt_id in debt_ids:
            _fail(f"duplicate causal_debt_id: {debt_id}")
        debt_ids.add(debt_id)
        source_id = debt["source_beat_id"]
        source_ids.add(source_id)
        if source_id not in beat_by_id or source_id not in order:
            _fail(f"{debt_id} references an unknown source beat: {source_id}")
        source_beat = beat_by_id[source_id]
        if source_beat.get("decision") and debt["source_decision"] != source_beat[
            "decision"
        ]:
            _fail(f"{debt_id} must preserve its source beat decision")
        status = debt["planned_ending_status"]
        payoff_id = debt["planned_payoff_beat_id"]
        if status == "resolved" and payoff_id is None:
            _fail(f"{debt_id} is resolved but has no planned payoff")
        if status == "intentionally_open" and payoff_id is not None:
            _fail(f"{debt_id} is intentionally open but declares a payoff")

        referenced_ids = {
            debt[field]
            for field in (
                "earliest_manifestation_beat_id",
                "deadline_beat_id",
                "planned_payoff_beat_id",
            )
            if debt[field] is not None
        }
        unknown = referenced_ids - set(order)
        if unknown:
            _fail(f"{debt_id} references unknown schedule beats: {sorted(unknown)}")
        for beat_id in referenced_ids:
            if order[beat_id] <= order[source_id]:
                _fail(f"{debt_id} schedules a consequence before its source")

        earliest_id = debt["earliest_manifestation_beat_id"]
        deadline_id = debt["deadline_beat_id"]
        if earliest_id and deadline_id and order[deadline_id] < order[earliest_id]:
            _fail(f"{debt_id} deadline precedes earliest manifestation")
        if payoff_id and earliest_id and order[payoff_id] < order[earliest_id]:
            _fail(f"{debt_id} payoff precedes earliest manifestation")
        if payoff_id and deadline_id and order[payoff_id] > order[deadline_id]:
            _fail(f"{debt_id} payoff occurs after its deadline")

        for condition in debt["manifestation_conditions"]:
            if (
                condition["condition_type"] == "beat_completed"
                and condition["reference_id"] not in order
            ):
                _fail(
                    f"{debt_id} condition references an unknown beat: "
                    f"{condition['reference_id']}"
                )

    required_sources = {
        beat["beat_id"]
        for beat in beats["beats"]
        if beat.get("decision") or beat.get("irreversible_consequence")
    }
    missing_sources = required_sources - source_ids
    if missing_sources:
        _fail(
            "decisions or irreversible consequences lack causal debt plans: "
            f"{sorted(missing_sources)}"
        )


def _fail(message: str) -> None:
    raise CausalDebtValidationError(
        f"Causal debt validation failed: {message}"
    )
