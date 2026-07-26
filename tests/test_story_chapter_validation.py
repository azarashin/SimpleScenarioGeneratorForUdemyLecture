from __future__ import annotations

import json
from pathlib import Path

import pytest

from pipeline.story_chapter_validation import (
    StoryChapterValidationError,
    collect_story_chapter_validation_issues,
    validate_story_chapters,
)


ROOT = Path(__file__).resolve().parent.parent / "examples" / "beat-first"


def _load(name: str):
    return json.loads((ROOT / name).read_text(encoding="utf-8"))


@pytest.fixture
def artifacts():
    return {
        "plot": _load("story-plot.reviewed.json"),
        "scenes": _load("story-scenes.reviewed.json"),
        "chapters": _load("story-chapters.reviewed.json"),
    }


def test_golden_chapters_are_valid(artifacts) -> None:
    validate_story_chapters(**artifacts)


def test_unassigned_scene_is_rejected(artifacts) -> None:
    artifacts["chapters"]["chapters"][-1]["included_scene_ids"].pop()
    codes = {
        issue.code for issue in collect_story_chapter_validation_issues(**artifacts)
    }
    assert "unassigned_scene" in codes


def test_duplicate_scene_assignment_is_rejected(artifacts) -> None:
    artifacts["chapters"]["chapters"][1]["included_scene_ids"].append(
        "scene-cash-deadline"
    )
    with pytest.raises(StoryChapterValidationError):
        validate_story_chapters(**artifacts)


def test_final_chapter_cannot_open_another_chapter(artifacts) -> None:
    artifacts["chapters"]["chapters"][-1]["next_chapter_cause"] = "continue"
    codes = {
        issue.code for issue in collect_story_chapter_validation_issues(**artifacts)
    }
    assert "final_chapter_has_next_cause" in codes
