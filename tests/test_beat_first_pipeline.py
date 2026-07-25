from __future__ import annotations

import json
from pathlib import Path

import pytest

from pipeline.beat_first_steps import (
    ReviewStoryBeatsStep,
    _load_dereferenced_schema,
    _strict_api_schema,
    _strip_optional_nulls,
    build_beat_first_steps,
)
from pipeline.engine import ExecutionOptions, StepExecutionEngine
from pipeline.steps import build_minimal_steps
from pipeline.text_generation import MockTextGenerationProvider


EXAMPLES_DIR = Path(__file__).resolve().parent.parent / "examples" / "beat-first"


def _load_example(name: str) -> dict[str, object]:
    return json.loads((EXAMPLES_DIR / name).read_text(encoding="utf-8"))


def test_beat_first_pipeline_saves_canonical_artifacts(
    make_context,
    base_config,
) -> None:
    base_config.beat_first_outline.enabled = True
    context, _trace = make_context("beat-first-save")
    engine = StepExecutionEngine(
        build_minimal_steps(include_beat_first_outline=True)
    )

    output = engine.run(context)

    artifacts_dir = Path(context.artifacts_dir)
    expected_files = {
        "story-requirements.json": "story_requirements",
        "story-beats.draft.json": "story_beats_draft",
        "story-beats.reviewed.json": "story_beats",
        "story-plot.draft.json": "story_plot_draft",
        "story-plot.reviewed.json": "story_plot",
        "story-design.json": "story_design",
        "story-scenes.draft.json": "story_scenes_draft",
        "story-scenes.reviewed.json": "story_scenes",
        "story-chapters.draft.json": "story_chapters_draft",
        "story-chapters.reviewed.json": "story_chapters",
        "scenario-outline.json": "scenario_outline",
    }
    for filename, output_key in expected_files.items():
        path = artifacts_dir / filename
        assert path.is_file()
        assert json.loads(path.read_text(encoding="utf-8")) == output[output_key]
    assert (artifacts_dir / "story-beat-review.json").is_file()
    assert (artifacts_dir / "story-plot-review.json").is_file()
    assert (artifacts_dir / "story-scene-review.json").is_file()
    assert (artifacts_dir / "story-chapter-review.json").is_file()
    assert (artifacts_dir / "scenario-outline-traceability.json").is_file()
    assert not (artifacts_dir / "step-02-generate-outline.json").exists()


def test_beat_first_pipeline_can_resume_from_plot_step(
    make_context,
    base_config,
) -> None:
    base_config.beat_first_outline.enabled = True
    first_context, _trace = make_context("beat-first-resume")
    steps = build_minimal_steps(include_beat_first_outline=True)
    StepExecutionEngine(steps).run(first_context)

    resumed_context, resumed_trace = make_context("beat-first-resume")
    output = StepExecutionEngine(steps).run(
        resumed_context,
        ExecutionOptions(from_step="step-02d-build-story-plot"),
    )

    assert output["story_design"]["plot_id"] == "plot-collateral-main"
    preloaded = {
        event["step"]
        for event in resumed_trace.events
        if event["event"] == "step_preloaded"
    }
    assert {
        "step-01-generate-character-profiles",
        "step-02a-organize-story-requirements",
        "step-02b-generate-story-beats",
        "step-02c-review-story-beats",
    } <= preloaded


def test_beat_first_steps_use_text_provider_for_non_scenario_mock(
    make_context,
) -> None:
    context, _trace = make_context("beat-first-provider")
    profile_step = build_minimal_steps()[0]
    profile_result = profile_step.run(context)
    context.shared_data.update(profile_result.output)
    provider = MockTextGenerationProvider(
        [
            _load_example("story-requirements.json"),
            _load_example("story-beats.reviewed.json"),
            {
                "story_beat_review": {
                    "passed": True,
                    "summary": "reviewed",
                    "findings": [],
                },
                "story_beats": _load_example("story-beats.reviewed.json"),
            },
            _load_example("story-plot.reviewed.json"),
            {
                "story_plot_review": {
                    "passed": True,
                    "summary": "reviewed",
                    "findings": [],
                },
                "story_plot": _load_example("story-plot.reviewed.json"),
            },
            _load_example("story-design.json"),
            _load_example("story-scenes.reviewed.json"),
            {
                "story_scene_review": {
                    "passed": True,
                    "summary": "reviewed",
                    "findings": [],
                    "warnings": [],
                },
                "story_scenes": _load_example("story-scenes.reviewed.json"),
            },
            _load_example("story-chapters.reviewed.json"),
            {
                "story_chapter_review": {
                    "passed": True,
                    "summary": "reviewed",
                    "findings": [],
                },
                "story_chapters": _load_example("story-chapters.reviewed.json"),
            },
        ]
    )
    context.text_generation_provider = provider

    output = StepExecutionEngine(build_beat_first_steps()).run(context)

    assert len(provider.requests) == 10
    assert output["story_design"]["plot_id"] == "plot-collateral-main"


def test_beat_first_api_schema_is_self_contained_and_strict() -> None:
    artifact_schema = _load_dereferenced_schema("story-requirements.schema.json")
    api_schema = _strict_api_schema(artifact_schema)

    assert "$ref" not in json.dumps(api_schema)
    assert set(api_schema["required"]) == set(api_schema["properties"])
    assert "tone" in api_schema["required"]
    assert {"type": "null"} in api_schema["properties"]["tone"]["anyOf"]


def test_nullable_api_fields_are_removed_from_artifact() -> None:
    schema = _load_dereferenced_schema("story-requirements.schema.json")
    payload = _load_example("story-requirements.json")
    payload["tone"] = None
    payload["audience"] = None

    normalized = _strip_optional_nulls(payload, schema)

    assert "tone" not in normalized
    assert "audience" not in normalized


def test_beat_review_rejects_unresolved_findings(make_context) -> None:
    context, _trace = make_context("beat-review-failed")
    profile_result = build_minimal_steps()[0].run(context)
    context.shared_data.update(profile_result.output)
    context.shared_data["story_requirements"] = _load_example(
        "story-requirements.json"
    )
    context.shared_data["story_beats_draft"] = _load_example(
        "story-beats.reviewed.json"
    )
    context.text_generation_provider = MockTextGenerationProvider(
        [
            {
                "story_beat_review": {
                    "passed": False,
                    "summary": "unresolved",
                    "findings": [],
                },
                "story_beats": _load_example("story-beats.reviewed.json"),
            }
        ]
    )

    with pytest.raises(ValueError, match="unresolved semantic findings"):
        ReviewStoryBeatsStep().run(context)
