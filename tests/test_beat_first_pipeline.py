from __future__ import annotations

from copy import deepcopy
import json
from pathlib import Path

import pytest

from pipeline.beat_first_steps import (
    AssembleStoryChaptersStep,
    AssembleStoryScenesStep,
    BuildStoryPlotStep,
    DetectCausalGapsStep,
    InterpolateStoryBeatsStep,
    PlanCausalDebtsStep,
    PlanCharacterInteractionDynamicsStep,
    RealizeStoryRequirementsStep,
    ReviewStoryBeatsStep,
    ReviewStoryChaptersStep,
    ReviewStoryPlotStep,
    ReviewStoryScenesStep,
    UpstreamStoryRequirementError,
    _apply_scene_replacement_patches,
    _dereference_schema,
    _load_dereferenced_schema,
    _hard_beat_requirements,
    _mock_supporting_beats_by_gap,
    _normalize_scene_contract_drift,
    _review_supporting_beats_response_schema,
    _scene_interaction_coverage_ledger,
    _scene_patch_authoritative_context,
    _scene_patch_repair_plan,
    _strict_api_schema,
    _strip_optional_nulls,
    _supporting_beats_response_schema,
    assemble_interpolated_story_beats,
    apply_requirement_realizations,
    build_beat_first_steps,
    restore_plot_beat_memberships,
)
from pipeline.steps import GenerateSectionsStep
from pipeline.engine import ExecutionOptions, StepExecutionEngine
from pipeline.steps import build_minimal_steps
from pipeline.text_generation import MockTextGenerationProvider


EXAMPLES_DIR = Path(__file__).resolve().parent.parent / "examples" / "beat-first"


def _load_example(name: str) -> dict[str, object]:
    return json.loads((EXAMPLES_DIR / name).read_text(encoding="utf-8"))


def _replace_string_values(value, replacements: dict[str, str]):
    if isinstance(value, list):
        return [
            _replace_string_values(item, replacements) for item in value
        ]
    if isinstance(value, dict):
        return {
            key: _replace_string_values(item, replacements)
            for key, item in value.items()
        }
    if isinstance(value, str):
        return replacements.get(value, value)
    return value


def _deterministic_supporting_id_replacements() -> dict[str, str]:
    complete = _load_example("story-beats.reviewed.json")
    replacements: dict[str, str] = {}
    by_gap: dict[str, list[dict]] = {}
    for beat in complete["beats"]:
        if beat["beat_level"] != "supporting":
            continue
        for gap_id in beat["source_gap_ids"]:
            by_gap.setdefault(gap_id, []).append(beat)
    for gap_id, beats in by_gap.items():
        for index, beat in enumerate(beats, start=1):
            replacements[beat["beat_id"]] = (
                f"beat-{gap_id}-support-{index:03d}"
            )
    return replacements


def _major_only_story_beats() -> dict[str, object]:
    complete = _load_example("story-beats.reviewed.json")
    return {
        **complete,
        "beats": [
            beat
            for beat in complete["beats"]
            if beat["beat_level"] == "major"
        ],
    }


def _populate_supporting_beat_context(context):
    complete = _load_example("story-beats.reviewed.json")
    gaps = _load_example("story-causal-gaps.json")
    major = _major_only_story_beats()
    context.shared_data.update(
        {
            "story_requirements": _load_example(
                "story-requirements.json"
            ),
            "story_major_beats": major,
            "story_causal_gaps": gaps,
            "story_beats_draft": complete,
            "character_profiles": _load_example(
                "character-profiles.json"
            ),
        }
    )
    return complete, gaps, major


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
        "story-beats.major.realized.json": "story_major_beats",
        "story-causal-gaps.json": "story_causal_gaps",
        "story-beats.draft.json": "story_beats_draft",
        "story-beats.reviewed.json": "story_beats",
        "story-plot.draft.json": "story_plot_draft",
        "story-plot.reviewed.json": "story_plot",
        "story-causal-debts.json": "story_causal_debts",
        "story-design.json": "story_design",
        "character-interaction-dynamics.json": (
            "character_interaction_dynamics"
        ),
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
    focused_channels = {
        subsection["psychological_focus"]["expression_channel"]
        for chapter in output["scenario_outline"]["chapters"]
        for section in chapter["sections"]
        for subsection in section["subsections"]
        if subsection["psychological_focus"]["source_dynamic_ids"]
    }
    assert focused_channels == {"dialogue", "mixed", "nonverbal"}
    assert {
        dynamic["recommended_interaction_mode"]
        for dynamic in output["character_interaction_dynamics"]["dynamics"]
    } == {
        "negotiation",
        "emotional_exchange",
        "practical_exchange",
        "nonverbal",
    }
    nonverbal_location = next(
        (chapter["chapter_no"], section["section_no"])
        for chapter in output["scenario_outline"]["chapters"]
        for section in chapter["sections"]
        if any(
            subsection["psychological_focus"]["expression_channel"]
            == "nonverbal"
            for subsection in section["subsections"]
        )
    )
    nonverbal_section = next(
        section
        for section in output["scenario_sections"]
        if (section["chapter_no"], section["section_no"])
        == nonverbal_location
    )
    assert {
        block["type"] for block in nonverbal_section["narrative_blocks"]
    } == {"narration"}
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
        "step-02b0-realize-story-requirements",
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
    context.shared_data["character_profiles"] = _load_example(
        "character-profiles.json"
    )
    supporting_id_replacements = (
        _deterministic_supporting_id_replacements()
    )
    def compatible(name: str):
        return _replace_string_values(
            _load_example(name),
            supporting_id_replacements,
        )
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
            {
                "requirement_realizations": {
                    requirement["requirement_id"]: {
                        "status": "already_realized",
                        "evidence_beat_ids": [
                            next(
                                beat["beat_id"]
                                for beat in _load_example(
                                    "story-beats.reviewed.json"
                                )["beats"]
                                if beat["beat_level"] == "major"
                            )
                        ],
                        "explanation": "already realized",
                        "insertion_after_major_beat_id": None,
                        "repair_major_beat": None,
                    }
                    for requirement in _hard_beat_requirements(
                        _load_example("story-requirements.json")
                    )
                }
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
                "supporting_beats_by_gap": _mock_supporting_beats_by_gap(
                    _load_example("story-beats.reviewed.json"),
                    _load_example("story-causal-gaps.json"),
                ),
            },
            compatible("story-plot.reviewed.json"),
            {
                "story_plot_review": {
                    "passed": True,
                    "summary": "reviewed",
                    "findings": [],
                },
                "story_plot": compatible("story-plot.reviewed.json"),
            },
            compatible("story-causal-debts.json"),
            compatible("story-design.json"),
            compatible("character-interaction-dynamics.json"),
            compatible("story-scenes.reviewed.json"),
            {
                "story_scene_review": {
                    "passed": True,
                    "summary": "reviewed",
                    "findings": [],
                    "warnings": [],
                },
                "story_scenes": compatible("story-scenes.reviewed.json"),
            },
            compatible("story-chapters.reviewed.json"),
            {
                "story_chapter_review": {
                    "passed": True,
                    "summary": "reviewed",
                    "findings": [],
                },
                "story_chapters": compatible("story-chapters.reviewed.json"),
            },
        ]
    )
    context.text_generation_provider = provider

    output = StepExecutionEngine(build_beat_first_steps()).run(context)

    assert len(provider.requests) == 15
    assert output["story_design"]["plot_id"] == "plot-collateral-main"


def test_character_interaction_step_follows_story_design() -> None:
    names = [step.name for step in build_beat_first_steps()]

    interaction_index = names.index(
        "step-02f1-plan-character-interaction-dynamics"
    )
    assert names[interaction_index - 1] == "step-02f-finalize-story-design"
    assert names[interaction_index + 1] == "step-02g-assemble-story-scenes"


def test_causal_debt_retry_prompt_includes_exact_scheduling_failure(
    make_context,
) -> None:
    context, _trace = make_context("causal-debt-retry")
    context.shared_data.update(
        {
            "story_beats": _load_example("story-beats.reviewed.json"),
            "story_plot": _load_example("story-plot.reviewed.json"),
        }
    )
    valid = _load_example("story-causal-debts.json")
    provider = MockTextGenerationProvider([valid])
    context.text_generation_provider = provider
    reason = (
        "Causal debt validation failed: debt-final schedules a consequence "
        "before its source"
    )

    result = PlanCausalDebtsStep().run_with_prompt_revision(context, reason)

    assert result.output["story_causal_debts"] == valid
    assert "ALL VALIDATION FAILURES FROM THIS RUN" in provider.requests[0].prompt
    assert reason in provider.requests[0].prompt
    assert "strictly later than its source beat" in provider.requests[0].prompt


def test_causal_debt_fallback_keeps_every_prior_validation_failure(
    make_context,
) -> None:
    context, _trace = make_context("causal-debt-failure-history")
    context.shared_data.update(
        {
            "story_beats": _load_example("story-beats.reviewed.json"),
            "story_plot": _load_example("story-plot.reviewed.json"),
        }
    )
    valid = _load_example("story-causal-debts.json")
    provider = MockTextGenerationProvider([valid, valid])
    context.text_generation_provider = provider
    first_reason = "debt-a schedules a consequence before its source"
    second_reason = "debt-b payoff occurs after its deadline"
    step = PlanCausalDebtsStep()

    step.run_with_prompt_revision(context, first_reason)
    step.run_fallback(context, second_reason)

    fallback_prompt = provider.requests[1].prompt
    assert first_reason in fallback_prompt
    assert second_reason in fallback_prompt


def test_character_interaction_prompt_avoids_scripted_exchange_rules(
    make_context,
) -> None:
    context, _trace = make_context("interaction-prompt")
    context.shared_data.update(
        {
            "story_requirements": _load_example("story-requirements.json"),
            "story_beats": _load_example("story-beats.reviewed.json"),
            "story_plot": _load_example("story-plot.reviewed.json"),
            "story_causal_debts": _load_example(
                "story-causal-debts.json"
            ),
            "story_design": _load_example("story-design.json"),
            "character_profiles": _load_example("character-profiles.json"),
        }
    )

    prompt = PlanCharacterInteractionDynamicsStep()._build_prompt(context)

    assert "Do not write scenes, prose, dialogue, individual utterances" in prompt
    assert "minimum dialogue" not in prompt.lower()
    assert "maximum dialogue" not in prompt.lower()
    assert "dialogue turn" not in prompt.lower()
    assert "ordered exchange" in prompt


def test_character_interaction_semantic_failure_is_retried(
    make_context,
) -> None:
    context, _trace = make_context("interaction-retry")
    context.config.text_generation.step_timeout_seconds[
        "step-02f1-plan-character-interaction-dynamics"
    ] = 600
    context.shared_data.update(
        {
            "story_requirements": _load_example("story-requirements.json"),
            "story_beats": _load_example("story-beats.reviewed.json"),
            "story_plot": _load_example("story-plot.reviewed.json"),
            "story_causal_debts": _load_example(
                "story-causal-debts.json"
            ),
            "story_design": _load_example("story-design.json"),
            "character_profiles": _load_example("character-profiles.json"),
        }
    )
    valid = _load_example("character-interaction-dynamics.json")
    invalid = {**valid, "plot_id": "plot-wrong"}
    provider = MockTextGenerationProvider([invalid, valid])
    context.text_generation_provider = provider

    output = StepExecutionEngine(
        [PlanCharacterInteractionDynamicsStep()]
    ).run(context)

    assert len(provider.requests) == 2
    assert {request.timeout_seconds for request in provider.requests} == {600}
    assert "PREVIOUS ATTEMPT VALIDATION FAILURES" in provider.requests[1].prompt
    assert "plot_id_mismatch" in provider.requests[1].prompt
    assert (
        output["character_interaction_dynamics"]["plot_id"]
        == "plot-collateral-main"
    )
    stored = Path(context.artifacts_dir) / (
        "character-interaction-dynamics.json"
    )
    assert json.loads(stored.read_text(encoding="utf-8")) == valid


def test_character_interaction_fallback_receives_all_validation_failures(
    make_context,
) -> None:
    context, _trace = make_context("interaction-fallback")
    context.shared_data.update(
        {
            "story_requirements": _load_example("story-requirements.json"),
            "story_beats": _load_example("story-beats.reviewed.json"),
            "story_plot": _load_example("story-plot.reviewed.json"),
            "story_causal_debts": _load_example(
                "story-causal-debts.json"
            ),
            "story_design": _load_example("story-design.json"),
            "character_profiles": _load_example("character-profiles.json"),
        }
    )
    valid = _load_example("character-interaction-dynamics.json")
    provider = MockTextGenerationProvider([valid])
    context.text_generation_provider = provider
    failures = (
        "Character interaction validation failed (2 issue(s)): "
        "source_beat_without_interaction at dynamics[0].source_beat_ids[0]: "
        "requires two participants; negotiation_without_mutual_dependency at "
        "dynamics[0].pressures: requires mutual dependency"
    )

    result = PlanCharacterInteractionDynamicsStep().run_fallback(
        context,
        failures,
    )

    assert result.output["character_interaction_dynamics"] == valid
    assert failures in provider.requests[0].prompt
    assert "Correct every listed issue" in provider.requests[0].prompt


def test_character_interaction_artifact_restores_canonical_payload() -> None:
    step = PlanCharacterInteractionDynamicsStep()
    artifact = _load_example("character-interaction-dynamics.json")

    assert step.artifact_filename() == "character-interaction-dynamics.json"
    assert step.restore_artifact(artifact) == {
        "character_interaction_dynamics": artifact
    }


def test_scene_assembly_semantic_failure_uses_revision_prompt(
    make_context,
) -> None:
    context, _trace = make_context("scene-assembly-retry")
    context.config.text_generation.step_timeout_seconds[
        "step-02g-assemble-story-scenes"
    ] = 300
    context.shared_data.update(
        {
            "story_beats": _load_example("story-beats.reviewed.json"),
            "story_plot": _load_example("story-plot.reviewed.json"),
            "story_causal_debts": _load_example("story-causal-debts.json"),
            "story_design": _load_example("story-design.json"),
            "character_interaction_dynamics": _load_example(
                "character-interaction-dynamics.json"
            ),
            "character_profiles": _load_example("character-profiles.json"),
        }
    )
    valid = _load_example("story-scenes.reviewed.json")
    invalid = json.loads(json.dumps(valid))
    guidance = next(
        scene["interaction_guidance"]
        for scene in invalid["scenes"]
        if scene["interaction_guidance"]["interaction_mode"] != "none"
    )
    guidance["source_dynamic_ids"] = ["interaction-dynamic-unknown"]
    provider = MockTextGenerationProvider([invalid, valid])
    context.text_generation_provider = provider

    output = StepExecutionEngine([AssembleStoryScenesStep()]).run(context)

    assert output["story_scenes_draft"] == valid
    assert len(provider.requests) == 2
    assert {request.timeout_seconds for request in provider.requests} == {300}
    assert "completed_dynamic_ids must be a subset" in provider.requests[0].prompt
    assert "VALIDATION FAILURES AND NON-REGRESSION CONDITIONS" in (
        provider.requests[1].prompt
    )
    assert "unknown_interaction_dynamic" in provider.requests[1].prompt
    assert "unassigned_interaction_dynamic" in provider.requests[1].prompt
    assert "PREVIOUS COMPLETE SCENE CANDIDATE" in provider.requests[1].prompt
    assert "CURRENT COVERAGE LEDGER" in provider.requests[1].prompt
    assert "STRUCTURED CURRENT VALIDATION ISSUES" in provider.requests[1].prompt
    assert '"code": "unknown_interaction_dynamic"' in (
        provider.requests[1].prompt
    )
    assert '"scene_id": "scene-bank-offer"' in provider.requests[1].prompt
    assert '"included_beat_ids"' in provider.requests[1].prompt
    assert '"participating_character_ids"' in provider.requests[1].prompt
    assert '"interaction_guidance"' in provider.requests[1].prompt
    assert "interaction-dynamic-unknown" in provider.requests[1].prompt
    assert (
        "interaction-dynamic-founders-collateral"
        in provider.requests[1].prompt
    )


def test_scene_assembly_normalizes_upstream_determined_scene_metadata(
    make_context,
) -> None:
    context, _trace = make_context("scene-assembly-contract-normalization")
    context.shared_data.update(
        {
            "story_beats": _load_example("story-beats.reviewed.json"),
            "story_plot": _load_example("story-plot.reviewed.json"),
            "story_causal_debts": _load_example("story-causal-debts.json"),
            "story_design": _load_example("story-design.json"),
            "character_interaction_dynamics": _load_example(
                "character-interaction-dynamics.json"
            ),
            "character_profiles": _load_example("character-profiles.json"),
        }
    )
    valid = _load_example("story-scenes.reviewed.json")
    invalid = deepcopy(valid)
    scene = next(
        item
        for item in invalid["scenes"]
        if item["scene_id"] == "scene-bank-offer"
    )
    scene["beat_realizations"][0]["scene_functions"].append("signal")
    scene["participating_character_ids"].remove("c-kamiya")
    provider = MockTextGenerationProvider([invalid])
    context.text_generation_provider = provider

    result = AssembleStoryScenesStep().run(context)

    assert result.output["story_scenes_draft"] == valid
    assert len(provider.requests) == 1


def test_scene_assembly_fallback_receives_all_validation_failures(
    make_context,
) -> None:
    context, _trace = make_context("scene-assembly-fallback")
    context.shared_data.update(
        {
            "story_beats": _load_example("story-beats.reviewed.json"),
            "story_plot": _load_example("story-plot.reviewed.json"),
            "story_causal_debts": _load_example("story-causal-debts.json"),
            "story_design": _load_example("story-design.json"),
            "character_interaction_dynamics": _load_example(
                "character-interaction-dynamics.json"
            ),
            "character_profiles": _load_example("character-profiles.json"),
        }
    )
    valid = _load_example("story-scenes.reviewed.json")
    provider = MockTextGenerationProvider([valid])
    context.text_generation_provider = provider
    failures = (
        "Scene interaction validation failed (2 issue(s)): "
        "unknown_interaction_dynamic at scenes[0]: unknown; "
        "unassigned_interaction_dynamic at scenes: unassigned"
    )

    result = AssembleStoryScenesStep().run_fallback(context, failures)

    assert result.output["story_scenes_draft"] == valid
    assert failures in provider.requests[0].prompt
    assert "Correct every listed issue" in provider.requests[0].prompt


def test_scene_assembly_fallback_receives_latest_failed_candidate(
    make_context,
) -> None:
    context, _trace = make_context("scene-assembly-candidate-fallback")
    context.shared_data.update(
        {
            "story_beats": _load_example("story-beats.reviewed.json"),
            "story_plot": _load_example("story-plot.reviewed.json"),
            "story_causal_debts": _load_example("story-causal-debts.json"),
            "story_design": _load_example("story-design.json"),
            "character_interaction_dynamics": _load_example(
                "character-interaction-dynamics.json"
            ),
            "character_profiles": _load_example("character-profiles.json"),
        }
    )
    valid = _load_example("story-scenes.reviewed.json")
    invalid_initial = json.loads(json.dumps(valid))
    invalid_revision = json.loads(json.dumps(valid))
    initial_guidance = next(
        scene["interaction_guidance"]
        for scene in invalid_initial["scenes"]
        if scene["interaction_guidance"]["interaction_mode"] != "none"
    )
    revision_guidance = next(
        scene["interaction_guidance"]
        for scene in invalid_revision["scenes"]
        if scene["interaction_guidance"]["interaction_mode"] != "none"
    )
    initial_guidance["source_dynamic_ids"] = [
        "interaction-dynamic-initial-unknown"
    ]
    revision_guidance["source_dynamic_ids"] = [
        "interaction-dynamic-revision-unknown"
    ]
    provider = MockTextGenerationProvider(
        [invalid_initial, invalid_revision, valid]
    )
    context.text_generation_provider = provider
    step = AssembleStoryScenesStep()

    output = StepExecutionEngine([step]).run(context)

    assert output["story_scenes_draft"] == valid
    assert len(provider.requests) == 3
    revision_prompt = provider.requests[1].prompt
    fallback_prompt = provider.requests[2].prompt
    assert "interaction-dynamic-initial-unknown" in revision_prompt
    assert "interaction-dynamic-revision-unknown" in fallback_prompt
    assert "interaction-dynamic-initial-unknown" in fallback_prompt
    assert "unknown_interaction_dynamic" in fallback_prompt
    assert "unassigned_interaction_dynamic" in fallback_prompt
    assert (
        "interaction-dynamic-founders-collateral" in fallback_prompt
    )

    post_success_provider = MockTextGenerationProvider([valid])
    context.text_generation_provider = post_success_provider
    step.run_fallback(context, "post-success diagnostic")

    assert (
        "PREVIOUS SCENE CANDIDATE (COMPACT SNAPSHOT)"
        not in post_success_provider.requests[0].prompt
    )


def test_scene_assembly_keeps_latest_candidate_when_issue_count_is_equal(
    make_context,
) -> None:
    context, _trace = make_context("scene-assembly-equal-issue-count")
    context.shared_data.update(
        {
            "story_beats": _load_example("story-beats.reviewed.json"),
            "story_plot": _load_example("story-plot.reviewed.json"),
            "story_causal_debts": _load_example("story-causal-debts.json"),
            "story_design": _load_example("story-design.json"),
            "character_interaction_dynamics": _load_example(
                "character-interaction-dynamics.json"
            ),
            "character_profiles": _load_example("character-profiles.json"),
        }
    )
    valid = _load_example("story-scenes.reviewed.json")
    target_scene = next(
        scene
        for scene in valid["scenes"]
        if scene["interaction_guidance"]["completed_dynamic_ids"]
    )
    initial = deepcopy(valid)
    initial_scene = next(
        scene
        for scene in initial["scenes"]
        if scene["scene_id"] == target_scene["scene_id"]
    )
    initial_scene["interaction_guidance"]["completed_dynamic_ids"] = []

    equal_count_repair = deepcopy(target_scene)
    other_dynamic_id = next(
        dynamic["interaction_dynamic_id"]
        for dynamic in context.shared_data[
            "character_interaction_dynamics"
        ]["dynamics"]
        if set(dynamic["source_beat_ids"]).isdisjoint(
            target_scene["included_beat_ids"]
        )
    )
    equal_count_repair["interaction_guidance"][
        "source_dynamic_ids"
    ].append(other_dynamic_id)
    provider = MockTextGenerationProvider(
        [
            initial,
            {
                "scene_patches": [
                    {
                        "scene_id": target_scene["scene_id"],
                        "scene": equal_count_repair,
                    }
                ]
            },
            {
                "scene_patches": [
                    {
                        "scene_id": target_scene["scene_id"],
                        "scene": target_scene,
                    }
                ]
            },
        ]
    )
    context.text_generation_provider = provider
    step = AssembleStoryScenesStep()

    with pytest.raises(ValueError) as initial_error:
        step.run(context)
    with pytest.raises(
        ValueError,
        match="dynamic_without_source_beat_in_scene",
    ) as repair_error:
        step.run_with_prompt_revision(
            context,
            str(initial_error.value),
        )

    assert {
        issue["code"] for issue in step._failed_issue_payloads
    } == {"dynamic_without_source_beat_in_scene"}
    latest_candidate = step._failed_candidate_for(context)
    assert latest_candidate is not None
    latest_scene = next(
        scene
        for scene in latest_candidate["scenes"]
        if scene["scene_id"] == target_scene["scene_id"]
    )
    assert other_dynamic_id in latest_scene["interaction_guidance"][
        "source_dynamic_ids"
    ]

    result = step.run_fallback(context, str(repair_error.value))

    assert result.output["story_scenes_draft"] == valid
    assert "dynamic_without_source_beat_in_scene" in (
        provider.requests[2].prompt
    )


def test_scene_assembly_new_initial_run_reuses_persisted_failed_candidate(
    make_context,
) -> None:
    context, _trace = make_context("scene-assembly-candidate-reset")
    context.shared_data.update(
        {
            "story_beats": _load_example("story-beats.reviewed.json"),
            "story_plot": _load_example("story-plot.reviewed.json"),
            "story_causal_debts": _load_example("story-causal-debts.json"),
            "story_design": _load_example("story-design.json"),
            "character_interaction_dynamics": _load_example(
                "character-interaction-dynamics.json"
            ),
            "character_profiles": _load_example("character-profiles.json"),
        }
    )
    valid = _load_example("story-scenes.reviewed.json")
    invalid = json.loads(json.dumps(valid))
    guidance = next(
        scene["interaction_guidance"]
        for scene in invalid["scenes"]
        if scene["interaction_guidance"]["interaction_mode"] != "none"
    )
    guidance["source_dynamic_ids"] = ["interaction-dynamic-stale"]
    step = AssembleStoryScenesStep()
    context.text_generation_provider = MockTextGenerationProvider([invalid])

    with pytest.raises(ValueError, match="unknown_interaction_dynamic"):
        step.run(context)

    context.text_generation_provider = MockTextGenerationProvider(
        [RuntimeError("new initial provider failure")]
    )
    with pytest.raises(RuntimeError, match="new initial provider failure"):
        step.run(context)

    provider = MockTextGenerationProvider([valid])
    context.text_generation_provider = provider
    step.run_fallback(context, "provider failure")

    assert "PREVIOUS COMPLETE SCENE CANDIDATE" in provider.requests[0].prompt
    assert "interaction-dynamic-stale" in provider.requests[0].prompt
    assert not (
        Path(context.artifacts_dir) / "story-scenes.draft.rejected.json"
    ).exists()
    assert not (
        Path(context.artifacts_dir)
        / "story-scenes.draft.rejected.validation.json"
    ).exists()


def test_scene_assembly_resumes_schema_invalid_rejected_candidate(
    make_context,
) -> None:
    context, _trace = make_context("scene-assembly-schema-resume")
    context.shared_data.update(
        {
            "story_beats": _load_example("story-beats.reviewed.json"),
            "story_plot": _load_example("story-plot.reviewed.json"),
            "story_causal_debts": _load_example("story-causal-debts.json"),
            "story_design": _load_example("story-design.json"),
            "character_interaction_dynamics": _load_example(
                "character-interaction-dynamics.json"
            ),
            "character_profiles": _load_example("character-profiles.json"),
        }
    )
    valid = _load_example("story-scenes.reviewed.json")
    target_scene = next(
        scene
        for scene in valid["scenes"]
        if scene["interaction_guidance"]["completed_dynamic_ids"]
    )
    invalid = deepcopy(valid)
    invalid_scene = next(
        scene
        for scene in invalid["scenes"]
        if scene["scene_id"] == target_scene["scene_id"]
    )
    invalid_scene["interaction_guidance"]["completed_dynamic_ids"] = []
    context.text_generation_provider = MockTextGenerationProvider([invalid])

    with pytest.raises(ValueError, match="scene_schema_violation"):
        AssembleStoryScenesStep().run(context)

    provider = MockTextGenerationProvider(
        [
            {
                "scene_patches": [
                    {
                        "scene_id": target_scene["scene_id"],
                        "scene": target_scene,
                    }
                ]
            }
        ]
    )
    context.text_generation_provider = provider

    result = AssembleStoryScenesStep().run(context)

    assert result.output["story_scenes_draft"] == valid
    assert len(provider.requests) == 1
    assert "PREVIOUS COMPLETE SCENE CANDIDATE" in provider.requests[0].prompt
    assert "scene_schema_violation" in provider.requests[0].prompt


def test_scene_assembly_uses_full_regeneration_for_topology_failure(
    make_context,
) -> None:
    context, _trace = make_context("scene-assembly-full-regeneration")
    context.shared_data.update(
        {
            "story_beats": _load_example("story-beats.reviewed.json"),
            "story_plot": _load_example("story-plot.reviewed.json"),
            "story_causal_debts": _load_example("story-causal-debts.json"),
            "story_design": _load_example("story-design.json"),
            "character_interaction_dynamics": _load_example(
                "character-interaction-dynamics.json"
            ),
            "character_profiles": _load_example("character-profiles.json"),
        }
    )
    valid = _load_example("story-scenes.reviewed.json")
    invalid = json.loads(json.dumps(valid))
    invalid["plot_id"] = "plot-wrong"
    provider = MockTextGenerationProvider([invalid, valid])
    context.text_generation_provider = provider

    output = StepExecutionEngine([AssembleStoryScenesStep()]).run(context)

    assert output["story_scenes_draft"] == valid
    retry_prompt = provider.requests[1].prompt
    assert "STRUCTURALLY UNREPAIRABLE CANDIDATE" in retry_prompt
    assert "Return a complete corrected story scene artifact" in retry_prompt
    assert "Return scene_patches" not in retry_prompt


def test_scene_assembly_uses_full_regeneration_for_completion_slot_collision(
    make_context,
) -> None:
    context, _trace = make_context(
        "scene-assembly-completion-slot-collision"
    )
    context.shared_data.update(
        {
            "story_beats": _load_example("story-beats.reviewed.json"),
            "story_plot": _load_example("story-plot.reviewed.json"),
            "story_causal_debts": _load_example("story-causal-debts.json"),
            "story_design": _load_example("story-design.json"),
            "character_interaction_dynamics": _load_example(
                "character-interaction-dynamics.json"
            ),
            "character_profiles": _load_example("character-profiles.json"),
        }
    )
    dynamics = context.shared_data["character_interaction_dynamics"][
        "dynamics"
    ]
    original_dynamic = next(
        dynamic
        for dynamic in dynamics
        if dynamic["interaction_dynamic_id"]
        == "interaction-dynamic-bank-terms"
    )
    colliding_dynamic = deepcopy(original_dynamic)
    colliding_dynamic["interaction_dynamic_id"] = (
        "interaction-dynamic-bank-terms-parallel"
    )
    dynamics.append(colliding_dynamic)

    invalid = _load_example("story-scenes.reviewed.json")
    completion_scene = next(
        scene
        for scene in invalid["scenes"]
        if "interaction-dynamic-bank-terms"
        in scene["interaction_guidance"]["completed_dynamic_ids"]
    )
    completion_scene["interaction_guidance"]["source_dynamic_ids"].append(
        colliding_dynamic["interaction_dynamic_id"]
    )
    step = AssembleStoryScenesStep()
    context.text_generation_provider = MockTextGenerationProvider([invalid])

    with pytest.raises(
        ValueError,
        match="interaction_change_not_realized",
    ) as initial_error:
        step.run(context)

    ledger = _scene_interaction_coverage_ledger(context, invalid)
    assert ledger["completion_slot_conflicts"] == [
        {
            "dynamic_id": colliding_dynamic["interaction_dynamic_id"],
            "final_source_beat_id": original_dynamic[
                "source_beat_ids"
            ][-1],
            "occupied_scene_id": completion_scene["scene_id"],
            "occupied_by_dynamic_ids": [
                original_dynamic["interaction_dynamic_id"]
            ],
            "required_repair": "split_final_source_beat_scene",
        }
    ]

    provider = MockTextGenerationProvider(
        [RuntimeError("stop after inspecting regeneration prompt")]
    )
    context.text_generation_provider = provider
    with pytest.raises(
        RuntimeError,
        match="stop after inspecting regeneration prompt",
    ):
        step.run_with_prompt_revision(
            context,
            str(initial_error.value),
        )

    retry_prompt = provider.requests[0].prompt
    assert "STRUCTURALLY UNREPAIRABLE CANDIDATE" in retry_prompt
    assert "CURRENT COVERAGE LEDGER FOR THE REJECTED CANDIDATE" in (
        retry_prompt
    )
    assert '"required_repair": "split_final_source_beat_scene"' in (
        retry_prompt
    )
    assert "split that beat across enough consecutive scenes" in retry_prompt
    assert "Return scene_patches" not in retry_prompt


def test_scene_patch_targets_partially_created_completion_split(
    make_context,
) -> None:
    context, _trace = make_context(
        "scene-assembly-partial-completion-split"
    )
    context.shared_data.update(
        {
            "story_beats": _load_example("story-beats.reviewed.json"),
            "story_plot": _load_example("story-plot.reviewed.json"),
            "story_causal_debts": _load_example("story-causal-debts.json"),
            "story_design": _load_example("story-design.json"),
            "character_interaction_dynamics": _load_example(
                "character-interaction-dynamics.json"
            ),
            "character_profiles": _load_example("character-profiles.json"),
        }
    )
    dynamics = context.shared_data["character_interaction_dynamics"][
        "dynamics"
    ]
    original_dynamic = next(
        dynamic
        for dynamic in dynamics
        if dynamic["interaction_dynamic_id"]
        == "interaction-dynamic-bank-terms"
    )
    missing_dynamic = deepcopy(original_dynamic)
    missing_dynamic["interaction_dynamic_id"] = (
        "interaction-dynamic-bank-terms-parallel"
    )
    dynamics.append(missing_dynamic)

    candidate = _load_example("story-scenes.reviewed.json")
    occupied_scene_index = next(
        index
        for index, scene in enumerate(candidate["scenes"])
        if original_dynamic["interaction_dynamic_id"]
        in scene["interaction_guidance"]["completed_dynamic_ids"]
    )
    occupied_scene = candidate["scenes"][occupied_scene_index]
    occupied_scene["interaction_guidance"]["source_dynamic_ids"].append(
        missing_dynamic["interaction_dynamic_id"]
    )
    final_source_beat_id = missing_dynamic["source_beat_ids"][-1]
    duplicated_function = "immediate_result"
    final_source_beat = next(
        beat
        for beat in context.shared_data["story_beats"]["beats"]
        if beat["beat_id"] == final_source_beat_id
    )
    final_source_beat["scene_functions"].append(duplicated_function)
    occupied_scene["beat_realizations"][-1]["scene_functions"].append(
        duplicated_function
    )
    split_scene = deepcopy(occupied_scene)
    split_scene["scene_id"] = "scene-bank-offer-followup"
    split_scene["included_beat_ids"] = [final_source_beat_id]
    split_scene["beat_realizations"] = [
        {
            "beat_id": final_source_beat_id,
            "scene_functions": [duplicated_function],
        }
    ]
    split_scene["interaction_guidance"] = {
        "interaction_mode": "none",
        "source_dynamic_ids": [],
        "completed_dynamic_ids": [],
        "reason": "The structural split exists but is not yet assigned.",
        "psychological_pressures": [],
        "conversation_onset": None,
        "exposure_boundary": deepcopy(
            occupied_scene["interaction_guidance"]["exposure_boundary"]
        ),
        "observable_nonverbal_behavior": [],
        "intended_change": None,
    }
    candidate["scenes"].insert(
        occupied_scene_index + 1,
        split_scene,
    )
    issues = [
        {
            "code": "duplicate_scene_function_realization",
            "path": "scenes",
            "message": "a beat scene function is realized more than once",
            "entity_id": final_source_beat_id,
            "severity": "error",
        },
        {
            "code": "interaction_change_not_realized",
            "path": "scenes",
            "message": "one assigned scene must realize the intended change",
            "entity_id": missing_dynamic["interaction_dynamic_id"],
            "dynamic_id": missing_dynamic["interaction_dynamic_id"],
            "related_scene_ids": [
                occupied_scene["scene_id"],
                split_scene["scene_id"],
            ],
            "severity": "error",
        },
    ]

    plan = _scene_patch_repair_plan(context, candidate, issues)

    assert plan["missing_dynamic_completions"][0][
        "later_available_completion_scene_ids"
    ] == [split_scene["scene_id"]]
    assert plan["missing_dynamic_completions"][0][
        "required_intended_change"
    ] == missing_dynamic["intended_change"]
    assert plan["duplicate_scene_functions"] == [
        {
            "beat_id": final_source_beat_id,
            "scene_function": duplicated_function,
            "scene_ids": [
                occupied_scene["scene_id"],
                split_scene["scene_id"],
            ],
            "required_occurrence_count": 1,
        }
    ]
    authoritative = _scene_patch_authoritative_context(
        context,
        candidate,
        issues,
    )
    assert {
        dynamic["interaction_dynamic_id"]
        for dynamic in authoritative["dynamics"]
    } >= {
        original_dynamic["interaction_dynamic_id"],
        missing_dynamic["interaction_dynamic_id"],
    }
    normalized = deepcopy(candidate)
    _normalize_scene_contract_drift(
        beats=context.shared_data["story_beats"],
        dynamics=context.shared_data["character_interaction_dynamics"],
        scenes=normalized,
    )
    normalized_occupied = next(
        scene
        for scene in normalized["scenes"]
        if scene["scene_id"] == occupied_scene["scene_id"]
    )
    normalized_split = next(
        scene
        for scene in normalized["scenes"]
        if scene["scene_id"] == split_scene["scene_id"]
    )
    assert duplicated_function not in normalized_occupied[
        "beat_realizations"
    ][-1]["scene_functions"]
    assert normalized_split["beat_realizations"][0][
        "scene_functions"
    ] == [duplicated_function]

    step = AssembleStoryScenesStep()
    step._failed_candidate = candidate
    step._failed_candidate_context = context
    step._failed_candidate_reason = "partial split remains invalid"
    step._failed_issue_payloads = issues
    provider = MockTextGenerationProvider(
        [RuntimeError("stop after inspecting focused patch prompt")]
    )
    context.text_generation_provider = provider

    with pytest.raises(
        RuntimeError,
        match="stop after inspecting focused patch prompt",
    ):
        step.run_with_prompt_revision(
            context,
            step._failed_candidate_reason,
        )

    retry_prompt = provider.requests[0].prompt
    assert "DETERMINISTIC REPAIR TARGETS" in retry_prompt
    assert '"interaction_mode": "none"' in retry_prompt
    assert "changing IDs alone is ineffective" in retry_prompt
    assert '"required_occurrence_count": 1' in retry_prompt
    assert "Do not return an unchanged replacement" in retry_prompt


def test_scene_patch_failure_reason_reaches_the_next_patch_prompt(
    make_context,
) -> None:
    context, _trace = make_context("scene-patch-failure-history")
    context.shared_data.update(
        {
            "story_beats": _load_example("story-beats.reviewed.json"),
            "story_plot": _load_example("story-plot.reviewed.json"),
            "story_causal_debts": _load_example("story-causal-debts.json"),
            "story_design": _load_example("story-design.json"),
            "character_interaction_dynamics": _load_example(
                "character-interaction-dynamics.json"
            ),
            "character_profiles": _load_example("character-profiles.json"),
        }
    )
    valid = _load_example("story-scenes.reviewed.json")
    invalid = json.loads(json.dumps(valid))
    invalid_scene = next(
        scene
        for scene in invalid["scenes"]
        if scene["interaction_guidance"]["interaction_mode"] != "none"
    )
    invalid_scene["interaction_guidance"]["source_dynamic_ids"] = [
        "interaction-dynamic-unknown"
    ]
    valid_replacement = next(
        scene
        for scene in valid["scenes"]
        if scene["scene_id"] == invalid_scene["scene_id"]
    )
    provider = MockTextGenerationProvider(
        [
            invalid,
            {
                "scene_patches": [
                    {
                        "scene_id": "scene-not-present",
                        "scene": valid_replacement,
                    }
                ]
            },
            {
                "scene_patches": [
                    {
                        "scene_id": invalid_scene["scene_id"],
                        "scene": valid_replacement,
                    }
                ]
            },
        ]
    )
    context.text_generation_provider = provider

    output = StepExecutionEngine([AssembleStoryScenesStep()]).run(context)

    assert output["story_scenes_draft"] == valid
    assert "Scene repair references unknown scene: scene-not-present" in (
        provider.requests[2].prompt
    )
    assert "AUTHORITATIVE CONTEXT FOR AFFECTED DYNAMICS AND BEATS" in (
        provider.requests[1].prompt
    )


def test_scene_patch_rejects_an_existing_but_unrelated_scene() -> None:
    candidate = _load_example("story-scenes.reviewed.json")
    patch_scene = candidate["scenes"][1]

    with pytest.raises(ValueError, match="unrelated scene"):
        _apply_scene_replacement_patches(
            candidate,
            [
                {
                    "scene_id": patch_scene["scene_id"],
                    "scene": patch_scene,
                }
            ],
            allowed_scene_ids={candidate["scenes"][0]["scene_id"]},
        )


def test_scene_patch_failure_history_is_persisted_for_resume(
    make_context,
) -> None:
    context, _trace = make_context("scene-patch-resume-history")
    context.shared_data.update(
        {
            "story_beats": _load_example("story-beats.reviewed.json"),
            "story_plot": _load_example("story-plot.reviewed.json"),
            "story_causal_debts": _load_example("story-causal-debts.json"),
            "story_design": _load_example("story-design.json"),
            "character_interaction_dynamics": _load_example(
                "character-interaction-dynamics.json"
            ),
            "character_profiles": _load_example("character-profiles.json"),
        }
    )
    valid = _load_example("story-scenes.reviewed.json")
    invalid = json.loads(json.dumps(valid))
    invalid_guidance = next(
        scene["interaction_guidance"]
        for scene in invalid["scenes"]
        if scene["interaction_guidance"]["interaction_mode"] != "none"
    )
    invalid_guidance["source_dynamic_ids"] = [
        "interaction-dynamic-unknown"
    ]
    first_step = AssembleStoryScenesStep()
    context.text_generation_provider = MockTextGenerationProvider([invalid])
    with pytest.raises(ValueError):
        first_step.run(context)

    context.text_generation_provider = MockTextGenerationProvider(
        [
            {
                "scene_patches": [
                    {
                        "scene_id": "scene-not-present",
                        "scene": valid["scenes"][0],
                    }
                ]
            }
        ]
    )
    with pytest.raises(
        ValueError,
        match="references unknown scene",
    ):
        first_step.run_with_prompt_revision(
            context,
            "repair the invalid dynamic",
        )

    resumed_step = AssembleStoryScenesStep()
    provider = MockTextGenerationProvider([valid])
    context.text_generation_provider = provider
    result = resumed_step.run(context)

    assert result.output["story_scenes_draft"] == valid
    assert "Scene repair references unknown scene: scene-not-present" in (
        provider.requests[0].prompt
    )


def test_scene_schema_only_failure_is_retained_for_local_patch(
    make_context,
) -> None:
    context, _trace = make_context("scene-schema-local-patch")
    context.shared_data.update(
        {
            "story_beats": _load_example("story-beats.reviewed.json"),
            "story_plot": _load_example("story-plot.reviewed.json"),
            "story_causal_debts": _load_example("story-causal-debts.json"),
            "story_design": _load_example("story-design.json"),
            "character_interaction_dynamics": _load_example(
                "character-interaction-dynamics.json"
            ),
            "character_profiles": _load_example("character-profiles.json"),
        }
    )
    valid = _load_example("story-scenes.reviewed.json")
    invalid = json.loads(json.dumps(valid))
    invalid_scene = next(
        scene
        for scene in invalid["scenes"]
        if scene["interaction_guidance"]["source_dynamic_ids"]
    )
    invalid_scene["interaction_guidance"]["source_dynamic_ids"].append(
        invalid_scene["interaction_guidance"]["source_dynamic_ids"][0]
    )
    valid_replacement = next(
        scene
        for scene in valid["scenes"]
        if scene["scene_id"] == invalid_scene["scene_id"]
    )
    provider = MockTextGenerationProvider(
        [
            invalid,
            {
                "scene_patches": [
                    {
                        "scene_id": invalid_scene["scene_id"],
                        "scene": valid_replacement,
                    }
                ]
            },
        ]
    )
    context.text_generation_provider = provider

    output = StepExecutionEngine([AssembleStoryScenesStep()]).run(context)

    assert output["story_scenes_draft"] == valid
    assert "scene_schema_violation" in provider.requests[1].prompt
    assert "PREVIOUS COMPLETE SCENE CANDIDATE" in provider.requests[1].prompt


def test_scene_rejected_candidate_requires_matching_content_hash_and_schema(
    make_context,
) -> None:
    context, _trace = make_context("scene-rejected-integrity")
    context.shared_data.update(
        {
            "story_beats": _load_example("story-beats.reviewed.json"),
            "story_plot": _load_example("story-plot.reviewed.json"),
            "story_causal_debts": _load_example("story-causal-debts.json"),
            "story_design": _load_example("story-design.json"),
            "character_interaction_dynamics": _load_example(
                "character-interaction-dynamics.json"
            ),
            "character_profiles": _load_example("character-profiles.json"),
        }
    )
    valid = _load_example("story-scenes.reviewed.json")
    invalid = json.loads(json.dumps(valid))
    invalid_guidance = next(
        scene["interaction_guidance"]
        for scene in invalid["scenes"]
        if scene["interaction_guidance"]["interaction_mode"] != "none"
    )
    invalid_guidance["source_dynamic_ids"] = [
        "interaction-dynamic-stale"
    ]
    step = AssembleStoryScenesStep()
    context.text_generation_provider = MockTextGenerationProvider([invalid])
    with pytest.raises(ValueError):
        step.run(context)

    candidate_path = (
        Path(context.artifacts_dir) / "story-scenes.draft.rejected.json"
    )
    metadata_path = (
        Path(context.artifacts_dir)
        / "story-scenes.draft.rejected.validation.json"
    )
    malformed = {"plot_id": valid["plot_id"], "scenes": "not-an-array"}
    candidate_path.write_text(
        json.dumps(malformed),
        encoding="utf-8",
    )
    metadata = json.loads(metadata_path.read_text(encoding="utf-8"))
    metadata["candidate_fingerprint"] = step._candidate_fingerprint(
        malformed
    )
    metadata_path.write_text(json.dumps(metadata), encoding="utf-8")
    provider = MockTextGenerationProvider([valid])
    context.text_generation_provider = provider

    result = step.run(context)

    assert result.output["story_scenes_draft"] == valid
    assert "PREVIOUS COMPLETE SCENE CANDIDATE" not in provider.requests[0].prompt


def test_scene_coverage_ledger_separates_participant_repairs(
    make_context,
) -> None:
    context, _trace = make_context("scene-ledger-participants")
    context.shared_data.update(
        {
            "story_beats": _load_example("story-beats.reviewed.json"),
            "character_interaction_dynamics": _load_example(
                "character-interaction-dynamics.json"
            ),
        }
    )
    scenes = _load_example("story-scenes.reviewed.json")
    initial = _scene_interaction_coverage_ledger(context, scenes)
    dynamic_id, row = next(
        (dynamic["dynamic_id"], row)
        for dynamic in initial["dynamics"]
        for row in dynamic["source_beat_coverage"]
        if row["eligible_scene_ids"] and row["required_character_ids"]
    )
    scene_id = row["eligible_scene_ids"][0]
    missing_character_id = row["required_character_ids"][0]
    scene = next(
        scene for scene in scenes["scenes"] if scene["scene_id"] == scene_id
    )
    scene["participating_character_ids"].remove(missing_character_id)

    repaired = _scene_interaction_coverage_ledger(context, scenes)
    repaired_row = next(
        candidate_row
        for dynamic in repaired["dynamics"]
        for candidate_row in dynamic["source_beat_coverage"]
        if dynamic["dynamic_id"] == dynamic_id
        and candidate_row["source_beat_id"] == row["source_beat_id"]
    )

    assert scene_id not in repaired_row["eligible_scene_ids"]
    assert {
        "scene_id": scene_id,
        "missing_character_ids": [missing_character_id],
    } in repaired_row["scene_candidates_requiring_participants"]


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


def test_plot_review_restores_thread_membership_declared_by_beat(
    make_context,
) -> None:
    context, _trace = make_context("plot-thread-membership")
    context.shared_data["story_beats"] = _load_example("story-beats.reviewed.json")
    context.shared_data["story_requirements"] = _load_example(
        "story-requirements.json"
    )
    plot = _load_example("story-plot.reviewed.json")
    thread, undeclared_beat_id = next(
        (thread, beat["beat_id"])
        for thread in plot["plot_threads"]
        for beat in context.shared_data["story_beats"]["beats"]
        if thread["thread_id"] not in beat["affected_plot_thread_ids"]
    )
    thread["beat_ids"].append(undeclared_beat_id)

    ReviewStoryPlotStep()._validate_review(context, plot, {})

    assert undeclared_beat_id not in thread["beat_ids"]


def test_plot_generation_normalizes_memberships_before_full_schema(
    make_context,
) -> None:
    context, _trace = make_context("plot-normalize-before-schema")
    context.shared_data.update(
        {
            "story_requirements": _load_example(
                "story-requirements.json"
            ),
            "story_beats": _load_example("story-beats.reviewed.json"),
            "character_profiles": _load_example(
                "character-profiles.json"
            ),
        }
    )
    plot = _load_example("story-plot.reviewed.json")
    plot["main_beat_ids"].append(plot["main_beat_ids"][-1])
    plot["plot_threads"][0]["beat_ids"].append(
        plot["plot_threads"][0]["beat_ids"][-1]
    )
    context.text_generation_provider = MockTextGenerationProvider([plot])

    result = BuildStoryPlotStep().run(context)

    normalized = result.output["story_plot_draft"]
    assert len(normalized["main_beat_ids"]) == len(
        set(normalized["main_beat_ids"])
    )
    assert len(normalized["plot_threads"][0]["beat_ids"]) == len(
        set(normalized["plot_threads"][0]["beat_ids"])
    )


def test_plot_review_normalizes_memberships_before_full_schema(
    make_context,
) -> None:
    context, _trace = make_context("plot-review-normalize-before-schema")
    plot = _load_example("story-plot.reviewed.json")
    context.shared_data.update(
        {
            "story_requirements": _load_example(
                "story-requirements.json"
            ),
            "story_beats": _load_example("story-beats.reviewed.json"),
            "story_plot_draft": _load_example(
                "story-plot.reviewed.json"
            ),
            "character_profiles": _load_example(
                "character-profiles.json"
            ),
        }
    )
    plot["main_beat_ids"].append(plot["main_beat_ids"][-1])
    plot["plot_threads"][0]["beat_ids"].append(
        plot["plot_threads"][0]["beat_ids"][-1]
    )
    context.text_generation_provider = MockTextGenerationProvider(
        [
            {
                "story_plot_review": {
                    "passed": True,
                    "summary": "All plot issues were corrected.",
                    "findings": [],
                },
                "story_plot": plot,
            }
        ]
    )

    result = ReviewStoryPlotStep().run(context)

    normalized = result.output["story_plot"]
    assert len(normalized["main_beat_ids"]) == len(
        set(normalized["main_beat_ids"])
    )
    assert len(normalized["plot_threads"][0]["beat_ids"]) == len(
        set(normalized["plot_threads"][0]["beat_ids"])
    )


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
                "supporting_beats_by_gap": _mock_supporting_beats_by_gap(
                    _load_example("story-beats.reviewed.json"),
                    _load_example("story-causal-gaps.json"),
                ),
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


def test_requirement_realization_inserts_missing_major_beat() -> None:
    complete = _load_example("story-beats.reviewed.json")
    major = {
        **complete,
        "beats": [
            beat
            for beat in complete["beats"]
            if beat["beat_level"] == "major"
        ],
    }
    requirement = {
        "requirement_id": "req-basement-move",
        "category": "required_event",
        "obligation": "must",
        "statement": "Move into a basement office after the factory.",
    }
    content = {
        key: value
        for key, value in major["beats"][0].items()
        if key
        not in {
            "beat_id",
            "beat_level",
            "parent_major_beat_id",
            "source_gap_ids",
        }
    }
    content["goal"] = "Move into a one-floor basement office."
    content["requirement_ids"] = []

    realized = apply_requirement_realizations(
        major_beats=major,
        requirements=[requirement],
        realizations={
            "req-basement-move": {
                "status": "repaired",
                "evidence_beat_ids": [],
                "explanation": "The move was absent.",
                "insertion_after_major_beat_id": major["beats"][0][
                    "beat_id"
                ],
                "repair_major_beat": content,
            }
        },
    )

    inserted = realized["beats"][1]
    assert inserted["beat_id"] == "beat-requirement-req-basement-move"
    assert inserted["beat_level"] == "major"
    assert inserted["source_gap_ids"] == []
    assert inserted["requirement_ids"] == ["req-basement-move"]


@pytest.mark.parametrize(
    "entrypoint",
    ("run", "run_with_prompt_revision", "run_fallback"),
)
def test_requirement_realization_entrypoints_keep_partial_response_contract(
    make_context,
    entrypoint,
) -> None:
    context, _trace = make_context(
        f"requirement-realization-{entrypoint}"
    )
    requirements_artifact = _load_example("story-requirements.json")
    major = _major_only_story_beats()
    context.shared_data.update(
        {
            "story_requirements": requirements_artifact,
            "story_major_beats": major,
            "character_profiles": _load_example(
                "character-profiles.json"
            ),
        }
    )
    evidence_beat_id = major["beats"][0]["beat_id"]
    assessments = {
        requirement["requirement_id"]: {
            "status": "already_realized",
            "evidence_beat_ids": [evidence_beat_id],
            "explanation": "The reviewed major beat already realizes it.",
            "insertion_after_major_beat_id": None,
            "repair_major_beat": None,
        }
        for requirement in _hard_beat_requirements(
            requirements_artifact
        )
    }
    provider = MockTextGenerationProvider(
        [{"requirement_realizations": assessments}]
    )
    context.text_generation_provider = provider
    step = RealizeStoryRequirementsStep()

    if entrypoint == "run":
        result = step.run(context)
    else:
        result = getattr(step, entrypoint)(
            context,
            "previous requirement validation failure",
        )

    assert result.output["story_major_beats"] == major
    assert len(provider.requests) == 1
    if entrypoint != "run":
        assert (
            "Correct this exact failure in requirement_realizations"
            in provider.requests[0].prompt
        )


def test_plot_memberships_are_rebuilt_from_beat_declarations() -> None:
    beats = {
        "beats": [
            {
                "beat_id": "beat-a",
                "affected_plot_thread_ids": ["thread-a"],
            },
            {
                "beat_id": "beat-b",
                "affected_plot_thread_ids": ["thread-b"],
            },
        ]
    }
    plot = {
        "main_beat_ids": ["beat-wrong"],
        "plot_threads": [
            {
                "thread_id": "thread-a",
                "beat_ids": ["beat-b"],
            },
            {
                "thread_id": "thread-b",
                "beat_ids": ["beat-a"],
            },
            {
                "thread_id": "thread-inferred",
                "beat_ids": ["beat-a"],
            },
        ],
    }

    restore_plot_beat_memberships(plot=plot, beats=beats)

    assert plot["main_beat_ids"] == ["beat-a", "beat-b"]
    assert [
        (thread["thread_id"], thread["beat_ids"])
        for thread in plot["plot_threads"]
    ] == [
        ("thread-a", ["beat-a"]),
        ("thread-b", ["beat-b"]),
    ]


def test_plot_membership_restore_is_transactional_when_thread_is_missing() -> None:
    beats = {
        "beats": [
            {
                "beat_id": "beat-a",
                "affected_plot_thread_ids": ["thread-required"],
            }
        ]
    }
    plot = {
        "main_beat_ids": ["beat-wrong"],
        "plot_threads": [
            {
                "thread_id": "thread-unknown",
                "beat_ids": ["beat-a"],
            }
        ],
    }
    original = deepcopy(plot)

    with pytest.raises(
        ValueError,
        match="missing declared thread definitions",
    ):
        restore_plot_beat_memberships(plot=plot, beats=beats)

    assert plot == original


def test_plot_review_fails_fast_for_upstream_requirement_gap() -> None:
    step = ReviewStoryPlotStep()
    report = {
        "findings": [
            {
                "code": "upstream_requirement_gap",
                "message": "A required move has no supporting beat.",
            }
        ]
    }

    error = step._unresolved_review_error(
        report=report,
        detail="requirement gap",
    )

    assert isinstance(error, UpstreamStoryRequirementError)
    assert step.retry_phase_for_error(error) == "none"
    assert "step-02b0-realize-story-requirements" in str(error)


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


def test_interpolation_validates_partial_response_before_assembly(
    make_context,
) -> None:
    context, _trace = make_context("interpolation-partial-schema")
    _populate_supporting_beat_context(context)
    context.text_generation_provider = MockTextGenerationProvider(
        [
            {
                "supporting_beats_by_gap": "not-an-object",
                "unexpected": True,
            }
        ]
    )

    with pytest.raises(ValueError) as exc_info:
        InterpolateStoryBeatsStep().run(context)

    message = str(exc_info.value)
    assert "supporting_beats_by_gap schema validation failed" in message
    assert "not of type 'object'" in message
    assert "Additional properties are not allowed" in message


def test_interpolation_validates_complete_artifact_before_semantics(
    make_context,
    monkeypatch,
) -> None:
    context, _trace = make_context("interpolation-complete-schema")
    complete, gaps, _major = _populate_supporting_beat_context(context)
    groups = _mock_supporting_beats_by_gap(complete, gaps)
    context.text_generation_provider = MockTextGenerationProvider(
        [{"supporting_beats_by_gap": groups}]
    )
    monkeypatch.setattr(
        "pipeline.beat_first_steps.assemble_interpolated_story_beats",
        lambda **_kwargs: {
            "requirements_title": 7,
            "beats": "not-an-array",
            "unexpected": True,
        },
    )

    with pytest.raises(ValueError) as exc_info:
        InterpolateStoryBeatsStep().run(context)

    message = str(exc_info.value)
    assert "story-beats.draft.json schema validation failed" in message
    assert "requirements_title" in message
    assert "beats" in message
    assert "unexpected" in message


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


def test_beat_review_schema_excludes_complete_story_beats() -> None:
    gaps = _load_example("story-causal-gaps.json")
    schema = _review_supporting_beats_response_schema(gaps)

    assert set(schema["required"]) == {
        "story_beat_review",
        "supporting_beats_by_gap",
    }
    assert "story_beats" not in schema["properties"]


def test_supporting_beat_review_validates_partial_response_before_assembly(
    make_context,
) -> None:
    context, _trace = make_context("beat-review-partial-schema")
    _populate_supporting_beat_context(context)
    context.text_generation_provider = MockTextGenerationProvider(
        [
            {
                "story_beat_review": {"passed": "yes"},
                "supporting_beats_by_gap": "not-an-object",
                "unexpected": True,
            }
        ]
    )

    with pytest.raises(ValueError) as exc_info:
        ReviewStoryBeatsStep().run(context)

    message = str(exc_info.value)
    assert "supporting_beat_review schema validation failed" in message
    assert "story_beat_review" in message
    assert "supporting_beats_by_gap" in message
    assert "Additional properties are not allowed" in message


def test_supporting_beat_review_validates_complete_response_before_semantics(
    make_context,
    monkeypatch,
) -> None:
    context, _trace = make_context("beat-review-complete-schema")
    complete, gaps, _major = _populate_supporting_beat_context(context)
    groups = _mock_supporting_beats_by_gap(complete, gaps)
    context.text_generation_provider = MockTextGenerationProvider(
        [
            {
                "story_beat_review": {
                    "passed": True,
                    "summary": "reviewed",
                    "findings": [],
                },
                "supporting_beats_by_gap": groups,
            }
        ]
    )
    monkeypatch.setattr(
        "pipeline.beat_first_steps.assemble_interpolated_story_beats",
        lambda **_kwargs: {
            "requirements_title": 7,
            "beats": "not-an-array",
            "unexpected": True,
        },
    )

    with pytest.raises(ValueError) as exc_info:
        ReviewStoryBeatsStep().run(context)

    message = str(exc_info.value)
    assert "story_beat_review schema validation failed" in message
    assert "requirements_title" in message
    assert "beats" in message
    assert "unexpected" in message


def test_beat_review_prompt_treats_major_beats_as_read_only(
    make_context,
) -> None:
    context, _trace = make_context("supporting-beat-review-prompt")
    complete = _load_example("story-beats.reviewed.json")
    context.shared_data["story_requirements"] = _load_example(
        "story-requirements.json"
    )
    context.shared_data["story_major_beats"] = {
        **complete,
        "beats": [
            beat
            for beat in complete["beats"]
            if beat["beat_level"] == "major"
        ],
    }
    context.shared_data["story_causal_gaps"] = _load_example(
        "story-causal-gaps.json"
    )
    context.shared_data["story_beats_draft"] = complete
    context.shared_data["character_profiles"] = _load_example(
        "character-profiles.json"
    )

    prompt = ReviewStoryBeatsStep()._build_prompt(context)

    assert "Audit and revise only the draft supporting beats" in prompt
    assert "never return or revise a major beat" in prompt
    assert "Set passed=true when the returned supporting beats" in prompt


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
    context.shared_data["character_interaction_dynamics"] = _load_example(
        "character-interaction-dynamics.json"
    )
    context.shared_data["story_beats"] = _load_example(
        "story-beats.reviewed.json"
    )
    context.shared_data["story_plot"] = _load_example(
        "story-plot.reviewed.json"
    )
    context.shared_data["story_design"] = _load_example(
        "story-design.json"
    )

    prompt = ReviewStoryScenesStep()._build_prompt(context)

    assert "Apply every blocking correction" in prompt
    assert "Set passed=true when the returned revised scenes" in prompt
    assert "Preserve and correct interaction_guidance" in prompt
    assert "source beats realized in that scene" in prompt
    assert "all dynamic participants must be present" not in prompt


def test_scene_review_retries_with_candidate_all_issues_and_timeout(
    make_context,
) -> None:
    context, _trace = make_context("scene-review-retry")
    context.config.text_generation.step_timeout_seconds[
        "step-02h-review-story-scenes"
    ] = 600
    valid = _load_example("story-scenes.reviewed.json")
    invalid = json.loads(json.dumps(valid))
    guidance = next(
        scene["interaction_guidance"]
        for scene in invalid["scenes"]
        if scene["interaction_guidance"]["interaction_mode"] != "none"
    )
    guidance["source_dynamic_ids"] = ["interaction-dynamic-unknown"]
    context.shared_data.update(
        {
            "story_beats": _load_example("story-beats.reviewed.json"),
            "story_plot": _load_example("story-plot.reviewed.json"),
            "story_causal_debts": _load_example(
                "story-causal-debts.json"
            ),
            "story_design": _load_example("story-design.json"),
            "character_interaction_dynamics": _load_example(
                "character-interaction-dynamics.json"
            ),
            "story_scenes_draft": valid,
            "character_profiles": _load_example(
                "character-profiles.json"
            ),
        }
    )
    report = {
        "passed": True,
        "summary": "reviewed",
        "findings": [],
        "warnings": [],
    }
    provider = MockTextGenerationProvider(
        [
            {"story_scene_review": report, "story_scenes": invalid},
            {"story_scene_review": report, "story_scenes": valid},
        ]
    )
    context.text_generation_provider = provider

    output = StepExecutionEngine([ReviewStoryScenesStep()]).run(context)

    assert output["story_scenes"] == valid
    assert len(provider.requests) == 2
    assert {request.timeout_seconds for request in provider.requests} == {600}
    retry_prompt = provider.requests[1].prompt
    assert "PREVIOUS REVIEW CANDIDATE" in retry_prompt
    assert "unknown_interaction_dynamic" in retry_prompt
    assert "unassigned_interaction_dynamic" in retry_prompt
    assert "completed_dynamic_not_in_source_dynamics" in retry_prompt


def test_scene_review_keeps_schema_only_candidate_for_retry(
    make_context,
) -> None:
    context, _trace = make_context("scene-review-schema-retry")
    valid = _load_example("story-scenes.reviewed.json")
    invalid = json.loads(json.dumps(valid))
    guidance = next(
        scene["interaction_guidance"]
        for scene in invalid["scenes"]
        if scene["interaction_guidance"]["source_dynamic_ids"]
    )
    guidance["source_dynamic_ids"].append(
        guidance["source_dynamic_ids"][0]
    )
    context.shared_data.update(
        {
            "story_beats": _load_example("story-beats.reviewed.json"),
            "story_plot": _load_example("story-plot.reviewed.json"),
            "story_causal_debts": _load_example(
                "story-causal-debts.json"
            ),
            "story_design": _load_example("story-design.json"),
            "character_interaction_dynamics": _load_example(
                "character-interaction-dynamics.json"
            ),
            "story_scenes_draft": valid,
            "character_profiles": _load_example(
                "character-profiles.json"
            ),
        }
    )
    report = {
        "passed": True,
        "summary": "reviewed",
        "findings": [],
        "warnings": [],
    }
    provider = MockTextGenerationProvider(
        [
            {"story_scene_review": report, "story_scenes": invalid},
            {"story_scene_review": report, "story_scenes": valid},
        ]
    )
    context.text_generation_provider = provider

    output = StepExecutionEngine([ReviewStoryScenesStep()]).run(context)

    assert output["story_scenes"] == valid
    retry_prompt = provider.requests[1].prompt
    assert "schema validation failed" in retry_prompt
    assert "PREVIOUS REVIEW CANDIDATE" in retry_prompt


def test_scene_review_reports_every_unknown_target(make_context) -> None:
    context, _trace = make_context("scene-review-targets")
    valid = _load_example("story-scenes.reviewed.json")
    context.shared_data.update(
        {
            "story_beats": _load_example("story-beats.reviewed.json"),
            "story_plot": _load_example("story-plot.reviewed.json"),
            "story_design": _load_example("story-design.json"),
            "character_interaction_dynamics": _load_example(
                "character-interaction-dynamics.json"
            ),
            "story_scenes_draft": valid,
        }
    )
    report = {
        "passed": True,
        "summary": "reviewed",
        "findings": [
            {
                "target_scene_ids": ["scene-unknown-finding"],
            }
        ],
        "warnings": [
            {
                "scene_ids": ["scene-unknown-warning"],
            }
        ],
    }

    with pytest.raises(ValueError) as caught:
        ReviewStoryScenesStep()._validate_review(
            context,
            valid,
            report,
        )

    message = str(caught.value)
    assert "scene-unknown-finding" in message
    assert "scene-unknown-warning" in message


def test_chapter_assembly_validates_semantics_and_retries_with_timeout(
    make_context,
) -> None:
    context, _trace = make_context("chapter-assembly-retry")
    context.config.text_generation.step_timeout_seconds[
        "step-02i-assemble-story-chapters"
    ] = 300
    valid = _load_example("story-chapters.reviewed.json")
    invalid = json.loads(json.dumps(valid))
    invalid["chapters"][-1]["included_scene_ids"].pop()
    context.shared_data.update(
        {
            "story_requirements": _load_example(
                "story-requirements.json"
            ),
            "story_plot": _load_example("story-plot.reviewed.json"),
            "story_design": _load_example("story-design.json"),
            "story_scenes": _load_example("story-scenes.reviewed.json"),
            "character_profiles": _load_example(
                "character-profiles.json"
            ),
        }
    )
    provider = MockTextGenerationProvider([invalid, valid])
    context.text_generation_provider = provider

    output = StepExecutionEngine([AssembleStoryChaptersStep()]).run(context)

    assert output["story_chapters_draft"] == valid
    assert len(provider.requests) == 2
    assert {request.timeout_seconds for request in provider.requests} == {300}
    assert "unassigned_scene" in provider.requests[1].prompt


def test_chapter_review_retries_with_candidate_and_validation_inputs(
    make_context,
) -> None:
    context, _trace = make_context("chapter-review-retry")
    context.config.text_generation.step_timeout_seconds[
        "step-02j-review-story-chapters"
    ] = 300
    valid = _load_example("story-chapters.reviewed.json")
    invalid = json.loads(json.dumps(valid))
    invalid["chapters"][0]["included_scene_ids"].append(
        invalid["chapters"][1]["included_scene_ids"][0]
    )
    context.shared_data.update(
        {
            "story_plot": _load_example("story-plot.reviewed.json"),
            "story_design": _load_example("story-design.json"),
            "story_scenes": _load_example("story-scenes.reviewed.json"),
            "story_chapters_draft": valid,
        }
    )
    report = {
        "passed": True,
        "summary": "reviewed",
        "findings": [],
    }
    provider = MockTextGenerationProvider(
        [
            {"story_chapter_review": report, "story_chapters": invalid},
            {"story_chapter_review": report, "story_chapters": valid},
        ]
    )
    context.text_generation_provider = provider

    output = StepExecutionEngine([ReviewStoryChaptersStep()]).run(context)

    assert output["story_chapters"] == valid
    assert len(provider.requests) == 2
    assert {request.timeout_seconds for request in provider.requests} == {300}
    initial_prompt = provider.requests[0].prompt
    assert "ORDERED REVIEWED SCENE INDEX" in initial_prompt
    assert "STRUCTURE PREFERENCES AND UPPER BOUNDS" in initial_prompt
    retry_prompt = provider.requests[1].prompt
    assert "PREVIOUS REVIEW CANDIDATE" in retry_prompt
    assert "duplicate_scene_assignment" in retry_prompt


def test_chapter_review_keeps_schema_only_candidate_for_retry(
    make_context,
) -> None:
    context, _trace = make_context("chapter-review-schema-retry")
    valid = _load_example("story-chapters.reviewed.json")
    invalid = json.loads(json.dumps(valid))
    invalid["chapters"][0]["included_scene_ids"].append(
        invalid["chapters"][0]["included_scene_ids"][0]
    )
    context.shared_data.update(
        {
            "story_plot": _load_example("story-plot.reviewed.json"),
            "story_design": _load_example("story-design.json"),
            "story_scenes": _load_example("story-scenes.reviewed.json"),
            "story_chapters_draft": valid,
        }
    )
    report = {
        "passed": True,
        "summary": "reviewed",
        "findings": [],
    }
    provider = MockTextGenerationProvider(
        [
            {"story_chapter_review": report, "story_chapters": invalid},
            {"story_chapter_review": report, "story_chapters": valid},
        ]
    )
    context.text_generation_provider = provider

    output = StepExecutionEngine([ReviewStoryChaptersStep()]).run(context)

    assert output["story_chapters"] == valid
    retry_prompt = provider.requests[1].prompt
    assert "schema validation failed" in retry_prompt
    assert "PREVIOUS REVIEW CANDIDATE" in retry_prompt
