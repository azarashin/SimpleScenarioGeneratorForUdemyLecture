from __future__ import annotations

import json
from pathlib import Path

import pytest

from pipeline.beat_first_steps import (
    DetectCausalGapsStep,
    InterpolateStoryBeatsStep,
    ReviewStoryBeatsStep,
    ReviewStoryPlotStep,
    ReviewStoryScenesStep,
    _dereference_schema,
    _load_dereferenced_schema,
    _mock_supporting_beats_by_gap,
    _strict_api_schema,
    _strip_optional_nulls,
    _supporting_beats_response_schema,
    assemble_interpolated_story_beats,
    build_beat_first_steps,
)
from pipeline.steps import GenerateSectionsStep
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
        "story-beats.major.json": "story_major_beats",
        "story-causal-gaps.json": "story_causal_gaps",
        "story-beats.draft.json": "story_beats_draft",
        "story-beats.reviewed.json": "story_beats",
        "story-plot.draft.json": "story_plot_draft",
        "story-plot.reviewed.json": "story_plot",
        "story-causal-debts.json": "story_causal_debts",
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
    ending_review_path = artifacts_dir / "causal-debt-ending-review.json"
    assert ending_review_path.is_file()
    ending_review = json.loads(ending_review_path.read_text(encoding="utf-8"))
    assert ending_review["passed"] is True
    assert {
        item["ending_classification"]
        for item in ending_review["debt_outcomes"]
    } == {"resolved", "intentionally_open"}
    state_snapshot_path = artifacts_dir / "story-state-snapshot.json"
    assert state_snapshot_path.is_file()
    state_snapshot = json.loads(
        state_snapshot_path.read_text(encoding="utf-8")
    )
    assert state_snapshot["snapshot_version"] == 1
    assert len(state_snapshot["semantic_fingerprint"]) == 64
    final_sections_path = artifacts_dir / "scenario-sections.final.json"
    assert final_sections_path.is_file()
    assert json.loads(final_sections_path.read_text(encoding="utf-8")) == output[
        "scenario_sections"
    ]
    polish_validation_path = (
        artifacts_dir / "final-polish-state-validation.json"
    )
    assert polish_validation_path.is_file()
    polish_validation = json.loads(
        polish_validation_path.read_text(encoding="utf-8")
    )
    assert polish_validation["passed"] is True
    assert (
        polish_validation["semantic_fingerprint"]
        == state_snapshot["semantic_fingerprint"]
    )
    assert not (artifacts_dir / "step-02-generate-outline.json").exists()
    assert len(output["scenario_sections"]) == 9
    assert len(output["rendered_html_pages"]["section_pages"]) == 9
    expected_event_ids = [
        mapping["event_id"]
        for chapter in output["scenario_outline_traceability"]["chapters"]
        for section in chapter["sections"]
        for mapping in section["beat_event_mappings"]
    ]
    assert [
        event_id
        for section in output["scenario_sections"]
        for event_id in section["state_updates"]["completed_event_ids"]
    ] == expected_event_ids
    assert (Path(context.artifacts_dir).parent / "index.html").is_file()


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
        "step-02b1-detect-causal-gaps",
        "step-02b2-interpolate-story-beats",
        "step-02c-review-story-beats",
    } <= preloaded


def test_beat_first_pipeline_can_resume_at_section_generation(
    make_context,
    base_config,
) -> None:
    base_config.beat_first_outline.enabled = True
    steps = build_minimal_steps(include_beat_first_outline=True)
    first_context, _trace = make_context("beat-first-section-resume")
    StepExecutionEngine(steps).run(first_context)

    resumed_context, resumed_trace = make_context("beat-first-section-resume")
    output = StepExecutionEngine(steps).run(
        resumed_context,
        ExecutionOptions(from_step="step-04-generate-sections"),
    )

    assert len(output["scenario_sections"]) == 9
    assert "scenario_outline_traceability" in output
    assert any(
        event["event"] == "artifacts_auto_loaded"
        and "scenario_outline_traceability" in event["outputs"]
        for event in resumed_trace.events
    )


def test_beat_first_pipeline_inserts_section_review_after_generation() -> None:
    names = [
        step.name
        for step in build_minimal_steps(
            include_beat_first_outline=True,
            include_scenario_review=True,
        )
    ]

    assert "step-02-review-outline" not in names
    assert names.index("step-04-review-sections") == names.index(
        "step-04-generate-sections"
    ) + 1
    assert names.index("step-04a-snapshot-story-state") == names.index(
        "step-04-review-sections"
    ) + 1
    assert names.index("step-04c-final-polish") == names.index(
        "step-04b-review-causal-debt-endings"
    ) + 1
    assert names.index("step-04d-validate-final-polish-state") == names.index(
        "step-04c-final-polish"
    ) + 1


def test_section_generation_rejects_missing_traced_event() -> None:
    traceability = {
        "chapters": [
            {
                "sections": [
                    {
                        "beat_event_mappings": [
                            {
                                "beat_id": "beat-a",
                                "scene_functions": ["signal"],
                                "event_id": "phase-1-beat-1",
                            },
                            {
                                "beat_id": "beat-b",
                                "scene_functions": ["execution"],
                                "event_id": "phase-1-beat-2",
                            },
                        ]
                    }
                ]
            }
        ]
    }
    generated = [
        {
            "state_updates": {
                "completed_event_ids": ["phase-1-beat-1"]
            }
        }
    ]

    with pytest.raises(ValueError, match="traceability"):
        GenerateSectionsStep._validate_traceability_completion(
            traceability, generated
        )


def test_beat_first_resume_rejects_tampered_checkpoint_state(
    make_context,
    base_config,
) -> None:
    base_config.beat_first_outline.enabled = True
    steps = build_minimal_steps(include_beat_first_outline=True)
    first_context, _trace = make_context("beat-first-tampered-state")
    StepExecutionEngine(steps).run(first_context)
    checkpoint_path = (
        Path(first_context.artifacts_dir)
        / "sections"
        / "chapter-001-section-001.json"
    )
    checkpoint = json.loads(checkpoint_path.read_text(encoding="utf-8"))
    checkpoint["state_after"]["recent_context"] = "tampered state"
    checkpoint_path.write_text(
        json.dumps(checkpoint, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )

    resumed_context, resumed_trace = make_context("beat-first-tampered-state")
    StepExecutionEngine(steps).run(
        resumed_context,
        ExecutionOptions(from_step="step-04-generate-sections"),
    )

    repaired = json.loads(checkpoint_path.read_text(encoding="utf-8"))
    assert repaired["state_after"]["recent_context"] != "tampered state"
    assert any(
        event["event"] == "subsection_generation_started"
        and event["chapter_no"] == 1
        and event["section_no"] == 1
        for event in resumed_trace.events
    )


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
            {
                **_load_example("story-beats.reviewed.json"),
                "beats": [
                    beat
                    for beat in _load_example("story-beats.reviewed.json")["beats"]
                    if beat["beat_level"] == "major"
                ],
            },
            _load_example("story-causal-gaps.json"),
            {
                "supporting_beats_by_gap": _mock_supporting_beats_by_gap(
                    _load_example("story-beats.reviewed.json"),
                    _load_example("story-causal-gaps.json"),
                )
            },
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
            _load_example("story-causal-debts.json"),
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

    assert len(provider.requests) == 13
    assert output["story_design"]["plot_id"] == "plot-collateral-main"


def test_beat_first_api_schema_is_self_contained_and_strict() -> None:
    artifact_schema = _load_dereferenced_schema("story-requirements.schema.json")
    api_schema = _strict_api_schema(artifact_schema)

    assert "$ref" not in json.dumps(api_schema)
    assert set(api_schema["required"]) == set(api_schema["properties"])
    assert "tone" in api_schema["required"]
    assert {"type": "null"} in api_schema["properties"]["tone"]["anyOf"]
    assert "uniqueItems" not in json.dumps(api_schema)


def test_planning_input_api_schema_removes_unsupported_keywords() -> None:
    schema = json.loads(
        (Path(__file__).resolve().parent.parent / "schemas" / "ai-pipeline-input.schema.json")
        .read_text(encoding="utf-8")
    )

    api_schema = _strict_api_schema(_dereference_schema(schema, schema))
    serialized = json.dumps(api_schema)

    assert '"$ref"' not in serialized
    assert '"uniqueItems"' not in serialized
    target_length = api_schema["properties"]["scenario_idea"]["properties"][
        "target_length"
    ]
    assert set(target_length["required"]) == set(target_length["properties"])


def test_plot_review_rejects_thread_membership_not_declared_by_beat(
    make_context,
) -> None:
    context, _trace = make_context("plot-thread-membership")
    context.shared_data["story_beats"] = _load_example("story-beats.reviewed.json")
    plot = _load_example("story-plot.reviewed.json")
    thread, undeclared_beat_id = next(
        (thread, beat["beat_id"])
        for thread in plot["plot_threads"]
        for beat in context.shared_data["story_beats"]["beats"]
        if thread["thread_id"] not in beat["affected_plot_thread_ids"]
    )
    thread["beat_ids"].append(undeclared_beat_id)

    with pytest.raises(ValueError, match="does not match reviewed beats"):
        ReviewStoryPlotStep()._validate_review(context, plot, {})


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
    context.shared_data["story_major_beats"] = {
        **_load_example("story-beats.reviewed.json"),
        "beats": [
            beat
            for beat in _load_example("story-beats.reviewed.json")["beats"]
            if beat["beat_level"] == "major"
        ],
    }
    context.shared_data["story_causal_gaps"] = _load_example(
        "story-causal-gaps.json"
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


def test_causal_gap_prompt_does_not_interpolate_beats(make_context) -> None:
    context, _trace = make_context("causal-gap-prompt")
    major_beats = _load_example("story-beats.reviewed.json")
    major_beats["beats"] = [
        beat for beat in major_beats["beats"] if beat["beat_level"] == "major"
    ]
    context.shared_data["story_requirements"] = _load_example(
        "story-requirements.json"
    )
    context.shared_data["story_major_beats"] = major_beats
    context.shared_data["character_profiles"] = _load_example(
        "character-profiles.json"
    )

    prompt = DetectCausalGapsStep()._build_prompt(context)

    assert "Do not add or rewrite beats" in prompt
    assert "exactly one transition assessment for each adjacent pair" in prompt


def test_interpolation_prompt_requires_gap_traceability(make_context) -> None:
    context, _trace = make_context("interpolation-prompt")
    major_beats = _load_example("story-beats.reviewed.json")
    major_beats["beats"] = [
        beat for beat in major_beats["beats"] if beat["beat_level"] == "major"
    ]
    context.shared_data["story_major_beats"] = major_beats
    context.shared_data["story_causal_gaps"] = _load_example(
        "story-causal-gaps.json"
    )
    context.shared_data["character_profiles"] = _load_example(
        "character-profiles.json"
    )

    prompt = InterpolateStoryBeatsStep()._build_prompt(context)

    assert "Generate only the minimum supporting beat content" in prompt
    assert "never return a major beat" in prompt
    assert "application assigns beat_id" in prompt


def test_interpolation_schema_requires_only_gap_keyed_supporting_content() -> None:
    gaps = _load_example("story-causal-gaps.json")
    schema = _supporting_beats_response_schema(gaps)
    groups = schema["properties"]["supporting_beats_by_gap"]
    expected_gap_ids = [
        item["gap_id"]
        for item in gaps["transition_assessments"]
        if item["status"] == "gap"
    ]

    assert groups["required"] == expected_gap_ids
    assert set(groups["properties"]) == set(expected_gap_ids)
    supporting_schema = next(
        iter(groups["properties"].values())
    )["items"]
    for application_owned in (
        "beat_id",
        "beat_level",
        "parent_major_beat_id",
        "source_gap_ids",
    ):
        assert application_owned not in supporting_schema["properties"]


def test_interpolation_assembly_preserves_major_objects_exactly() -> None:
    complete = _load_example("story-beats.reviewed.json")
    major = {
        "requirements_title": complete["requirements_title"],
        "beats": [
            beat
            for beat in complete["beats"]
            if beat["beat_level"] == "major"
        ],
    }
    gaps = _load_example("story-causal-gaps.json")
    groups = {}
    for assessment in gaps["transition_assessments"]:
        if assessment["status"] != "gap":
            continue
        gap_id = assessment["gap_id"]
        groups[gap_id] = [
            {
                key: value
                for key, value in beat.items()
                if key
                not in {
                    "beat_id",
                    "beat_level",
                    "parent_major_beat_id",
                    "source_gap_ids",
                }
            }
            for beat in complete["beats"]
            if gap_id in beat["source_gap_ids"]
        ]

    assembled = assemble_interpolated_story_beats(
        major_beats=major,
        causal_gaps=gaps,
        supporting_beats_by_gap=groups,
    )

    assert [
        beat
        for beat in assembled["beats"]
        if beat["beat_level"] == "major"
    ] == major["beats"]
    assert all(
        beat["beat_id"].startswith("beat-gap-")
        for beat in assembled["beats"]
        if beat["beat_level"] == "supporting"
    )

    first_gap_id = next(iter(groups))
    groups[first_gap_id][0]["beat_id"] = "beat-model-owned"
    reassembled = assemble_interpolated_story_beats(
        major_beats=major,
        causal_gaps=gaps,
        supporting_beats_by_gap=groups,
    )
    first_supporting = next(
        beat
        for beat in reassembled["beats"]
        if beat["beat_level"] == "supporting"
    )
    assert first_supporting["beat_id"] != "beat-model-owned"


def test_scene_review_prompt_requires_corrections_before_passing(
    make_context,
) -> None:
    context, _trace = make_context("scene-review-prompt")
    context.shared_data["story_scenes_draft"] = _load_example(
        "story-scenes.reviewed.json"
    )
    context.shared_data["story_causal_debts"] = _load_example(
        "story-causal-debts.json"
    )

    prompt = ReviewStoryScenesStep()._build_prompt(context)

    assert "Apply every blocking correction" in prompt
    assert "Set passed=true when the returned revised scenes" in prompt
