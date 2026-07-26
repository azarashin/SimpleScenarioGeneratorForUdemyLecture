from __future__ import annotations

import hashlib
import json
from copy import deepcopy
from typing import Any

from .types import Step, StepContext, StepResult


class StoryStateSnapshotMismatch(ValueError):
    pass


class SnapshotStoryStateStep(Step):
    name = "step-04a-snapshot-story-state"
    schema_name = "step-04a-snapshot-story-state.schema.json"
    input_keys = (
        "story_causal_debts",
        "scenario_sections",
        "causal_debt_queue",
    )

    def artifact_filename(self) -> str:
        return "story-state-snapshot.json"

    def artifact_payload(self, output: dict[str, Any]) -> Any:
        return output["story_state_snapshot"]

    def restore_artifact(self, payload: Any) -> dict[str, Any]:
        if not isinstance(payload, dict):
            raise ValueError("story-state-snapshot.json must contain an object")
        return {"story_state_snapshot": payload}

    def run(self, context: StepContext) -> StepResult:
        snapshot = build_story_state_snapshot(
            causal_debt_plan=context.shared_data["story_causal_debts"],
            scenario_sections=context.shared_data["scenario_sections"],
            causal_debt_queue=context.shared_data["causal_debt_queue"],
        )
        return StepResult(
            output={"story_state_snapshot": snapshot},
            model="deterministic-story-state-snapshot",
            temperature=context.config.temperature_for(self.name),
            metadata={
                "section_count": len(snapshot["section_contracts"]),
                "event_count": len(snapshot["completed_event_ids"]),
                "state_change_count": len(snapshot["state_change_ids"]),
                "causal_debt_count": len(snapshot["causal_debt_queue"]),
            },
        )


def build_story_state_snapshot(
    *,
    causal_debt_plan: dict[str, Any],
    scenario_sections: list[dict[str, Any]],
    causal_debt_queue: list[dict[str, Any]],
) -> dict[str, Any]:
    contracts = [
        {
            "chapter_no": section["chapter_no"],
            "section_no": section["section_no"],
            "section_title": section["section_title"],
            "structure_metrics": deepcopy(section.get("structure_metrics")),
            "state_updates": deepcopy(section["state_updates"]),
            "block_contracts": [
                {
                    "block_id": block["block_id"],
                    "type": block["type"],
                    "speaker_id": block["speaker_id"],
                }
                for block in section["narrative_blocks"]
            ],
        }
        for section in scenario_sections
    ]
    payload = {
        "snapshot_version": 1,
        "plot_id": causal_debt_plan["plot_id"],
        "completed_event_ids": _unique(
            event_id
            for contract in contracts
            for event_id in contract["state_updates"]["completed_event_ids"]
        ),
        "state_change_ids": _unique(
            item["state_change_id"]
            for contract in contracts
            for item in contract["state_updates"]["state_change_evidence"]
        ),
        "information_reveals": _unique(
            item
            for contract in contracts
            for item in contract["state_updates"]["known_information"]
        ),
        "planned_decisions": [
            {
                "causal_debt_id": debt["causal_debt_id"],
                "source_beat_id": debt["source_beat_id"],
                "decision": debt["source_decision"],
            }
            for debt in causal_debt_plan["causal_debts"]
            if debt["source_decision"] is not None
        ],
        "causal_debt_queue": deepcopy(causal_debt_queue),
        "section_contracts": contracts,
    }
    return {
        **payload,
        "semantic_fingerprint": _fingerprint(payload),
    }


def validate_story_state_unchanged(
    *,
    snapshot: dict[str, Any],
    causal_debt_plan: dict[str, Any],
    scenario_sections: list[dict[str, Any]],
    causal_debt_queue: list[dict[str, Any]],
) -> None:
    actual = build_story_state_snapshot(
        causal_debt_plan=causal_debt_plan,
        scenario_sections=scenario_sections,
        causal_debt_queue=causal_debt_queue,
    )
    if snapshot["semantic_fingerprint"] != _fingerprint(
        {key: value for key, value in snapshot.items() if key != "semantic_fingerprint"}
    ):
        raise StoryStateSnapshotMismatch(
            "Stored story state snapshot fingerprint is invalid"
        )
    if actual != snapshot:
        for field in (
            "completed_event_ids",
            "state_change_ids",
            "information_reveals",
            "planned_decisions",
            "causal_debt_queue",
            "section_contracts",
        ):
            if actual[field] != snapshot[field]:
                raise StoryStateSnapshotMismatch(
                    f"Story state changed after content review: {field}"
                )
        raise StoryStateSnapshotMismatch(
            "Story state changed after content review"
        )


def _fingerprint(value: dict[str, Any]) -> str:
    canonical = json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _unique(items: Any) -> list[Any]:
    return list(dict.fromkeys(items))
