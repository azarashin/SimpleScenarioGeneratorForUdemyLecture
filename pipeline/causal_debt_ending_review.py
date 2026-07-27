from __future__ import annotations

import hashlib
import json
from typing import Any

from .text_generation import (
    ScenarioBodyMockTextGenerationProvider,
    generate_json_with_optional_timeout,
)
from .types import Step, StepContext, StepResult


class CausalDebtEndingReviewError(ValueError):
    pass


class ReviewCausalDebtEndingsStep(Step):
    name = "step-04b-review-causal-debt-endings"
    schema_name = "step-04b-review-causal-debt-endings.schema.json"
    input_keys = (
        "story_causal_debts",
        "scenario_sections",
        "causal_debt_queue",
    )

    def retry_phase_for_error(self, error: Exception) -> str | None:
        if isinstance(error, CausalDebtEndingReviewError):
            return "none"
        return None

    def artifact_filename(self) -> str:
        return "causal-debt-ending-review.json"

    def artifact_payload(self, output: dict[str, Any]) -> Any:
        return output["causal_debt_ending_review"]

    def restore_artifact(self, payload: Any) -> dict[str, Any]:
        if not isinstance(payload, dict):
            raise ValueError(
                "causal-debt-ending-review.json must contain an object"
            )
        return {"causal_debt_ending_review": payload}

    def run(self, context: StepContext) -> StepResult:
        plan = context.shared_data["story_causal_debts"]
        queue = context.shared_data["causal_debt_queue"]
        _validate_plan_queue_coverage(plan=plan, queue=queue)
        completed_event_ids = _completed_event_ids(
            context.shared_data["scenario_sections"]
        )
        prompt = _build_prompt(
            plan=plan,
            queue=queue,
            completed_event_ids=completed_event_ids,
        )
        if isinstance(
            context.text_generation_provider,
            ScenarioBodyMockTextGenerationProvider,
        ):
            assessments = _build_deterministic_assessments(
                plan=plan, queue=queue
            )
            model = "deterministic-causal-debt-ending-review"
            input_tokens = max(1, len(prompt) // 4)
            output_tokens = max(
                1, len(json.dumps(assessments, ensure_ascii=False)) // 4
            )
        else:
            response = generate_json_with_optional_timeout(
                context.text_generation_provider,
                prompt=prompt,
                model=context.config.text_generation.model,
                temperature=context.config.temperature_for(self.name),
                response_schema=_assessment_response_schema(plan),
                response_name="causal_debt_ending_assessments",
                timeout_seconds=(
                    context.config.text_generation.timeout_override_for(
                        self.name
                    )
                ),
            )
            assessments = response.data["debt_assessments"]
            model = response.model
            input_tokens = response.input_tokens
            output_tokens = response.output_tokens

        review = _assemble_review(
            plan=plan,
            queue=queue,
            assessments=assessments,
        )
        validate_causal_debt_ending_review(
            plan=plan,
            queue=queue,
            completed_event_ids=set(completed_event_ids),
            review=review,
        )
        return StepResult(
            output={"causal_debt_ending_review": review},
            prompt=prompt,
            prompt_version="v1",
            prompt_hash=hashlib.sha256(prompt.encode("utf-8")).hexdigest(),
            model=model,
            temperature=context.config.temperature_for(self.name),
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            metadata={
                "causal_debt_count": len(queue),
                "resolved_count": sum(
                    item["runtime_status"] == "resolved" for item in queue
                ),
                "open_count": sum(
                    item["runtime_status"] != "resolved" for item in queue
                ),
            },
        )


def validate_causal_debt_ending_review(
    *,
    plan: dict[str, Any],
    queue: list[dict[str, Any]],
    completed_event_ids: set[str],
    review: dict[str, Any],
) -> None:
    if review["plot_id"] != plan["plot_id"]:
        _fail("plot_id differs from the causal debt plan")
    if not review["passed"]:
        _fail("review must pass after every debt receives an ending disposition")

    plan_by_id = {
        item["causal_debt_id"]: item for item in plan["causal_debts"]
    }
    queue_by_id = {item["causal_debt_id"]: item for item in queue}
    outcomes = review["debt_outcomes"]
    outcome_ids = [item["causal_debt_id"] for item in outcomes]
    if len(outcome_ids) != len(set(outcome_ids)):
        _fail("debt_outcomes contains duplicate causal debt IDs")
    if set(outcome_ids) != set(plan_by_id) or set(queue_by_id) != set(plan_by_id):
        _fail("plan, runtime queue, and ending outcomes must cover identical debts")

    for outcome in outcomes:
        debt_id = outcome["causal_debt_id"]
        runtime = queue_by_id[debt_id]
        planned = plan_by_id[debt_id]
        if outcome["runtime_status"] != runtime["runtime_status"]:
            _fail(f"{debt_id} runtime status differs from the final queue")
        unknown_support = (
            set(outcome["supporting_event_ids"]) - completed_event_ids
        )
        if unknown_support:
            _fail(
                f"{debt_id} cites uncompleted supporting events: "
                f"{sorted(unknown_support)}"
            )
        if outcome["schedule_deviations"] != runtime["schedule_deviations"]:
            _fail(f"{debt_id} schedule deviations differ from the final queue")

        classification = outcome["ending_classification"]
        if runtime["runtime_status"] == "resolved":
            if classification != "resolved":
                _fail(f"{debt_id} is resolved but has a different classification")
            if runtime["resolved_event_id"] not in outcome["supporting_event_ids"]:
                _fail(f"{debt_id} omits its resolved event from supporting evidence")
        else:
            allowed = {planned["planned_ending_status"], "unplanned_open"}
            if classification not in allowed - {"resolved"}:
                _fail(
                    f"{debt_id} open runtime state has incompatible classification"
                )


def _validate_plan_queue_coverage(
    *,
    plan: dict[str, Any],
    queue: list[dict[str, Any]],
) -> None:
    plan_ids = [item["causal_debt_id"] for item in plan["causal_debts"]]
    queue_ids = [item["causal_debt_id"] for item in queue]
    if len(queue_ids) != len(set(queue_ids)):
        _fail("runtime queue contains duplicate causal debt IDs")
    if set(queue_ids) != set(plan_ids):
        _fail("plan and runtime queue must cover identical debts")


def _build_deterministic_review(
    *,
    plan: dict[str, Any],
    queue: list[dict[str, Any]],
) -> dict[str, Any]:
    return _assemble_review(
        plan=plan,
        queue=queue,
        assessments=_build_deterministic_assessments(
            plan=plan,
            queue=queue,
        ),
    )


def _build_deterministic_assessments(
    *,
    plan: dict[str, Any],
    queue: list[dict[str, Any]],
) -> dict[str, dict[str, str]]:
    plan_by_id = {
        item["causal_debt_id"]: item for item in plan["causal_debts"]
    }
    return {
        runtime["causal_debt_id"]: {
            "summary": (
                f"{runtime['delayed_consequence']} ended with runtime status "
                f"{runtime['runtime_status']}."
            ),
            "narrative_effect": plan_by_id[
                runtime["causal_debt_id"]
            ]["ending_intent"],
        }
        for runtime in queue
    }


def _assemble_review(
    *,
    plan: dict[str, Any],
    queue: list[dict[str, Any]],
    assessments: dict[str, dict[str, str]],
) -> dict[str, Any]:
    plan_by_id = {
        item["causal_debt_id"]: item for item in plan["causal_debts"]
    }
    expected_ids = set(plan_by_id)
    if set(assessments) != expected_ids:
        _fail("semantic assessments must cover exactly the planned debt IDs")
    outcomes = []
    for runtime in queue:
        planned = plan_by_id[runtime["causal_debt_id"]]
        if runtime["runtime_status"] == "resolved":
            classification = "resolved"
        elif planned["planned_ending_status"] != "resolved":
            classification = planned["planned_ending_status"]
        else:
            classification = "unplanned_open"
        support = [
            event_id
            for event_id in (
                runtime["registered_event_id"],
                runtime["manifested_event_id"],
                runtime["resolved_event_id"],
            )
            if event_id is not None
        ]
        outcomes.append(
            {
                "causal_debt_id": runtime["causal_debt_id"],
                "runtime_status": runtime["runtime_status"],
                "ending_classification": classification,
                "summary": assessments[runtime["causal_debt_id"]]["summary"],
                "narrative_effect": assessments[
                    runtime["causal_debt_id"]
                ]["narrative_effect"],
                "supporting_event_ids": list(dict.fromkeys(support)),
                "schedule_deviations": list(runtime["schedule_deviations"]),
            }
        )
    return {
        "plot_id": plan["plot_id"],
        "passed": True,
        "summary": (
            "Every causal debt received an ending disposition; unpaid debt was "
            "recorded without being treated as a pipeline failure."
        ),
        "debt_outcomes": outcomes,
    }


def _assessment_response_schema(plan: dict[str, Any]) -> dict[str, Any]:
    debt_ids = [
        item["causal_debt_id"] for item in plan["causal_debts"]
    ]
    assessment = {
        "type": "object",
        "required": ["summary", "narrative_effect"],
        "additionalProperties": False,
        "properties": {
            "summary": {"type": "string", "minLength": 1},
            "narrative_effect": {"type": "string", "minLength": 1},
        },
    }
    return {
        "type": "object",
        "required": ["debt_assessments"],
        "additionalProperties": False,
        "properties": {
            "debt_assessments": {
                "type": "object",
                "required": debt_ids,
                "additionalProperties": False,
                "properties": {
                    debt_id: assessment for debt_id in debt_ids
                },
            }
        },
    }


def _completed_event_ids(sections: list[dict[str, Any]]) -> list[str]:
    return list(
        dict.fromkeys(
            event_id
            for section in sections
            for event_id in section["state_updates"]["completed_event_ids"]
        )
    )


def _build_prompt(
    *,
    plan: dict[str, Any],
    queue: list[dict[str, Any]],
    completed_event_ids: list[str],
) -> str:
    return (
        "Review the final disposition of every planned causal debt. This step is "
        "diagnostic and must not rewrite scenario prose, events, or state.\n\n"
        f"CAUSAL DEBT PLAN\n{json.dumps(plan, ensure_ascii=False, indent=2)}\n\n"
        f"FINAL RUNTIME QUEUE\n{json.dumps(queue, ensure_ascii=False, indent=2)}\n\n"
        "COMPLETED EVENT IDS\n"
        f"{json.dumps(completed_event_ids, ensure_ascii=False, indent=2)}\n\n"
        "Rules:\n"
        "- Return only summary and narrative_effect under each required debt ID key.\n"
        "- The application owns debt coverage, runtime status, ending "
        "classification, evidence IDs, and schedule deviations.\n"
        "- Assess whether the consequence is clear in the completed story and "
        "describe what narrative effect remains at the ending.\n"
        "- Unpaid debt is not a failure; describe its remaining effect without "
        "inventing a resolution."
    )


def _fail(message: str) -> None:
    raise CausalDebtEndingReviewError(
        f"Causal debt ending review failed: {message}"
    )
