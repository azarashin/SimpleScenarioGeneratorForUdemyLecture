from __future__ import annotations

from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True, slots=True)
class CausalDebtValidationIssue:
    code: str
    path: str
    message: str
    entity_id: str | None = None


class CausalDebtValidationError(ValueError):
    def __init__(self, issues: list[CausalDebtValidationIssue]) -> None:
        if not issues:
            raise ValueError(
                "CausalDebtValidationError requires at least one issue"
            )
        self.issues = tuple(issues)
        details = "; ".join(
            f"{issue.code} at {issue.path}: {issue.message}"
            for issue in issues
        )
        super().__init__(
            f"Causal debt validation failed ({len(issues)} issue(s)): "
            f"{details}"
        )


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


def collect_story_causal_debt_validation_issues(
    *,
    beats: dict[str, Any],
    plot: dict[str, Any],
    causal_debts: dict[str, Any],
) -> tuple[CausalDebtValidationIssue, ...]:
    issues: list[CausalDebtValidationIssue] = []

    def add(
        code: str,
        path: str,
        message: str,
        entity_id: str | None = None,
    ) -> None:
        issues.append(
            CausalDebtValidationIssue(
                code=code,
                path=path,
                message=message,
                entity_id=entity_id,
            )
        )

    if causal_debts["plot_id"] != plot["plot_id"]:
        add(
            "plot_id_mismatch",
            "plot_id",
            "plot_id must match the reviewed story plot",
            causal_debts["plot_id"],
        )

    beat_by_id = {beat["beat_id"]: beat for beat in beats["beats"]}
    ordered_ids = plot["main_beat_ids"]
    order = {beat_id: index for index, beat_id in enumerate(ordered_ids)}
    debt_ids: set[str] = set()
    source_ids: set[str] = set()

    for debt_index, debt in enumerate(causal_debts["causal_debts"]):
        base = f"causal_debts[{debt_index}]"
        debt_id = debt["causal_debt_id"]
        if debt_id in debt_ids:
            add(
                "duplicate_causal_debt_id",
                f"{base}.causal_debt_id",
                f"duplicate causal_debt_id: {debt_id}",
                debt_id,
            )
        debt_ids.add(debt_id)
        source_id = debt["source_beat_id"]
        source_ids.add(source_id)
        source_is_known = source_id in beat_by_id and source_id in order
        if not source_is_known:
            add(
                "unknown_source_beat",
                f"{base}.source_beat_id",
                f"{debt_id} references an unknown source beat: {source_id}",
                debt_id,
            )
        else:
            source_beat = beat_by_id[source_id]
            if (
                source_beat.get("decision")
                and debt["source_decision"] != source_beat["decision"]
            ):
                add(
                    "source_decision_mismatch",
                    f"{base}.source_decision",
                    f"{debt_id} must preserve its source beat decision",
                    debt_id,
                )

        status = debt["planned_ending_status"]
        payoff_id = debt["planned_payoff_beat_id"]
        if status == "resolved" and payoff_id is None:
            add(
                "resolved_without_payoff",
                f"{base}.planned_payoff_beat_id",
                f"{debt_id} is resolved but has no planned payoff",
                debt_id,
            )
        if status == "intentionally_open" and payoff_id is not None:
            add(
                "open_with_payoff",
                f"{base}.planned_payoff_beat_id",
                f"{debt_id} is intentionally open but declares a payoff",
                debt_id,
            )

        schedule_fields = (
            "earliest_manifestation_beat_id",
            "deadline_beat_id",
            "planned_payoff_beat_id",
        )
        referenced_ids = {
            debt[field]
            for field in schedule_fields
            if debt[field] is not None
        }
        unknown = referenced_ids - set(order)
        if unknown:
            add(
                "unknown_schedule_beat",
                base,
                (
                    f"{debt_id} references unknown schedule beats: "
                    f"{sorted(unknown)}"
                ),
                debt_id,
            )
        if source_is_known:
            for field in schedule_fields:
                beat_id = debt[field]
                if (
                    beat_id in order
                    and order[beat_id] <= order[source_id]
                ):
                    add(
                        "consequence_not_after_source",
                        f"{base}.{field}",
                        (
                            f"{debt_id} schedules a consequence before its "
                            "source"
                        ),
                        debt_id,
                    )

        earliest_id = debt["earliest_manifestation_beat_id"]
        deadline_id = debt["deadline_beat_id"]
        if (
            earliest_id in order
            and deadline_id in order
            and order[deadline_id] < order[earliest_id]
        ):
            add(
                "deadline_before_manifestation",
                f"{base}.deadline_beat_id",
                f"{debt_id} deadline precedes earliest manifestation",
                debt_id,
            )
        if (
            payoff_id in order
            and earliest_id in order
            and order[payoff_id] < order[earliest_id]
        ):
            add(
                "payoff_before_manifestation",
                f"{base}.planned_payoff_beat_id",
                f"{debt_id} payoff precedes earliest manifestation",
                debt_id,
            )
        if (
            payoff_id in order
            and deadline_id in order
            and order[payoff_id] > order[deadline_id]
        ):
            add(
                "payoff_after_deadline",
                f"{base}.planned_payoff_beat_id",
                f"{debt_id} payoff occurs after its deadline",
                debt_id,
            )

        for condition_index, condition in enumerate(
            debt["manifestation_conditions"]
        ):
            if (
                condition["condition_type"] == "beat_completed"
                and condition["reference_id"] not in order
            ):
                add(
                    "unknown_condition_beat",
                    (
                        f"{base}.manifestation_conditions"
                        f"[{condition_index}].reference_id"
                    ),
                    (
                        f"{debt_id} condition references an unknown beat: "
                        f"{condition['reference_id']}"
                    ),
                    debt_id,
                )

    required_sources = {
        beat["beat_id"]
        for beat in beats["beats"]
        if beat.get("decision") or beat.get("irreversible_consequence")
    }
    missing_sources = required_sources - source_ids
    if missing_sources:
        add(
            "missing_causal_debt_source",
            "causal_debts",
            (
                "decisions or irreversible consequences lack causal debt "
                f"plans: {sorted(missing_sources)}"
            ),
        )
    return tuple(issues)


def validate_story_causal_debts(
    *,
    beats: dict[str, Any],
    plot: dict[str, Any],
    causal_debts: dict[str, Any],
) -> None:
    issues = collect_story_causal_debt_validation_issues(
        beats=beats,
        plot=plot,
        causal_debts=causal_debts,
    )
    if issues:
        raise CausalDebtValidationError(list(issues))
