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


def test_duplicate_assignment_is_rejected(artifacts) -> None:
    artifacts["scenes"]["scenes"][1]["included_beat_ids"].append(
        "beat-cash-deadline"
    )
    with pytest.raises(StorySceneValidationError):
        validate_story_scenes(**artifacts)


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
