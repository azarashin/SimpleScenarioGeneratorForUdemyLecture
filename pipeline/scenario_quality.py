from __future__ import annotations

from typing import Any, Iterable

from .errors import ConsistencyCheckError
from .scenario_validators import (
    EventRealizationValidator,
    LocallyRepairableScenarioSectionValidationError,
    ProseQualityValidator,
    ScenarioSectionValidationContext,
    ScenarioSectionValidationError,
    StateChangeEvidenceValidator,
    StateContinuityValidator,
    StructuralBudgetValidator,
)


class LocallyRepairableScenarioQualityError(
    ScenarioSectionValidationError
):
    """Report issues confined to prose or structural-budget realization."""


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
        require_event_mentions: bool,
    ) -> None:
        context = ScenarioSectionValidationContext(
            generated_section=generated_section,
            outline_section=outline_section,
            valid_character_ids=valid_character_ids,
            min_characters=min_characters,
            max_characters=max_characters,
            require_event_mentions=require_event_mentions,
        )
        issues: list[str] = []
        has_nonlocal_issues = False
        for validator in self.validators:
            try:
                validator.validate(context)
            except ScenarioSectionValidationError as exc:
                issues.extend(exc.issues)
                has_nonlocal_issues |= not isinstance(
                    exc,
                    LocallyRepairableScenarioSectionValidationError,
                )
            except ConsistencyCheckError as exc:
                issues.append(str(exc))
                has_nonlocal_issues = True
        if issues:
            error_type = (
                ScenarioSectionValidationError
                if has_nonlocal_issues
                else LocallyRepairableScenarioQualityError
            )
            raise error_type(issues)
