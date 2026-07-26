from __future__ import annotations

import pytest

from pipeline.errors import ConsistencyCheckError
from pipeline.scenario_quality import ScenarioBodyQualityChecker
from pipeline.scenario_validators import (
    EventRealizationValidator,
    ProseQualityValidator,
    ScenarioSectionValidationContext,
    StateContinuityValidator,
)


def _context() -> ScenarioSectionValidationContext:
    generated = {
        "chapter_no": 1,
        "section_no": 1,
        "narrative_blocks": [
            {
                "block_id": "n1",
                "type": "narration",
                "text": "The door opens.",
                "speaker_id": None,
            },
            {
                "block_id": "d1",
                "type": "dialogue",
                "text": "We proceed.",
                "speaker_id": "c001",
            },
        ],
        "state_updates": {
            "character_locations": [
                {
                    "character_id": "c001",
                    "location": "Room",
                    "location_id": "loc-room",
                }
            ],
            "completed_event_ids": ["phase-1-beat-1"],
        },
    }
    outline = {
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
    return ScenarioSectionValidationContext(
        generated_section=generated,
        outline_section=outline,
        valid_character_ids={"c001"},
        min_characters=1,
        max_characters=100,
        min_dialogue_blocks=1,
        max_dialogue_blocks=2,
        require_event_mentions=True,
    )


def test_state_validator_owns_participant_continuity() -> None:
    context = _context()
    context.generated_section["narrative_blocks"][1]["speaker_id"] = "c999"

    with pytest.raises(ConsistencyCheckError, match="unknown speaker"):
        StateContinuityValidator().validate(context)


def test_prose_validator_owns_length_and_block_composition() -> None:
    context = _context()
    context.generated_section["narrative_blocks"] = [
        context.generated_section["narrative_blocks"][0]
    ]

    with pytest.raises(
        ConsistencyCheckError, match="must contain narration and dialogue"
    ):
        ProseQualityValidator().validate(context)


def test_event_validator_owns_completion_contract() -> None:
    context = _context()
    context.generated_section["state_updates"]["completed_event_ids"] = []

    with pytest.raises(ConsistencyCheckError, match="does not complete"):
        EventRealizationValidator().validate(context)


def test_quality_checker_can_compose_an_explicit_validator_set() -> None:
    calls: list[str] = []

    class RecordingValidator:
        def __init__(self, name: str) -> None:
            self.name = name

        def validate(self, context: ScenarioSectionValidationContext) -> None:
            calls.append(self.name)

    checker = ScenarioBodyQualityChecker(
        validators=(RecordingValidator("first"), RecordingValidator("second"))
    )
    context = _context()
    checker.check_section(
        generated_section=context.generated_section,
        outline_section=context.outline_section,
        valid_character_ids=context.valid_character_ids,
        min_characters=context.min_characters,
        max_characters=context.max_characters,
        min_dialogue_blocks=context.min_dialogue_blocks,
        max_dialogue_blocks=context.max_dialogue_blocks,
        require_event_mentions=context.require_event_mentions,
    )

    assert calls == ["first", "second"]
