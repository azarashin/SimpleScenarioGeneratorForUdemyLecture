from __future__ import annotations

import json
from copy import deepcopy
from pathlib import Path

import pytest
from jsonschema import Draft202012Validator
from referencing import Registry, Resource

from pipeline.engine import StepExecutionEngine
from pipeline.input_normalization import validate_structure_settings
from pipeline.steps import build_minimal_steps
from pipeline.story_chapter_validation import (
    collect_story_chapter_validation_issues,
)


ROOT = Path(__file__).resolve().parent.parent
SCHEMAS = ROOT / "schemas"
EXAMPLES = ROOT / "examples" / "beat-first"


def _input_validator() -> Draft202012Validator:
    registry = Registry()
    for path in SCHEMAS.glob("*.schema.json"):
        contents = json.loads(path.read_text(encoding="utf-8"))
        resource = Resource.from_contents(contents)
        registry = registry.with_resource(path.as_uri(), resource)
        if schema_id := contents.get("$id"):
            registry = registry.with_resource(schema_id, resource)
    schema = json.loads(
        (SCHEMAS / "input.schema.json").read_text(encoding="utf-8")
    )
    return Draft202012Validator(schema, registry=registry)


def _minimal_input() -> dict:
    return {
        "scenario_idea": {
            "title": "可変構造",
            "genre": "ドラマ",
            "theme": "選択",
            "premise": "主人公が代償を伴う選択をする。",
        },
        "character_overviews": [
            {
                "character_id": "c001",
                "name": "主人公",
                "role": "主人公",
                "summary": "選択を迫られる人物。",
            }
        ],
    }


def _load(name: str):
    return json.loads((EXAMPLES / name).read_text(encoding="utf-8"))


def test_input_schema_accepts_beat_first_without_fixed_counts() -> None:
    without_target = _minimal_input()
    preferences = deepcopy(without_target)
    preferences["scenario_idea"]["target_length"] = {
        "preferred_chapter_count": 4,
        "max_chapter_count": 6,
        "max_scenes_per_chapter": 4,
        "target_total_length": 30000,
    }

    _input_validator().validate(without_target)
    _input_validator().validate(preferences)


def test_input_schema_rejects_partial_legacy_fixed_counts() -> None:
    invalid = _minimal_input()
    invalid["scenario_idea"]["target_length"] = {"chapter_count": 3}

    assert list(_input_validator().iter_errors(invalid))


def test_fixed_structure_still_requires_legacy_counts() -> None:
    with pytest.raises(ValueError, match="fixed_structure requires"):
        validate_structure_settings(
            _minimal_input()["scenario_idea"],
            beat_first_enabled=False,
        )


def test_beat_first_rejects_preference_above_maximum() -> None:
    idea = _minimal_input()["scenario_idea"]
    idea["target_length"] = {
        "preferred_chapter_count": 6,
        "max_chapter_count": 5,
    }

    with pytest.raises(ValueError, match="cannot exceed"):
        validate_structure_settings(idea, beat_first_enabled=True)


def test_chapter_upper_bounds_are_enforced() -> None:
    issues = collect_story_chapter_validation_issues(
        plot=_load("story-plot.reviewed.json"),
        scenes=_load("story-scenes.reviewed.json"),
        chapters=_load("story-chapters.reviewed.json"),
        structure_settings={
            "max_chapter_count": 3,
            "max_scenes_per_chapter": 2,
        },
    )

    assert "max_chapter_count_exceeded" in {item.code for item in issues}
    assert "max_scenes_per_chapter_exceeded" in {
        item.code for item in issues
    }


def test_beat_first_pipeline_runs_without_target_length(
    make_context,
    base_config,
) -> None:
    base_config.beat_first_outline.enabled = True
    context, _trace = make_context("beat-first-no-fixed-counts")
    context.shared_data["input"]["scenario_idea"].pop("target_length")

    output = StepExecutionEngine(
        build_minimal_steps(include_beat_first_outline=True)
    ).run(context)

    assert len(output["scenario_outline"]["chapters"]) == 4
    assert len(output["scenario_sections"]) == 9
