from __future__ import annotations

import json
from copy import deepcopy
from pathlib import Path

import pytest

from pipeline.causal_debt_validation import (
    CausalDebtValidationError,
    normalize_terminal_causal_debts,
    restore_causal_debt_source_decisions,
    validate_story_causal_debts,
)


EXAMPLES = Path(__file__).resolve().parent.parent / "examples" / "beat-first"


def _load(name: str) -> dict:
    return json.loads((EXAMPLES / name).read_text(encoding="utf-8"))


def _validate(causal_debts: dict) -> None:
    validate_story_causal_debts(
        beats=_load("story-beats.reviewed.json"),
        plot=_load("story-plot.reviewed.json"),
        causal_debts=causal_debts,
    )


def test_causal_debt_plan_accepts_resolved_and_intentionally_open_debts() -> None:
    causal_debts = _load("story-causal-debts.json")

    _validate(causal_debts)

    statuses = {
        debt["planned_ending_status"]
        for debt in causal_debts["causal_debts"]
    }
    assert statuses == {"resolved", "intentionally_open"}


def test_causal_debt_plan_requires_every_decision_or_irreversible_source() -> None:
    causal_debts = _load("story-causal-debts.json")
    causal_debts["causal_debts"] = [
        debt
        for debt in causal_debts["causal_debts"]
        if debt["source_beat_id"] != "beat-collateral-signed"
    ]

    with pytest.raises(CausalDebtValidationError, match="lack causal debt plans"):
        _validate(causal_debts)


def test_causal_debt_plan_rejects_payoff_before_manifestation() -> None:
    causal_debts = deepcopy(_load("story-causal-debts.json"))
    debt = causal_debts["causal_debts"][2]
    debt["earliest_manifestation_beat_id"] = "beat-enforcement-notice"
    debt["planned_payoff_beat_id"] = "beat-event-fails"

    with pytest.raises(
        CausalDebtValidationError, match="payoff precedes earliest manifestation"
    ):
        _validate(causal_debts)


def test_intentionally_open_debt_must_not_declare_a_payoff() -> None:
    causal_debts = deepcopy(_load("story-causal-debts.json"))
    debt = causal_debts["causal_debts"][-1]
    debt["planned_payoff_beat_id"] = "beat-rights-transfer-agreed"

    with pytest.raises(
        CausalDebtValidationError, match="intentionally open but declares a payoff"
    ):
        _validate(causal_debts)


def test_terminal_debt_is_normalized_to_open_without_backward_schedule() -> None:
    plot = _load("story-plot.reviewed.json")
    causal_debts = deepcopy(_load("story-causal-debts.json"))
    debt = causal_debts["causal_debts"][-1]
    debt["earliest_manifestation_beat_id"] = plot["main_beat_ids"][0]
    debt["deadline_beat_id"] = plot["main_beat_ids"][1]
    debt["planned_payoff_beat_id"] = plot["main_beat_ids"][1]
    debt["planned_ending_status"] = "resolved"

    normalize_terminal_causal_debts(
        plot=plot,
        causal_debts=causal_debts,
    )

    assert debt["earliest_manifestation_beat_id"] is None
    assert debt["deadline_beat_id"] is None
    assert debt["planned_payoff_beat_id"] is None
    assert debt["planned_ending_status"] == "intentionally_open"
    _validate(causal_debts)


def test_nonterminal_backward_schedule_is_not_normalized() -> None:
    plot = _load("story-plot.reviewed.json")
    causal_debts = deepcopy(_load("story-causal-debts.json"))
    debt = causal_debts["causal_debts"][1]
    debt["earliest_manifestation_beat_id"] = plot["main_beat_ids"][0]

    normalize_terminal_causal_debts(
        plot=plot,
        causal_debts=causal_debts,
    )

    with pytest.raises(
        CausalDebtValidationError,
        match="schedules a consequence before its source",
    ):
        _validate(causal_debts)


def test_source_decision_is_restored_from_selected_source_beat() -> None:
    beats = _load("story-beats.reviewed.json")
    causal_debts = deepcopy(_load("story-causal-debts.json"))
    debt = causal_debts["causal_debts"][0]
    debt["source_decision"] = "A harmless model paraphrase."

    restore_causal_debt_source_decisions(
        beats=beats,
        causal_debts=causal_debts,
    )

    source = next(
        beat
        for beat in beats["beats"]
        if beat["beat_id"] == debt["source_beat_id"]
    )
    assert debt["source_decision"] == source.get("decision")
    _validate(causal_debts)


def test_unknown_source_beat_remains_an_id_error_after_restoration() -> None:
    beats = _load("story-beats.reviewed.json")
    causal_debts = deepcopy(_load("story-causal-debts.json"))
    debt = causal_debts["causal_debts"][0]
    debt["source_beat_id"] = "beat-unknown"

    restore_causal_debt_source_decisions(
        beats=beats,
        causal_debts=causal_debts,
    )

    with pytest.raises(CausalDebtValidationError, match="unknown source beat"):
        validate_story_causal_debts(
            beats=beats,
            plot=_load("story-plot.reviewed.json"),
            causal_debts=causal_debts,
        )


def test_causal_debt_validation_reports_all_independent_issues() -> None:
    causal_debts = deepcopy(_load("story-causal-debts.json"))
    first = causal_debts["causal_debts"][0]
    second = causal_debts["causal_debts"][1]
    first["planned_ending_status"] = "resolved"
    first["planned_payoff_beat_id"] = None
    second["earliest_manifestation_beat_id"] = "beat-unknown"

    with pytest.raises(CausalDebtValidationError) as caught:
        _validate(causal_debts)

    assert len(caught.value.issues) >= 2
    message = str(caught.value)
    assert "resolved but has no planned payoff" in message
    assert "references unknown schedule beats" in message
