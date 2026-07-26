from __future__ import annotations

from copy import deepcopy

import pytest

from pipeline.causal_debt_ending_review import (
    CausalDebtEndingReviewError,
    _assemble_review,
    _assessment_response_schema,
    _build_deterministic_review,
    validate_causal_debt_ending_review,
)


def _plan() -> dict:
    return {
        "plot_id": "plot-test",
        "causal_debts": [
            {
                "causal_debt_id": "debt-resolved",
                "planned_ending_status": "resolved",
                "ending_intent": "Collect the consequence.",
            },
            {
                "causal_debt_id": "debt-open",
                "planned_ending_status": "intentionally_open",
                "ending_intent": "Leave a continuing cost.",
            },
        ],
    }


def _runtime(
    debt_id: str,
    *,
    status: str,
    resolved_event_id: str | None = None,
) -> dict:
    return {
        "causal_debt_id": debt_id,
        "delayed_consequence": f"{debt_id} consequence",
        "planned_ending_status": (
            "resolved" if debt_id == "debt-resolved" else "intentionally_open"
        ),
        "runtime_status": status,
        "registered_event_id": "phase-1-beat-1",
        "manifested_event_id": "phase-2-beat-1",
        "resolved_event_id": resolved_event_id,
        "schedule_deviations": [],
    }


def _queue() -> list[dict]:
    return [
        _runtime(
            "debt-resolved",
            status="resolved",
            resolved_event_id="phase-3-beat-1",
        ),
        _runtime("debt-open", status="manifested"),
    ]


def _validate(review: dict) -> None:
    validate_causal_debt_ending_review(
        plan=_plan(),
        queue=_queue(),
        completed_event_ids={
            "phase-1-beat-1",
            "phase-2-beat-1",
            "phase-3-beat-1",
        },
        review=review,
    )


def test_ending_review_records_unpaid_debt_without_failure() -> None:
    review = _build_deterministic_review(plan=_plan(), queue=_queue())

    _validate(review)

    assert review["passed"] is True
    assert [
        item["ending_classification"] for item in review["debt_outcomes"]
    ] == ["resolved", "intentionally_open"]


def test_ending_review_requires_resolved_event_as_support() -> None:
    review = _build_deterministic_review(plan=_plan(), queue=_queue())
    review["debt_outcomes"][0]["supporting_event_ids"].remove(
        "phase-3-beat-1"
    )

    with pytest.raises(CausalDebtEndingReviewError, match="resolved event"):
        _validate(review)


def test_ending_review_rejects_unknown_supporting_event() -> None:
    review = _build_deterministic_review(plan=_plan(), queue=_queue())
    review["debt_outcomes"][1]["supporting_event_ids"].append(
        "phase-9-beat-9"
    )

    with pytest.raises(CausalDebtEndingReviewError, match="uncompleted"):
        _validate(review)


def test_ending_review_rejects_duplicate_or_missing_debt_outcome() -> None:
    review = deepcopy(
        _build_deterministic_review(plan=_plan(), queue=_queue())
    )
    review["debt_outcomes"][1] = deepcopy(review["debt_outcomes"][0])

    with pytest.raises(CausalDebtEndingReviewError, match="duplicate"):
        _validate(review)


def test_ending_review_schema_fixes_every_debt_as_a_required_key() -> None:
    schema = _assessment_response_schema(_plan())
    assessments = schema["properties"]["debt_assessments"]

    assert assessments["required"] == ["debt-resolved", "debt-open"]
    assert set(assessments["properties"]) == {
        "debt-resolved",
        "debt-open",
    }
    assert assessments["additionalProperties"] is False


def test_ending_review_assembly_owns_structural_fields() -> None:
    review = _assemble_review(
        plan=_plan(),
        queue=_queue(),
        assessments={
            "debt-resolved": {
                "summary": "The consequence was collected.",
                "narrative_effect": "The cost is now explicit.",
            },
            "debt-open": {
                "summary": "The consequence remains active.",
                "narrative_effect": "The ending retains an ongoing cost.",
            },
        },
    )

    _validate(review)
    assert review["debt_outcomes"][0]["runtime_status"] == "resolved"
    assert review["debt_outcomes"][0]["ending_classification"] == "resolved"
    assert review["debt_outcomes"][0]["supporting_event_ids"] == [
        "phase-1-beat-1",
        "phase-2-beat-1",
        "phase-3-beat-1",
    ]
