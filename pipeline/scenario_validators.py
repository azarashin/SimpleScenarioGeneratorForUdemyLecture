from __future__ import annotations

import unicodedata
from dataclasses import dataclass
from typing import Any

from .errors import ConsistencyCheckError


class ScenarioSectionValidationError(ConsistencyCheckError):
    def __init__(self, issues: list[str]) -> None:
        if not issues:
            raise ValueError(
                "ScenarioSectionValidationError requires at least one issue"
            )
        self.issues = tuple(issues)
        super().__init__(
            f"Consistency check failed ({len(issues)} issue(s)): "
            + "; ".join(issues)
        )


class LocallyRepairableScenarioSectionValidationError(
    ScenarioSectionValidationError
):
    """Report validation issues safe for prose-only local supplementation."""


def _raise_validation_issues(
    issues: list[str],
    *,
    locally_repairable: bool = False,
) -> None:
    if issues:
        error_type = (
            LocallyRepairableScenarioSectionValidationError
            if locally_repairable
            else ScenarioSectionValidationError
        )
        raise error_type(issues)


@dataclass(frozen=True, slots=True)
class ScenarioSectionValidationContext:
    generated_section: dict[str, Any]
    outline_section: dict[str, Any]
    valid_character_ids: set[str]
    min_characters: int
    max_characters: int
    require_event_mentions: bool

    @property
    def location(self) -> str:
        return (
            f"chapter {self.generated_section['chapter_no']} "
            f"section {self.generated_section['section_no']}"
        )

    @property
    def blocks(self) -> list[dict[str, Any]]:
        return self.generated_section["narrative_blocks"]

    def character_count(self, block_type: str | None = None) -> int:
        return sum(
            not character.isspace()
            for block in self.blocks
            if block_type is None or block["type"] == block_type
            for character in block["text"]
        )

    @property
    def combined_text(self) -> str:
        return "".join(block["text"] for block in self.blocks)


class StateContinuityValidator:
    """Validate physical presence, participant scope, and speaking capability."""

    def validate(self, context: ScenarioSectionValidationContext) -> None:
        issues: list[str] = []
        generated = context.generated_section
        outline = context.outline_section
        location_updates = {
            item["character_id"]: item["location_id"]
            for item in generated["state_updates"]["character_locations"]
        }
        expected_in_person = {
            item["character_id"]
            for item in outline["participant_presence"]
            if item["presence_mode"] == "in_person"
        }
        missing_locations = expected_in_person - set(location_updates)
        if missing_locations:
            issues.append(
                f"{context.location} does not record scene location for in-person "
                f"characters: {sorted(missing_locations)}"
            )
        wrong_locations = {
            character_id: location_updates[character_id]
            for character_id in expected_in_person
            if character_id in location_updates
            and location_updates[character_id] != outline["scene_location_id"]
        }
        if wrong_locations:
            issues.append(
                f"{context.location} places in-person characters outside "
                f"scene_location_id {outline['scene_location_id']!r}: {wrong_locations}"
            )

        participants = set(outline["participating_characters"])
        incapacitated = {
            item["character_id"]
            for item in outline["participant_presence"]
            if item["participation_status"] == "incapacitated"
        }
        for block in context.blocks:
            speaker_id = block["speaker_id"]
            if speaker_id is not None and speaker_id not in context.valid_character_ids:
                issues.append(
                    f"unknown speaker {speaker_id!r} at {context.location}"
                )
            if speaker_id is not None and speaker_id not in participants:
                issues.append(
                    f"speaker {speaker_id!r} is not a participant at {context.location}"
                )
            if speaker_id in incapacitated:
                issues.append(
                    f"incapacitated character {speaker_id!r} cannot speak at "
                    f"{context.location}"
                )
        _raise_validation_issues(issues)


class ProseQualityValidator:
    """Validate prose volume without prescribing dialogue quantity."""

    def validate(self, context: ScenarioSectionValidationContext) -> None:
        issues: list[str] = []
        narration_count = sum(
            block["type"] == "narration" for block in context.blocks
        )
        if narration_count == 0:
            issues.append(f"{context.location} must contain narration")

        character_count = context.character_count()
        if not context.min_characters <= character_count <= context.max_characters:
            issues.append(
                f"{context.location} body length must be "
                f"{context.min_characters}-{context.max_characters} "
                f"non-whitespace characters, got {character_count}"
            )
        _raise_validation_issues(issues, locally_repairable=True)


class StructuralBudgetValidator:
    """Validate structural realization independently from prose length."""

    ratio_tolerance = 0.15

    def validate(self, context: ScenarioSectionValidationContext) -> None:
        contract_issues: list[str] = []
        prose_ratio_issues: list[str] = []
        subsections = context.outline_section.get("subsections", [])
        budgets = [
            subsection.get("structural_budget")
            for subsection in subsections
        ]
        if not budgets or any(budget is None for budget in budgets):
            return
        concrete_budgets = [
            budget for budget in budgets if budget is not None
        ]
        dialogue_ratio, narration_ratio = (
            aggregate_structural_budget_ratios(
                context.outline_section
            )
        )
        for index, budget in enumerate(concrete_budgets, start=1):
            if abs(
                budget["dialogue_ratio"]
                + budget["narration_ratio"]
                - 1.0
            ) > 0.001:
                contract_issues.append(
                    f"{context.location} subsection {index} structural budget "
                    "dialogue and narration ratios must sum to 1.0"
                )

        if len(concrete_budgets) == 1:
            budget = concrete_budgets[0]
            self._validate_single_subsection_contract(
                context=context,
                budget=budget,
                contract_issues=contract_issues,
            )

        dialogue_characters = context.character_count("dialogue")
        narration_characters = context.character_count("narration")
        total_characters = dialogue_characters + narration_characters
        if not total_characters:
            _raise_validation_issues(contract_issues)
            return
        actual_dialogue_ratio = dialogue_characters / total_characters
        actual_narration_ratio = narration_characters / total_characters
        if (
            abs(actual_dialogue_ratio - dialogue_ratio)
            > self.ratio_tolerance
        ):
            prose_ratio_issues.append(
                f"{context.location} dialogue ratio must be within "
                f"{self.ratio_tolerance:.2f} of {dialogue_ratio:.2f}, "
                f"got {actual_dialogue_ratio:.2f}"
            )
        if (
            abs(actual_narration_ratio - narration_ratio)
            > self.ratio_tolerance
        ):
            prose_ratio_issues.append(
                f"{context.location} narration ratio must be within "
                f"{self.ratio_tolerance:.2f} of {narration_ratio:.2f}, "
                f"got {actual_narration_ratio:.2f}"
            )
        if contract_issues:
            _raise_validation_issues(
                [*contract_issues, *prose_ratio_issues]
            )
        _raise_validation_issues(
            prose_ratio_issues,
            locally_repairable=True,
        )

    @staticmethod
    def _validate_single_subsection_contract(
        *,
        context: ScenarioSectionValidationContext,
        budget: dict[str, Any],
        contract_issues: list[str],
    ) -> None:
        metrics = context.generated_section.get("structure_metrics")
        if metrics is None:
            contract_issues.append(
                f"{context.location} must report structure_metrics for "
                "structural_budget"
            )

        completed_beats = len(
            set(
                context.generated_section["state_updates"][
                    "completed_event_ids"
                ]
            )
        )
        if completed_beats < budget["beat_count"]:
            contract_issues.append(
                f"{context.location} beat count must be at least "
                f"{budget['beat_count']}, got {completed_beats}"
            )
        if metrics is not None:
            for metric, budget_field in (
                ("scene_count", "scene_count"),
                ("state_change_count", "state_changes_required"),
                ("major_decision_count", "major_decisions_required"),
            ):
                if metrics[metric] < budget[budget_field]:
                    contract_issues.append(
                        f"{context.location} {metric} must be at least "
                        f"{budget[budget_field]}, got {metrics[metric]}"
                    )

        unresolved_count = len(
            context.generated_section["state_updates"]["unresolved_plot_threads"]
        )
        if unresolved_count < budget["unresolved_elements_required"]:
            contract_issues.append(
                f"{context.location} unresolved element count must be at least "
                f"{budget['unresolved_elements_required']}, got {unresolved_count}"
            )


def aggregate_structural_budget_ratios(
    outline_section: dict[str, Any],
) -> tuple[float, float]:
    """Return target-character-weighted prose ratios for a complete section."""
    budgets = [
        subsection.get("structural_budget")
        for subsection in outline_section.get("subsections", [])
    ]
    if not budgets or any(budget is None for budget in budgets):
        raise ValueError(
            "Every subsection must define structural_budget to aggregate ratios"
        )
    concrete_budgets = [
        budget for budget in budgets if budget is not None
    ]
    weights = [
        max(1, int(budget["target_characters"]))
        for budget in concrete_budgets
    ]
    total_weight = sum(weights)
    dialogue_ratio = sum(
        weight * float(budget["dialogue_ratio"])
        for budget, weight in zip(
            concrete_budgets,
            weights,
            strict=True,
        )
    ) / total_weight
    narration_ratio = sum(
        weight * float(budget["narration_ratio"])
        for budget, weight in zip(
            concrete_budgets,
            weights,
            strict=True,
        )
    ) / total_weight
    return dialogue_ratio, narration_ratio


class StateChangeEvidenceValidator:
    """Require every durable state change to cite completed causal events."""

    evidenced_fields = (
        "possessions",
        "known_information",
        "relationship_changes",
        "introduced_entities",
        "unresolved_plot_threads",
        "resolved_plot_threads",
    )

    def validate(self, context: ScenarioSectionValidationContext) -> None:
        issues: list[str] = []
        updates = context.generated_section["state_updates"]
        evidence = updates["state_change_evidence"]
        change_ids = [item["state_change_id"] for item in evidence]
        if len(change_ids) != len(set(change_ids)):
            issues.append(
                f"{context.location} contains duplicate state_change_id values"
            )

        completed_event_ids = set(updates["completed_event_ids"])
        covered_fields: set[str] = set()
        for item in evidence:
            evidence_event_ids = set(item["evidence_event_ids"])
            unknown_evidence = evidence_event_ids - completed_event_ids
            if unknown_evidence:
                issues.append(
                    f"{context.location} state change {item['state_change_id']!r} "
                    f"cites uncompleted evidence events: {sorted(unknown_evidence)}"
                )
            if item["effective_event_id"] not in evidence_event_ids:
                issues.append(
                    f"{context.location} state change {item['state_change_id']!r} "
                    "has an effective event outside evidence_event_ids"
                )
            covered_fields.update(item["affected_state_fields"])

        changed_fields = {
            field for field in self.evidenced_fields if updates[field]
        }
        missing_fields = changed_fields - covered_fields
        if missing_fields:
            issues.append(
                f"{context.location} state changes lack event evidence for fields: "
                f"{sorted(missing_fields)}"
            )
        _raise_validation_issues(issues)


class EventRealizationValidator:
    """Validate planned event completion and prevent internal ID leakage."""

    def validate(self, context: ScenarioSectionValidationContext) -> None:
        if not context.require_event_mentions:
            return
        issues: list[str] = []
        required_event_ids = {
            event["event_id"] for event in context.outline_section["key_events"]
        }
        completed_event_ids = set(
            context.generated_section["state_updates"]["completed_event_ids"]
        )
        missing_event_ids = required_event_ids - completed_event_ids
        if missing_event_ids:
            issues.append(
                f"{context.location} does not complete required event IDs: "
                f"{sorted(missing_event_ids)}"
            )
        unexpected_event_ids = completed_event_ids - required_event_ids
        if unexpected_event_ids:
            issues.append(
                f"{context.location} reports unexpected completed event IDs: "
                f"{sorted(unexpected_event_ids)}"
            )

        normalized_text = unicodedata.normalize(
            "NFKC", context.combined_text
        ).casefold()
        leaked_event_ids = {
            event_id
            for event_id in required_event_ids
            if unicodedata.normalize("NFKC", event_id).casefold()
            in normalized_text
        }
        if leaked_event_ids:
            issues.append(
                f"{context.location} exposes internal event IDs in narrative text: "
                f"{sorted(leaked_event_ids)}"
            )
        _raise_validation_issues(issues)
