from __future__ import annotations

import copy
import json
from pathlib import Path

import pytest

from pipeline.story_scene_validation import (
    StorySceneValidationError,
    collect_story_scene_validation_issues,
    validate_story_scenes,
)


ROOT = Path(__file__).resolve().parent.parent / "examples" / "beat-first"


def _load(name: str):
    return json.loads((ROOT / name).read_text(encoding="utf-8"))


@pytest.fixture
def artifacts():
    return {
        "beats": _load("story-beats.reviewed.json"),
        "plot": _load("story-plot.reviewed.json"),
        "design": _load("story-design.json"),
        "scenes": _load("story-scenes.reviewed.json"),
    }


def test_golden_scenes_are_valid(artifacts) -> None:
    assert validate_story_scenes(**artifacts) == ()


def test_duplicate_scene_function_realization_is_rejected(artifacts) -> None:
    second_scene = artifacts["scenes"]["scenes"][1]
    second_scene["included_beat_ids"].insert(0, "beat-cash-deadline")
    second_scene["beat_realizations"].insert(
        0,
        {
            "beat_id": "beat-cash-deadline",
            "scene_functions": ["execution"],
        },
    )

    codes = {
        issue.code for issue in collect_story_scene_validation_issues(**artifacts)
    }

    assert "duplicate_scene_function_realization" in codes


def test_one_beat_can_be_realized_across_multiple_scenes(artifacts) -> None:
    beat = artifacts["beats"]["beats"][0]
    beat["scene_functions"] = ["signal", "execution"]
    first_scene = artifacts["scenes"]["scenes"][0]
    first_scene["beat_realizations"][0]["scene_functions"] = ["signal"]
    second_scene = artifacts["scenes"]["scenes"][1]
    second_scene["included_beat_ids"].insert(0, beat["beat_id"])
    second_scene["beat_realizations"].insert(
        0,
        {
            "beat_id": beat["beat_id"],
            "scene_functions": ["execution"],
        },
    )

    assert validate_story_scenes(**artifacts) == ()


def test_included_beats_must_match_realizations(artifacts) -> None:
    artifacts["scenes"]["scenes"][0]["beat_realizations"][0]["beat_id"] = (
        "beat-unsecured-loan-refused"
    )

    codes = {
        issue.code for issue in collect_story_scene_validation_issues(**artifacts)
    }

    assert "beat_realization_mismatch" in codes


def test_missing_assignment_is_rejected(artifacts) -> None:
    artifacts["scenes"]["scenes"].pop()
    codes = {
        issue.code for issue in collect_story_scene_validation_issues(**artifacts)
    }
    assert "unassigned_beat" in codes


def test_repeated_type_is_warning(artifacts) -> None:
    changed = copy.deepcopy(artifacts)
    for scene in changed["scenes"]["scenes"][:3]:
        scene["scene_type"] = "decision"
    warnings = validate_story_scenes(**changed)
    assert "repeated_scene_type" in {warning.code for warning in warnings}
