from __future__ import annotations

import json
from copy import deepcopy
from pathlib import Path

import pytest

from pipeline.causal_debt_validation import (
    CausalDebtValidationError,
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
