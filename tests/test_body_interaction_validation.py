from __future__ import annotations

import pytest

from pipeline.body_interaction_validation import (
    BodyInteractionValidationError,
    collect_body_interaction_validation_issues,
    validate_body_interaction_realization,
)


def _focus(
    *,
    channel: str = "mixed",
    unspoken: str = "I am afraid of being rejected.",
) -> dict:
    return {
        "source_dynamic_ids": ["dynamic-trust"],
        "active_character_ids": ["c-akari", "c-ren"],
        "expression_channel": channel,
        "conversation_onset": None,
        "surface_conflict": "They disagree about the deadline.",
        "underlying_conflict": "Each fears losing the other's trust.",
        "protected_self_images": [],
        "active_misreadings": [],
        "unspoken_material": [
            {"character_id": "c-akari", "statement": unspoken}
        ],
        "intended_change": None,
    }


def _artifacts(*, channel: str = "mixed") -> dict:
    return {
        "outline_section": {
            "subsections": [
                {
                    "subsection_no": 1,
                    "subsection_title": "Trust",
                    "psychological_focus": _focus(channel=channel),
                }
            ]
        },
        "generated_section": {
            "chapter_no": 1,
            "section_no": 1,
            "narrative_blocks": [
                {
                    "block_id": "b-1-1-1-001",
                    "type": "narration",
                    "text": "Akari closes the folder.",
                    "speaker_id": None,
                },
                {
                    "block_id": "b-1-1-1-002",
                    "type": "dialogue",
                    "text": "We need another option.",
                    "speaker_id": "c-akari",
                },
            ],
        },
    }


def _codes(artifacts: dict) -> set[str]:
    return {
        issue.code
        for issue in collect_body_interaction_validation_issues(**artifacts)
    }


def test_valid_mixed_interaction_passes() -> None:
    assert validate_body_interaction_realization(**_artifacts()) == ()


def test_nonverbal_focus_rejects_dialogue() -> None:
    artifacts = _artifacts(channel="nonverbal")

    with pytest.raises(BodyInteractionValidationError) as exc_info:
        validate_body_interaction_realization(**artifacts)

    assert {
        issue.code for issue in exc_info.value.issues
    } == {"nonverbal_focus_contains_dialogue"}


def test_unspoken_material_cannot_appear_verbatim_in_dialogue() -> None:
    artifacts = _artifacts()
    artifacts["generated_section"]["narrative_blocks"][1]["text"] = (
        "I am afraid of being rejected."
    )

    assert "unspoken_material_spoken_directly" in _codes(artifacts)


def test_unspoken_material_may_shape_narration() -> None:
    artifacts = _artifacts()
    artifacts["generated_section"]["narrative_blocks"][0]["text"] = (
        "I am afraid of being rejected."
    )

    assert "unspoken_material_spoken_directly" not in _codes(artifacts)


def test_missing_expected_speech_is_only_a_warning() -> None:
    artifacts = _artifacts()
    artifacts["generated_section"]["narrative_blocks"] = [
        artifacts["generated_section"]["narrative_blocks"][0]
    ]

    warnings = validate_body_interaction_realization(**artifacts)

    assert [warning.code for warning in warnings] == [
        "expected_dialogue_not_observed"
    ]


def test_multi_subsection_validation_uses_block_id_partition() -> None:
    artifacts = _artifacts()
    artifacts["outline_section"]["subsections"].insert(
        0,
        {
            "subsection_no": 1,
            "subsection_title": "Silent preparation",
            "psychological_focus": _focus(channel="nonverbal"),
        },
    )
    artifacts["outline_section"]["subsections"][1]["subsection_no"] = 2
    artifacts["generated_section"]["narrative_blocks"][0]["block_id"] = (
        "b-1-1-1-001"
    )
    artifacts["generated_section"]["narrative_blocks"][1]["block_id"] = (
        "b-1-1-2-001"
    )

    assert "nonverbal_focus_contains_dialogue" not in _codes(artifacts)
