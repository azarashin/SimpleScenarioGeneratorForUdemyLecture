from __future__ import annotations

import json
from pathlib import Path

import pytest

from pipeline.beat_first_outline_conversion import convert_beat_first_outline
from pipeline.outline_interaction_validation import (
    OutlineInteractionValidationError,
    collect_outline_interaction_validation_issues,
    validate_outline_psychological_focus,
)


EXAMPLES = Path(__file__).resolve().parent.parent / "examples" / "beat-first"


def _load(name: str) -> dict:
    return json.loads((EXAMPLES / name).read_text(encoding="utf-8"))


def _artifacts() -> dict:
    dynamics = _load("character-interaction-dynamics.json")
    scenes = _load("story-scenes.reviewed.json")
    outline, traceability = convert_beat_first_outline(
        requirements=_load("story-requirements.json"),
        beats=_load("story-beats.reviewed.json"),
        plot=_load("story-plot.reviewed.json"),
        design=_load("story-design.json"),
        dynamics=dynamics,
        scenes=scenes,
        chapters=_load("story-chapters.reviewed.json"),
    )
    return {
        "dynamics": dynamics,
        "scenes": scenes,
        "outline": outline,
        "traceability": traceability,
    }


def _active_focus(artifacts: dict) -> dict:
    return next(
        subsection["psychological_focus"]
        for chapter in artifacts["outline"]["chapters"]
        for section in chapter["sections"]
        for subsection in section["subsections"]
        if subsection["psychological_focus"]["source_dynamic_ids"]
    )


def _change_focus(artifacts: dict) -> dict:
    return next(
        subsection["psychological_focus"]
        for chapter in artifacts["outline"]["chapters"]
        for section in chapter["sections"]
        for subsection in section["subsections"]
        if subsection["psychological_focus"]["intended_change"] is not None
    )


def _codes(artifacts: dict) -> set[str]:
    return {
        issue.code
        for issue in collect_outline_interaction_validation_issues(
            **artifacts
        )
    }


def test_valid_converted_focus_passes() -> None:
    assert validate_outline_psychological_focus(**_artifacts()) is None


def test_focus_cannot_reference_a_dynamic_in_the_wrong_beat() -> None:
    artifacts = _artifacts()
    first = artifacts["outline"]["chapters"][0]["sections"][0][
        "subsections"
    ][0]["psychological_focus"]
    first["source_dynamic_ids"] = [
        "interaction-dynamic-founders-collateral"
    ]

    assert "psychological_focus_dynamic_mismatch" in _codes(artifacts)


def test_active_characters_must_match_dynamic_participants() -> None:
    artifacts = _artifacts()
    _active_focus(artifacts)["active_character_ids"] = ["c-takase"]

    assert "psychological_focus_character_mismatch" in _codes(artifacts)


def test_unspoken_material_must_come_from_scene_boundary() -> None:
    artifacts = _artifacts()
    _active_focus(artifacts)["unspoken_material"].append(
        {
            "character_id": "c-takase",
            "statement": "An invented secret.",
        }
    )

    assert "psychological_focus_invents_unspoken_material" in _codes(
        artifacts
    )


def test_nonverbal_scene_cannot_be_converted_to_dialogue() -> None:
    artifacts = _artifacts()
    active = _active_focus(artifacts)
    target_scene = next(
        scene
        for scene in artifacts["scenes"]["scenes"]
        if scene["interaction_guidance"]["source_dynamic_ids"]
    )
    target_scene["interaction_guidance"]["interaction_mode"] = "nonverbal"
    active["expression_channel"] = "dialogue"

    assert "nonverbal_focus_channel_mismatch" in _codes(artifacts)


def test_parent_change_must_be_realized_once_without_rewriting() -> None:
    artifacts = _artifacts()
    _change_focus(artifacts)["intended_change"] = None
    assert "psychological_change_realization_count" in _codes(artifacts)

    artifacts = _artifacts()
    _change_focus(artifacts)["intended_change"]["relationship_change"] = (
        "A different relationship change."
    )
    assert "psychological_focus_change_mismatch" in _codes(artifacts)


def test_active_source_dynamic_is_not_counted_as_completed() -> None:
    artifacts = _artifacts()
    scene = next(
        item
        for item in artifacts["scenes"]["scenes"]
        if item["interaction_guidance"]["source_dynamic_ids"]
    )
    dynamic_id = scene["interaction_guidance"]["source_dynamic_ids"][0]
    scene["interaction_guidance"]["completed_dynamic_ids"] = []

    issues = collect_outline_interaction_validation_issues(**artifacts)

    assert any(
        issue.code == "psychological_focus_change_wrong_subsection"
        for issue in issues
    )
    assert not any(
        issue.code == "psychological_change_realization_count"
        and issue.entity_id == dynamic_id
        for issue in issues
    )


def test_completed_dynamic_change_must_stay_on_its_final_source_beat() -> None:
    artifacts = _artifacts()
    bank_section = artifacts["outline"]["chapters"][0]["sections"][1]
    first_focus = bank_section["subsections"][0]["psychological_focus"]
    second_focus = bank_section["subsections"][1]["psychological_focus"]
    first_focus["intended_change"] = second_focus["intended_change"]
    second_focus["intended_change"] = None

    codes = _codes(artifacts)

    assert "psychological_focus_change_wrong_subsection" in codes
    assert "psychological_change_realization_count" in codes


def test_parent_conversation_onset_must_be_localized_once() -> None:
    artifacts = _artifacts()
    _active_focus(artifacts)["conversation_onset"] = None

    assert "conversation_onset_realization_count" in _codes(artifacts)


def test_validate_raises_all_structural_issues() -> None:
    artifacts = _artifacts()
    active = _active_focus(artifacts)
    active["active_character_ids"] = []
    active["expression_channel"] = "none"

    with pytest.raises(OutlineInteractionValidationError) as exc_info:
        validate_outline_psychological_focus(**artifacts)

    assert len(exc_info.value.issues) >= 2
