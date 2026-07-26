from __future__ import annotations

from copy import deepcopy

import pytest

from pipeline.story_state_snapshot import (
    StoryStateSnapshotMismatch,
    build_story_state_snapshot,
    validate_story_state_unchanged,
)


def _plan() -> dict:
    return {
        "plot_id": "plot-test",
        "causal_debts": [
            {
                "causal_debt_id": "debt-test",
                "source_beat_id": "beat-test",
                "source_decision": "Open the door.",
            }
        ],
    }


def _queue() -> list[dict]:
    return [
        {
            "causal_debt_id": "debt-test",
            "runtime_status": "resolved",
        }
    ]


def _sections() -> list[dict]:
    return [
        {
            "chapter_no": 1,
            "section_no": 1,
            "section_title": "Door",
            "structure_metrics": {
                "scene_count": 1,
                "state_change_count": 1,
                "major_decision_count": 1,
            },
            "narrative_blocks": [
                {
                    "block_id": "n1",
                    "type": "narration",
                    "text": "The door opened.",
                    "speaker_id": None,
                },
                {
                    "block_id": "d1",
                    "type": "dialogue",
                    "text": "We can enter.",
                    "speaker_id": "c001",
                },
            ],
            "state_updates": {
                "known_information": ["The door is open."],
                "completed_event_ids": ["phase-1-beat-1"],
                "state_change_evidence": [
                    {
                        "state_change_id": "change-door",
                    }
                ],
            },
        }
    ]


def _snapshot() -> dict:
    return build_story_state_snapshot(
        causal_debt_plan=_plan(),
        scenario_sections=_sections(),
        causal_debt_queue=_queue(),
    )


def test_snapshot_allows_expression_only_text_edits() -> None:
    snapshot = _snapshot()
    sections = _sections()
    sections[0]["narrative_blocks"][0]["text"] = "With a sigh, the door opened."

    validate_story_state_unchanged(
        snapshot=snapshot,
        causal_debt_plan=_plan(),
        scenario_sections=sections,
        causal_debt_queue=_queue(),
    )


def test_snapshot_rejects_state_update_changes() -> None:
    snapshot = _snapshot()
    sections = _sections()
    sections[0]["state_updates"]["known_information"].append(
        "A guard is absent."
    )

    with pytest.raises(StoryStateSnapshotMismatch, match="information_reveals"):
        validate_story_state_unchanged(
            snapshot=snapshot,
            causal_debt_plan=_plan(),
            scenario_sections=sections,
            causal_debt_queue=_queue(),
        )


def test_snapshot_rejects_speaker_or_block_structure_changes() -> None:
    snapshot = _snapshot()
    sections = _sections()
    sections[0]["narrative_blocks"][1]["speaker_id"] = "c002"

    with pytest.raises(StoryStateSnapshotMismatch, match="section_contracts"):
        validate_story_state_unchanged(
            snapshot=snapshot,
            causal_debt_plan=_plan(),
            scenario_sections=sections,
            causal_debt_queue=_queue(),
        )


def test_snapshot_rejects_tampered_fingerprint() -> None:
    snapshot = deepcopy(_snapshot())
    snapshot["semantic_fingerprint"] = "0" * 64

    with pytest.raises(StoryStateSnapshotMismatch, match="fingerprint"):
        validate_story_state_unchanged(
            snapshot=snapshot,
            causal_debt_plan=_plan(),
            scenario_sections=_sections(),
            causal_debt_queue=_queue(),
        )
