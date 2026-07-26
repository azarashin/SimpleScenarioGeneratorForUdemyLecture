from __future__ import annotations

from typing import Any, Iterable

from .scenario_validators import (
    EventRealizationValidator,
    ProseQualityValidator,
    ScenarioSectionValidationContext,
    StateChangeEvidenceValidator,
    StateContinuityValidator,
    StructuralBudgetValidator,
)


class ScenarioBodyQualityChecker:
    """Compatibility facade that runs responsibility-specific validators."""

    def __init__(self, validators: Iterable[Any] | None = None) -> None:
        self.validators = tuple(
            validators
            if validators is not None
            else (
                StateContinuityValidator(),
                ProseQualityValidator(),
                StructuralBudgetValidator(),
                EventRealizationValidator(),
                StateChangeEvidenceValidator(),
            )
        )

    def check_section(
        self,
        *,
        generated_section: dict[str, Any],
        outline_section: dict[str, Any],
        valid_character_ids: set[str],
        min_characters: int,
        max_characters: int,
        min_dialogue_blocks: int,
        max_dialogue_blocks: int,
        require_event_mentions: bool,
    ) -> None:
        context = ScenarioSectionValidationContext(
            generated_section=generated_section,
            outline_section=outline_section,
            valid_character_ids=valid_character_ids,
            min_characters=min_characters,
            max_characters=max_characters,
            min_dialogue_blocks=min_dialogue_blocks,
            max_dialogue_blocks=max_dialogue_blocks,
            require_event_mentions=require_event_mentions,
        )
        for validator in self.validators:
            validator.validate(context)
