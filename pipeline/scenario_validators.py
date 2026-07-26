from __future__ import annotations

import unicodedata
from dataclasses import dataclass
from typing import Any

from .errors import ConsistencyCheckError


def fail(reason: str) -> None:
    raise ConsistencyCheckError(f"Consistency check failed: {reason}")


@dataclass(frozen=True, slots=True)
class ScenarioSectionValidationContext:
    generated_section: dict[str, Any]
    outline_section: dict[str, Any]
    valid_character_ids: set[str]
    min_characters: int
    max_characters: int
    min_dialogue_blocks: int
    max_dialogue_blocks: int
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
            fail(
                f"{context.location} does not record scene location for in-person "
                f"characters: {sorted(missing_locations)}"
            )
        wrong_locations = {
            character_id: location_updates[character_id]
            for character_id in expected_in_person
            if location_updates[character_id] != outline["scene_location_id"]
        }
        if wrong_locations:
            fail(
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
                fail(f"unknown speaker {speaker_id!r} at {context.location}")
            if speaker_id is not None and speaker_id not in participants:
                fail(
                    f"speaker {speaker_id!r} is not a participant at {context.location}"
                )
            if speaker_id in incapacitated:
                fail(
                    f"incapacitated character {speaker_id!r} cannot speak at "
                    f"{context.location}"
                )


class ProseQualityValidator:
    """Validate prose volume and narration/dialogue block composition."""

    def validate(self, context: ScenarioSectionValidationContext) -> None:
        narration_count = sum(
            block["type"] == "narration" for block in context.blocks
        )
        dialogue_count = sum(
            block["type"] == "dialogue" for block in context.blocks
        )
        if narration_count == 0 or dialogue_count == 0:
            fail(f"{context.location} must contain narration and dialogue")
        if not (
            context.min_dialogue_blocks
            <= dialogue_count
            <= context.max_dialogue_blocks
        ):
            fail(
                f"{context.location} dialogue block count must be "
                f"{context.min_dialogue_blocks}-{context.max_dialogue_blocks}, "
                f"got {dialogue_count}"
            )

        character_count = context.character_count()
        if not context.min_characters <= character_count <= context.max_characters:
            fail(
                f"{context.location} body length must be "
                f"{context.min_characters}-{context.max_characters} "
                f"non-whitespace characters, got {character_count}"
            )


class StructuralBudgetValidator:
    """Validate structural realization independently from prose length."""

    ratio_tolerance = 0.15

    def validate(self, context: ScenarioSectionValidationContext) -> None:
        subsections = context.outline_section.get("subsections", [])
        budget = (
            subsections[0].get("structural_budget")
            if len(subsections) == 1
            else None
        )
        if budget is None:
            return
        if abs(
            budget["dialogue_ratio"] + budget["narration_ratio"] - 1.0
        ) > 0.001:
            fail(
                f"{context.location} structural budget dialogue and narration "
                "ratios must sum to 1.0"
            )
        metrics = context.generated_section.get("structure_metrics")
        if metrics is None:
            fail(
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
            fail(
                f"{context.location} beat count must be at least "
                f"{budget['beat_count']}, got {completed_beats}"
            )
        for metric, budget_field in (
            ("scene_count", "scene_count"),
            ("state_change_count", "state_changes_required"),
            ("major_decision_count", "major_decisions_required"),
        ):
            if metrics[metric] < budget[budget_field]:
                fail(
                    f"{context.location} {metric} must be at least "
                    f"{budget[budget_field]}, got {metrics[metric]}"
                )

        unresolved_count = len(
            context.generated_section["state_updates"]["unresolved_plot_threads"]
        )
        if unresolved_count < budget["unresolved_elements_required"]:
            fail(
                f"{context.location} unresolved element count must be at least "
                f"{budget['unresolved_elements_required']}, got {unresolved_count}"
            )

        dialogue_characters = context.character_count("dialogue")
        narration_characters = context.character_count("narration")
        total_characters = dialogue_characters + narration_characters
        if not total_characters:
            return
        actual_dialogue_ratio = dialogue_characters / total_characters
        actual_narration_ratio = narration_characters / total_characters
        if (
            abs(actual_dialogue_ratio - budget["dialogue_ratio"])
            > self.ratio_tolerance
        ):
            fail(
                f"{context.location} dialogue ratio must be within "
                f"{self.ratio_tolerance:.2f} of {budget['dialogue_ratio']:.2f}, "
                f"got {actual_dialogue_ratio:.2f}"
            )
        if (
            abs(actual_narration_ratio - budget["narration_ratio"])
            > self.ratio_tolerance
        ):
            fail(
                f"{context.location} narration ratio must be within "
                f"{self.ratio_tolerance:.2f} of {budget['narration_ratio']:.2f}, "
                f"got {actual_narration_ratio:.2f}"
            )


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
        updates = context.generated_section["state_updates"]
        evidence = updates["state_change_evidence"]
        change_ids = [item["state_change_id"] for item in evidence]
        if len(change_ids) != len(set(change_ids)):
            fail(f"{context.location} contains duplicate state_change_id values")

        completed_event_ids = set(updates["completed_event_ids"])
        covered_fields: set[str] = set()
        for item in evidence:
            evidence_event_ids = set(item["evidence_event_ids"])
            unknown_evidence = evidence_event_ids - completed_event_ids
            if unknown_evidence:
                fail(
                    f"{context.location} state change {item['state_change_id']!r} "
                    f"cites uncompleted evidence events: {sorted(unknown_evidence)}"
                )
            if item["effective_event_id"] not in evidence_event_ids:
                fail(
                    f"{context.location} state change {item['state_change_id']!r} "
                    "has an effective event outside evidence_event_ids"
                )
            covered_fields.update(item["affected_state_fields"])

        changed_fields = {
            field for field in self.evidenced_fields if updates[field]
        }
        missing_fields = changed_fields - covered_fields
        if missing_fields:
            fail(
                f"{context.location} state changes lack event evidence for fields: "
                f"{sorted(missing_fields)}"
            )


class EventRealizationValidator:
    """Validate planned event completion and prevent internal ID leakage."""

    def validate(self, context: ScenarioSectionValidationContext) -> None:
        if not context.require_event_mentions:
            return
        required_event_ids = {
            event["event_id"] for event in context.outline_section["key_events"]
        }
        completed_event_ids = set(
            context.generated_section["state_updates"]["completed_event_ids"]
        )
        missing_event_ids = required_event_ids - completed_event_ids
        if missing_event_ids:
            fail(
                f"{context.location} does not complete required event IDs: "
                f"{sorted(missing_event_ids)}"
            )
        unexpected_event_ids = completed_event_ids - required_event_ids
        if unexpected_event_ids:
            fail(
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
            fail(
                f"{context.location} exposes internal event IDs in narrative text: "
                f"{sorted(leaked_event_ids)}"
            )
