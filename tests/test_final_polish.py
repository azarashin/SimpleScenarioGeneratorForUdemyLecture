from __future__ import annotations

from copy import deepcopy

import pytest

from pipeline.final_polish import (
    FinalPolishStep,
    FinalPolishResponseError,
    _apply_polished_texts,
    _build_polish_prompt,
    _polish_response_schema,
)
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
                "source_decision": "扉を開ける",
            }
        ],
    }


def _queue() -> list[dict]:
    return [
        {
            "causal_debt_id": "debt-test",
            "runtime_status": "pending",
        }
    ]


def _section() -> dict:
    return {
        "chapter_no": 1,
        "section_no": 1,
        "section_title": "扉",
        "structure_metrics": {
            "scene_count": 1,
            "state_change_count": 1,
            "major_decision_count": 1,
        },
        "narrative_blocks": [
            {
                "block_id": "n1",
                "type": "narration",
                "text": "扉が開いた。",
                "speaker_id": None,
            },
            {
                "block_id": "d1",
                "type": "dialogue",
                "text": "中へ入ろう。",
                "speaker_id": "c001",
            },
        ],
        "state_updates": {
            "known_information": ["扉が開いている"],
            "completed_event_ids": ["phase-1-beat-1"],
            "state_change_evidence": [
                {"state_change_id": "change-door"}
            ],
        },
    }


def test_final_polish_changes_only_block_text() -> None:
    original = _section()
    polished = _apply_polished_texts(
        section=original,
        polished_texts={
            "n1": "軋みながら、扉が開いた。",
            "d1": "……中へ入ろう。",
        },
    )

    expected = deepcopy(original)
    expected["narrative_blocks"][0]["text"] = "軋みながら、扉が開いた。"
    expected["narrative_blocks"][1]["text"] = "……中へ入ろう。"
    assert polished == expected
    assert original["narrative_blocks"][0]["text"] == "扉が開いた。"


def test_final_polish_rejects_missing_or_reordered_blocks() -> None:
    with pytest.raises(FinalPolishResponseError, match="required block_id"):
        _apply_polished_texts(
            section=_section(),
            polished_texts={"d1": "中へ入ろう。"},
        )


def test_final_polish_schema_uses_fixed_block_id_keys() -> None:
    schema = _polish_response_schema(_section())
    polished_texts = schema["properties"]["polished_texts"]

    assert polished_texts["required"] == ["n1", "d1"]
    assert set(polished_texts["properties"]) == {"n1", "d1"}
    assert polished_texts["additionalProperties"] is False


def test_final_polish_prompt_revision_includes_exact_failure_reason() -> None:
    prompt = _build_polish_prompt(
        section=_section(),
        character_profiles=[
            {
                "character_id": "c001",
                "name": "葵",
                "speech": {
                    "style": "簡潔",
                    "first_person": "私",
                    "verbal_tics": [],
                },
            }
        ],
        retry_feedback=(
            "Final polish must return exactly the required block_id keys"
        ),
    )

    assert "PREVIOUS ATTEMPT FAILURE" in prompt
    assert (
        "Final polish must return exactly the required block_id keys"
        in prompt
    )
    assert "return every response-schema block_id key exactly once" in prompt


def test_final_polish_routes_format_failure_to_prompt_revision() -> None:
    assert (
        FinalPolishStep().retry_phase_for_error(
            FinalPolishResponseError("block order mismatch")
        )
        == "prompt_revision"
    )


def test_post_polish_validator_accepts_text_only_changes() -> None:
    sections = [_section()]
    snapshot = build_story_state_snapshot(
        causal_debt_plan=_plan(),
        scenario_sections=sections,
        causal_debt_queue=_queue(),
    )
    polished = deepcopy(sections)
    polished[0]["narrative_blocks"][0]["text"] = "静かに扉が開いた。"

    validate_story_state_unchanged(
        snapshot=snapshot,
        causal_debt_plan=_plan(),
        scenario_sections=polished,
        causal_debt_queue=_queue(),
    )


def test_post_polish_validator_rejects_state_changes() -> None:
    sections = [_section()]
    snapshot = build_story_state_snapshot(
        causal_debt_plan=_plan(),
        scenario_sections=sections,
        causal_debt_queue=_queue(),
    )
    polished = deepcopy(sections)
    polished[0]["state_updates"]["known_information"].append("中は無人だ")

    with pytest.raises(StoryStateSnapshotMismatch, match="information_reveals"):
        validate_story_state_unchanged(
            snapshot=snapshot,
            causal_debt_plan=_plan(),
            scenario_sections=polished,
            causal_debt_queue=_queue(),
        )
