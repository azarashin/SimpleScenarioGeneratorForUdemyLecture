from __future__ import annotations

import json
from copy import deepcopy
from pathlib import Path

import pytest

from pipeline.final_polish import (
    FinalPolishStep,
    FinalPolishResponseError,
    ValidateFinalPolishStateStep,
    _apply_polished_texts,
    _build_polish_prompt,
    _polish_response_schema,
)
from pipeline.prose_metadata_validation import ProseMetadataLeakageError
from pipeline.story_state_snapshot import (
    StoryStateSnapshotMismatch,
    build_story_state_snapshot,
    validate_story_state_unchanged,
)
from pipeline.text_generation import MockTextGenerationProvider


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


def _outline_section(*, channel: str = "mixed") -> dict:
    return {
        "section_no": 1,
        "subsections": [
            {
                "subsection_no": 1,
                "subsection_title": "Threshold",
                "psychological_focus": {
                    "source_dynamic_ids": ["dynamic-threshold"],
                    "active_character_ids": ["c001"],
                    "expression_channel": channel,
                    "conversation_onset": None,
                    "surface_conflict": "Whether to enter.",
                    "underlying_conflict": "Fear of losing control.",
                    "protected_self_images": [],
                    "active_misreadings": [],
                    "unspoken_material": [
                        {
                            "character_id": "c001",
                            "statement": "I am afraid to enter.",
                        }
                    ],
                    "intended_change": None,
                },
            }
        ],
    }


def _profiles() -> list[dict]:
    return [
        {
            "character_id": "c001",
            "name": "Character",
            "speech": {
                "style": "concise",
                "first_person": "I",
                "verbal_tics": [],
            },
        }
    ]


def _section_at(section_no: int) -> dict:
    section = deepcopy(_section())
    section["section_no"] = section_no
    section["section_title"] = f"Section {section_no}"
    for block in section["narrative_blocks"]:
        block["block_id"] = f"{block['block_id']}-{section_no}"
    return section


def _outline_section_at(section_no: int) -> dict:
    section = deepcopy(_outline_section())
    section["section_no"] = section_no
    return section


def _polish_response(
    section: dict,
    *,
    suffix: str,
) -> dict:
    return {
        "polished_texts": {
            block["block_id"]: f"{block['text']} {suffix}"
            for block in section["narrative_blocks"]
        }
    }


def _prepare_polish_context(context, sections: list[dict]) -> None:
    context.shared_data["scenario_sections"] = sections
    context.shared_data["scenario_outline"] = {
        "chapters": [
            {
                "chapter_no": 1,
                "sections": [
                    _outline_section_at(section["section_no"])
                    for section in sections
                ],
            }
        ]
    }
    context.shared_data["character_profiles"] = _profiles()


def _quality_checked_section() -> dict:
    section = _section()
    section["narrative_blocks"][0]["text"] = "n" * 50
    section["narrative_blocks"][1]["text"] = "d" * 50
    section["state_updates"] = {
        "character_locations": [
            {
                "character_id": "c001",
                "location": "Room",
                "location_id": "loc-room",
            }
        ],
        "possessions": [],
        "known_information": [],
        "relationship_changes": [],
        "introduced_entities": [],
        "completed_event_ids": ["phase-1-beat-1"],
        "unresolved_plot_threads": ["What follows?"],
        "resolved_plot_threads": [],
        "state_change_evidence": [
            {
                "state_change_id": "change-question",
                "affected_state_fields": ["unresolved_plot_threads"],
                "description": "The event opens a new question.",
                "evidence_event_ids": ["phase-1-beat-1"],
                "effective_event_id": "phase-1-beat-1",
            }
        ],
    }
    return section


def _quality_checked_outline_section() -> dict:
    section = _outline_section()
    section.update(
        {
            "participating_characters": ["c001"],
            "participant_presence": [
                {
                    "character_id": "c001",
                    "presence_mode": "in_person",
                    "participation_status": "active",
                }
            ],
            "scene_location_id": "loc-room",
            "key_events": [{"event_id": "phase-1-beat-1"}],
        }
    )
    section["subsections"][0]["structural_budget"] = {
        "target_characters": 100,
        "beat_count": 1,
        "scene_count": 1,
        "dialogue_ratio": 0.5,
        "narration_ratio": 0.5,
        "state_changes_required": 1,
        "major_decisions_required": 1,
        "unresolved_elements_required": 1,
    }
    return section


def _prepare_quality_checked_polish_context(context) -> dict:
    section = _quality_checked_section()
    context.config.scenario_body_generation.min_characters = 1
    context.config.scenario_body_generation.max_characters = 1000
    context.config.scenario_body_generation.require_event_mentions = False
    context.shared_data["scenario_sections"] = [section]
    context.shared_data["scenario_outline"] = {
        "chapters": [
            {
                "chapter_no": 1,
                "sections": [_quality_checked_outline_section()],
            }
        ]
    }
    context.shared_data["character_profiles"] = _profiles()
    return section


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
        outline_section=_outline_section(),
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
    assert "PSYCHOLOGICAL FOCUS CONTRACT" in prompt
    assert "Never turn nonverbal pressure into dialogue" in prompt
    assert "dialogue-count target" in prompt


def test_final_polish_routes_format_failure_to_prompt_revision() -> None:
    assert (
        FinalPolishStep().retry_phase_for_error(
            FinalPolishResponseError("block order mismatch")
        )
        == "prompt_revision"
    )


def test_final_polish_rejects_production_note_before_checkpoint_and_repairs_it(
    make_context,
) -> None:
    context, _trace = make_context("final-polish-production-note")
    source = _section()
    source["narrative_blocks"][1]["text"] = (
        "（現場の制約をもとにした創作上の再構成。）"
        "「中へ入ろう」"
    )
    _prepare_polish_context(context, [source])
    clean_texts = {
        block["block_id"]: (
            "「中へ入ろう」"
            if block["block_id"] == "d1"
            else block["text"]
        )
        for block in source["narrative_blocks"]
    }
    context.text_generation_provider = MockTextGenerationProvider(
        [
            {
                "polished_texts": {
                    block["block_id"]: block["text"]
                    for block in source["narrative_blocks"]
                }
            },
            {"polished_texts": clean_texts},
        ]
    )
    step = FinalPolishStep()

    with pytest.raises(
        FinalPolishResponseError,
        match="production_note_leakage",
    ) as failure:
        step.run(context)

    checkpoint = (
        Path(context.artifacts_dir)
        / "final-polish-sections"
        / "chapter-001-section-001.json"
    )
    assert not checkpoint.exists()

    result = step.run_with_prompt_revision(context, str(failure.value))

    assert result.output["scenario_sections"][0]["narrative_blocks"][1][
        "text"
    ] == "「中へ入ろう」"
    assert checkpoint.exists()
    retry_prompt = context.text_generation_provider.requests[1].prompt
    assert "PRODUCTION NOTE CLEANUP CONTRACT" in retry_prompt
    assert "review_report.findings" in retry_prompt
    assert "production_note_leakage" in retry_prompt


def test_final_polish_rejects_interaction_contract_violation(
    make_context,
) -> None:
    context, _trace = make_context("final-polish-interaction")
    context.shared_data["scenario_sections"] = [_section()]
    context.shared_data["scenario_outline"] = {
        "chapters": [
            {
                "chapter_no": 1,
                "sections": [_outline_section(channel="nonverbal")],
            }
        ]
    }
    context.shared_data["character_profiles"] = _profiles()
    context.text_generation_provider = MockTextGenerationProvider(
        [
            {
                "polished_texts": {
                    "n1": "The door opens.",
                    "d1": "Enter.",
                }
            }
        ]
    )

    with pytest.raises(
        FinalPolishResponseError,
        match="nonverbal_focus_contains_dialogue",
    ):
        FinalPolishStep().run(context)


def test_final_polish_rejects_ratio_drift_before_saving_checkpoint(
    make_context,
) -> None:
    context, _trace = make_context("final-polish-ratio-validation")
    section = _prepare_quality_checked_polish_context(context)
    context.text_generation_provider = MockTextGenerationProvider(
        [
            {
                "polished_texts": {
                    section["narrative_blocks"][0]["block_id"]: "n" * 80,
                    section["narrative_blocks"][1]["block_id"]: "d" * 20,
                }
            },
            {
                "polished_texts": {
                    section["narrative_blocks"][0]["block_id"]: "n" * 50,
                    section["narrative_blocks"][1]["block_id"]: "d" * 50,
                }
            },
        ]
    )
    step = FinalPolishStep()

    with pytest.raises(
        FinalPolishResponseError,
        match="dialogue ratio",
    ) as failure:
        step.run(context)

    checkpoint = (
        Path(context.artifacts_dir)
        / "final-polish-sections"
        / "chapter-001-section-001.json"
    )
    assert not checkpoint.exists()

    result = step.run_with_prompt_revision(context, str(failure.value))

    assert result.output["scenario_sections"][0]["narrative_blocks"][
        1
    ]["text"] == "d" * 50
    retry_prompt = context.text_generation_provider.requests[1].prompt
    assert "Preserve the accepted dialogue share" in retry_prompt
    assert "without adding conversational turns" in retry_prompt
    assert checkpoint.exists()


def test_final_polish_fallback_restores_valid_source_on_ratio_drift(
    make_context,
) -> None:
    context, trace = make_context("final-polish-ratio-source-fallback")
    section = _prepare_quality_checked_polish_context(context)
    context.text_generation_provider = MockTextGenerationProvider(
        [
            {
                "polished_texts": {
                    section["narrative_blocks"][0]["block_id"]: "n" * 80,
                    section["narrative_blocks"][1]["block_id"]: "d" * 20,
                }
            }
        ]
    )

    result = FinalPolishStep().run_fallback(
        context,
        (
            "Consistency check failed (2 issue(s)): chapter 1 section 1 "
            "dialogue ratio must be within 0.15 of 0.50, got 0.20; "
            "chapter 1 section 1 narration ratio must be within 0.15 of "
            "0.50, got 0.80"
        ),
    )

    assert result.output["scenario_sections"] == [section]
    assert any(
        event.get("event") == "final_polish_source_text_restored"
        for event in trace.events
    )


def test_final_polish_retry_reuses_successful_sections_and_scopes_feedback(
    make_context,
) -> None:
    context, trace = make_context("final-polish-checkpoint-retry")
    context.config.text_generation.step_timeout_seconds[
        "step-04c-final-polish"
    ] = 300
    sections = [_section_at(index) for index in range(1, 4)]
    _prepare_polish_context(context, sections)
    invalid_second_response = _polish_response(
        sections[1],
        suffix="invalid",
    )
    invalid_second_response["polished_texts"].pop(
        sections[1]["narrative_blocks"][-1]["block_id"]
    )
    provider = MockTextGenerationProvider(
        [
            _polish_response(sections[0], suffix="first"),
            invalid_second_response,
            _polish_response(sections[1], suffix="second"),
            _polish_response(sections[2], suffix="third"),
        ]
    )
    context.text_generation_provider = provider
    step = FinalPolishStep()

    with pytest.raises(FinalPolishResponseError) as failure:
        step.run(context)

    checkpoint_dir = (
        Path(context.artifacts_dir) / "final-polish-sections"
    )
    assert (
        checkpoint_dir / "chapter-001-section-001.json"
    ).exists()
    assert not (
        checkpoint_dir / "chapter-001-section-002.json"
    ).exists()

    result = step.run_with_prompt_revision(
        context,
        str(failure.value),
    )

    assert len(provider.requests) == 4
    assert {request.timeout_seconds for request in provider.requests} == {300}
    assert "PREVIOUS ATTEMPT FAILURE" not in provider.requests[0].prompt
    assert "PREVIOUS ATTEMPT FAILURE" not in provider.requests[1].prompt
    assert "PREVIOUS ATTEMPT FAILURE" in provider.requests[2].prompt
    assert str(failure.value) in provider.requests[2].prompt
    assert "PREVIOUS ATTEMPT FAILURE" not in provider.requests[3].prompt
    assert result.metadata["checkpoint_loaded_count"] == 1
    assert result.metadata["generated_section_count"] == 2
    assert any(
        event.get("event")
        == "final_polish_section_checkpoint_loaded"
        and event.get("unit") == "chapter-001-section-001"
        for event in trace.events
    )


def test_final_polish_input_change_invalidates_only_matching_checkpoint(
    make_context,
) -> None:
    context, trace = make_context("final-polish-checkpoint-input-change")
    sections = [_section_at(1), _section_at(2)]
    _prepare_polish_context(context, sections)
    context.text_generation_provider = MockTextGenerationProvider(
        [
            _polish_response(sections[0], suffix="first"),
            _polish_response(sections[1], suffix="second"),
        ]
    )
    FinalPolishStep().run(context)

    sections[1]["narrative_blocks"][0]["text"] += " changed"
    replacement_provider = MockTextGenerationProvider(
        [_polish_response(sections[1], suffix="replacement")]
    )
    context.text_generation_provider = replacement_provider
    result = FinalPolishStep().run(context)

    assert len(replacement_provider.requests) == 1
    assert result.metadata["checkpoint_loaded_count"] == 1
    assert result.metadata["generated_section_count"] == 1
    assert any(
        event.get("event")
        == "final_polish_section_checkpoint_loaded"
        and event.get("unit") == "chapter-001-section-001"
        for event in trace.events
    )
    assert any(
        event.get("event")
        == "final_polish_section_checkpoint_invalidated"
        and event.get("unit") == "chapter-001-section-002"
        for event in trace.events
    )


def test_final_polish_rejects_broken_checkpoint_and_rewrites_atomically(
    make_context,
) -> None:
    context, trace = make_context("final-polish-broken-checkpoint")
    sections = [_section_at(1), _section_at(2)]
    _prepare_polish_context(context, sections)
    context.text_generation_provider = MockTextGenerationProvider(
        [
            _polish_response(sections[0], suffix="first"),
            _polish_response(sections[1], suffix="second"),
        ]
    )
    FinalPolishStep().run(context)
    checkpoint_dir = (
        Path(context.artifacts_dir) / "final-polish-sections"
    )
    broken_checkpoint = (
        checkpoint_dir / "chapter-001-section-002.json"
    )
    broken_checkpoint.write_text("{broken", encoding="utf-8")

    replacement_provider = MockTextGenerationProvider(
        [_polish_response(sections[1], suffix="replacement")]
    )
    context.text_generation_provider = replacement_provider
    result = FinalPolishStep().run(context)

    assert len(replacement_provider.requests) == 1
    assert result.metadata["checkpoint_loaded_count"] == 1
    assert result.metadata["generated_section_count"] == 1
    assert any(
        event.get("event")
        == "final_polish_section_checkpoint_rejected"
        and event.get("unit") == "chapter-001-section-002"
        for event in trace.events
    )
    repaired = json.loads(broken_checkpoint.read_text(encoding="utf-8"))
    assert set(repaired) == {"fingerprint", "polished_texts"}
    assert not list(checkpoint_dir.glob("*.tmp"))


def test_final_validation_records_nonblocking_interaction_warning(
    make_context,
) -> None:
    context, _trace = make_context("final-polish-warning")
    section = _section()
    section["narrative_blocks"] = [section["narrative_blocks"][0]]
    snapshot = build_story_state_snapshot(
        causal_debt_plan=_plan(),
        scenario_sections=[section],
        causal_debt_queue=_queue(),
    )
    context.shared_data.update(
        {
            "story_state_snapshot": snapshot,
            "story_causal_debts": _plan(),
            "scenario_sections": [section],
            "causal_debt_queue": _queue(),
            "scenario_outline": {
                "chapters": [
                    {
                        "chapter_no": 1,
                        "sections": [_outline_section(channel="mixed")],
                    }
                ]
            },
        }
    )

    result = ValidateFinalPolishStateStep().run(context)
    warnings = result.output["final_polish_state_validation"][
        "interaction_warnings"
    ]

    assert [warning["code"] for warning in warnings] == [
        "expected_dialogue_not_observed"
    ]


def test_final_validation_rejects_production_note_leakage(
    make_context,
) -> None:
    context, _trace = make_context("final-polish-leakage-validation")
    section = _section()
    section["narrative_blocks"][1]["text"] = (
        "This is a fictional reconstruction. Enter."
    )
    snapshot = build_story_state_snapshot(
        causal_debt_plan=_plan(),
        scenario_sections=[section],
        causal_debt_queue=_queue(),
    )
    context.shared_data.update(
        {
            "story_state_snapshot": snapshot,
            "story_causal_debts": _plan(),
            "scenario_sections": [section],
            "causal_debt_queue": _queue(),
            "scenario_outline": {
                "chapters": [
                    {
                        "chapter_no": 1,
                        "sections": [_outline_section(channel="mixed")],
                    }
                ]
            },
        }
    )

    with pytest.raises(
        ProseMetadataLeakageError,
        match="production_note_leakage",
    ):
        ValidateFinalPolishStateStep().run(context)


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
