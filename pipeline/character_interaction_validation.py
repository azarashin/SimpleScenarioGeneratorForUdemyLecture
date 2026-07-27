from __future__ import annotations

from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True, slots=True)
class CharacterInteractionValidationIssue:
    code: str
    path: str
    message: str
    entity_id: str | None = None
    severity: str = "error"


class CharacterInteractionValidationError(ValueError):
    def __init__(
        self,
        issues: list[CharacterInteractionValidationIssue],
    ) -> None:
        if not issues:
            raise ValueError(
                "CharacterInteractionValidationError requires at least one issue"
            )
        self.issues = tuple(issues)
        details = "; ".join(
            f"{issue.code} at {issue.path}: {issue.message}"
            for issue in issues
        )
        super().__init__(
            f"Character interaction validation failed ({len(issues)} issue(s)): "
            f"{details}"
        )


def collect_character_interaction_validation_issues(
    *,
    dynamics: dict[str, Any],
    beats: dict[str, Any],
    plot: dict[str, Any],
    design: dict[str, Any],
    character_profiles: list[dict[str, Any]],
) -> tuple[CharacterInteractionValidationIssue, ...]:
    issues: list[CharacterInteractionValidationIssue] = []
    beat_by_id = {beat["beat_id"]: beat for beat in beats["beats"]}
    beat_order = {
        beat_id: index for index, beat_id in enumerate(plot["main_beat_ids"])
    }
    profile_ids = {
        profile["character_id"] for profile in character_profiles
    }
    relationship_by_id = {
        arc["relationship_arc_id"]: arc
        for arc in design["relationship_arcs"]
    }

    def add(
        code: str,
        path: str,
        message: str,
        entity_id: str | None = None,
        *,
        severity: str = "error",
    ) -> None:
        issues.append(
            CharacterInteractionValidationIssue(
                code=code,
                path=path,
                message=message,
                entity_id=entity_id,
                severity=severity,
            )
        )

    if dynamics["plot_id"] != plot["plot_id"]:
        add(
            "plot_id_mismatch",
            "plot_id",
            "plot_id must match story-plot",
            dynamics["plot_id"],
        )

    dynamic_ids: set[str] = set()
    for dynamic_index, dynamic in enumerate(dynamics["dynamics"]):
        base = f"dynamics[{dynamic_index}]"
        dynamic_id = dynamic["interaction_dynamic_id"]
        participants = set(dynamic["participant_character_ids"])
        source_beat_ids = dynamic["source_beat_ids"]

        if dynamic_id in dynamic_ids:
            add(
                "duplicate_interaction_dynamic_id",
                f"{base}.interaction_dynamic_id",
                "interaction_dynamic_id is duplicated",
                dynamic_id,
            )
        dynamic_ids.add(dynamic_id)

        unknown_participants = participants - profile_ids
        if unknown_participants:
            add(
                "unknown_participant_character",
                f"{base}.participant_character_ids",
                "interaction references characters without profiles: "
                f"{sorted(unknown_participants)}",
                sorted(unknown_participants)[0],
            )

        unknown_beats = [
            beat_id for beat_id in source_beat_ids if beat_id not in beat_by_id
        ]
        for beat_id in unknown_beats:
            add(
                "unknown_source_beat",
                f"{base}.source_beat_ids",
                "interaction references an unknown source beat",
                beat_id,
            )

        beats_missing_from_plot = [
            beat_id
            for beat_id in source_beat_ids
            if beat_id in beat_by_id and beat_id not in beat_order
        ]
        for beat_id in beats_missing_from_plot:
            add(
                "source_beat_not_in_plot",
                f"{base}.source_beat_ids",
                "source beat is not present in story plot order",
                beat_id,
            )

        ordered_positions = [
            beat_order[beat_id]
            for beat_id in source_beat_ids
            if beat_id in beat_order
        ]
        if ordered_positions != sorted(ordered_positions):
            add(
                "source_beat_order_conflict",
                f"{base}.source_beat_ids",
                "source beats must follow story plot order",
                dynamic_id,
            )

        _check_beat_participation(
            add=add,
            base=base,
            dynamic_id=dynamic_id,
            participants=participants,
            source_beat_ids=source_beat_ids,
            beat_by_id=beat_by_id,
        )
        _check_participant_psychologies(
            add=add,
            base=base,
            dynamic_id=dynamic_id,
            participants=participants,
            psychologies=dynamic["participant_psychologies"],
        )
        _check_pressures(
            add=add,
            base=base,
            dynamic_id=dynamic_id,
            participants=participants,
            pressures=dynamic["pressures"],
        )
        _check_asymmetries(
            add=add,
            base=base,
            dynamic_id=dynamic_id,
            participants=participants,
            asymmetries=dynamic["asymmetries"],
            source_beat_ids=source_beat_ids,
            beat_by_id=beat_by_id,
            beat_order=beat_order,
        )
        _check_relationship_arc(
            add=add,
            base=base,
            dynamic_id=dynamic_id,
            participants=participants,
            relationship_arc_id=dynamic["relationship_arc_id"],
            relationship_by_id=relationship_by_id,
        )
        _check_mode_requirements(
            add=add,
            base=base,
            dynamic=dynamic,
        )

    return tuple(issues)


def validate_character_interaction_dynamics(
    *,
    dynamics: dict[str, Any],
    beats: dict[str, Any],
    plot: dict[str, Any],
    design: dict[str, Any],
    character_profiles: list[dict[str, Any]],
) -> tuple[CharacterInteractionValidationIssue, ...]:
    issues = collect_character_interaction_validation_issues(
        dynamics=dynamics,
        beats=beats,
        plot=plot,
        design=design,
        character_profiles=character_profiles,
    )
    errors = [issue for issue in issues if issue.severity == "error"]
    if errors:
        raise CharacterInteractionValidationError(errors)
    return tuple(issue for issue in issues if issue.severity == "warning")


def _check_beat_participation(
    *,
    add: Any,
    base: str,
    dynamic_id: str,
    participants: set[str],
    source_beat_ids: list[str],
    beat_by_id: dict[str, dict[str, Any]],
) -> None:
    seen_participants: set[str] = set()
    for source_index, beat_id in enumerate(source_beat_ids):
        beat = beat_by_id.get(beat_id)
        if beat is None:
            continue
        beat_participants = set(beat["participating_character_ids"])
        active = participants & beat_participants
        seen_participants.update(active)
        if len(active) < 2:
            add(
                "source_beat_without_interaction",
                f"{base}.source_beat_ids[{source_index}]",
                (
                    "each source beat must contain at least two participants "
                    "from the interaction"
                ),
                beat_id,
            )
    missing = participants - seen_participants
    if missing:
        add(
            "participant_not_in_source_beats",
            f"{base}.participant_character_ids",
            "every interaction participant must appear in at least one source beat: "
            f"{sorted(missing)}",
            dynamic_id,
        )


def _check_participant_psychologies(
    *,
    add: Any,
    base: str,
    dynamic_id: str,
    participants: set[str],
    psychologies: list[dict[str, Any]],
) -> None:
    psychology_ids = [
        psychology["character_id"] for psychology in psychologies
    ]
    duplicate_ids = {
        character_id
        for character_id in psychology_ids
        if psychology_ids.count(character_id) > 1
    }
    if duplicate_ids:
        add(
            "duplicate_participant_psychology",
            f"{base}.participant_psychologies",
            "participant psychology is duplicated: "
            f"{sorted(duplicate_ids)}",
            dynamic_id,
        )
    missing = participants - set(psychology_ids)
    unexpected = set(psychology_ids) - participants
    if missing:
        add(
            "missing_participant_psychology",
            f"{base}.participant_psychologies",
            "every participant requires one psychology entry: "
            f"{sorted(missing)}",
            dynamic_id,
        )
    if unexpected:
        add(
            "unexpected_participant_psychology",
            f"{base}.participant_psychologies",
            "psychology contains non-participants: "
            f"{sorted(unexpected)}",
            sorted(unexpected)[0],
        )

    for psychology_index, psychology in enumerate(psychologies):
        character_id = psychology["character_id"]
        for field in ("interpretations_of_others", "possible_misreadings"):
            targets = [
                item["target_character_id"]
                for item in psychology[field]
            ]
            duplicate_targets = {
                target for target in targets if targets.count(target) > 1
            }
            if duplicate_targets:
                add(
                    "duplicate_interpretation_target",
                    (
                        f"{base}.participant_psychologies"
                        f"[{psychology_index}].{field}"
                    ),
                    "the same target character is described more than once: "
                    f"{sorted(duplicate_targets)}",
                    character_id,
                )
            invalid_targets = set(targets) - participants
            if invalid_targets:
                add(
                    "interpretation_targets_nonparticipant",
                    (
                        f"{base}.participant_psychologies"
                        f"[{psychology_index}].{field}"
                    ),
                    "interpretation targets must be interaction participants: "
                    f"{sorted(invalid_targets)}",
                    sorted(invalid_targets)[0],
                )
            if character_id in targets:
                add(
                    "self_targeted_interpretation",
                    (
                        f"{base}.participant_psychologies"
                        f"[{psychology_index}].{field}"
                    ),
                    "interpretations_of_others and possible_misreadings "
                    "must target another participant",
                    character_id,
                )


def _check_pressures(
    *,
    add: Any,
    base: str,
    dynamic_id: str,
    participants: set[str],
    pressures: list[dict[str, Any]],
) -> None:
    for pressure_index, pressure in enumerate(pressures):
        affected = set(pressure["affected_character_ids"])
        invalid = affected - participants
        if invalid:
            add(
                "pressure_targets_nonparticipant",
                f"{base}.pressures[{pressure_index}].affected_character_ids",
                "pressure targets must be interaction participants: "
                f"{sorted(invalid)}",
                sorted(invalid)[0],
            )
        if pressure["pressure_type"] == "mutual_dependency":
            affected_participants = affected & participants
            if len(affected_participants) < 2:
                add(
                    "insufficient_mutual_dependency_participants",
                    (
                        f"{base}.pressures"
                        f"[{pressure_index}].affected_character_ids"
                    ),
                    "mutual dependency must affect at least two interaction "
                    "participants",
                    dynamic_id,
                )


def _check_asymmetries(
    *,
    add: Any,
    base: str,
    dynamic_id: str,
    participants: set[str],
    asymmetries: list[dict[str, Any]],
    source_beat_ids: list[str],
    beat_by_id: dict[str, dict[str, Any]],
    beat_order: dict[str, int],
) -> None:
    for asymmetry_index, asymmetry in enumerate(asymmetries):
        holder = asymmetry["holder_character_id"]
        known_by = set(asymmetry["known_by_character_ids"])
        path = f"{base}.asymmetries[{asymmetry_index}]"
        if holder not in participants:
            add(
                "asymmetry_holder_not_participant",
                f"{path}.holder_character_id",
                "asymmetry holder must be an interaction participant",
                holder,
            )
        invalid_known_by = known_by - participants
        if invalid_known_by:
            add(
                "asymmetry_known_by_nonparticipant",
                f"{path}.known_by_character_ids",
                "known-by characters must be interaction participants: "
                f"{sorted(invalid_known_by)}",
                sorted(invalid_known_by)[0],
            )
        if holder not in known_by:
            add(
                "asymmetry_unknown_to_holder",
                f"{path}.known_by_character_ids",
                "the holder must be included among known-by characters",
                dynamic_id,
            )
        available_from = asymmetry["available_from_beat_id"]
        if available_from is None:
            continue
        if available_from not in beat_by_id:
            add(
                "unknown_asymmetry_availability_beat",
                f"{path}.available_from_beat_id",
                "asymmetry availability references an unknown beat",
                available_from,
            )
            continue
        if available_from not in beat_order:
            add(
                "asymmetry_availability_beat_not_in_plot",
                f"{path}.available_from_beat_id",
                "asymmetry availability beat is not present in story plot order",
                available_from,
            )
            continue
        source_positions = [
            beat_order[beat_id]
            for beat_id in source_beat_ids
            if beat_id in beat_order
        ]
        if (
            source_positions
            and beat_order[available_from] > max(source_positions)
        ):
            add(
                "asymmetry_used_before_available",
                f"{path}.available_from_beat_id",
                (
                    "an asymmetry cannot influence an interaction before its "
                    "availability beat"
                ),
                dynamic_id,
            )


def _check_relationship_arc(
    *,
    add: Any,
    base: str,
    dynamic_id: str,
    participants: set[str],
    relationship_arc_id: str | None,
    relationship_by_id: dict[str, dict[str, Any]],
) -> None:
    if relationship_arc_id is None:
        return
    arc = relationship_by_id.get(relationship_arc_id)
    if arc is None:
        add(
            "unknown_relationship_arc",
            f"{base}.relationship_arc_id",
            "interaction references an unknown relationship arc",
            relationship_arc_id,
        )
        return
    arc_participants = set(arc["character_ids"])
    if not arc_participants.issubset(participants):
        add(
            "relationship_arc_participant_mismatch",
            f"{base}.participant_character_ids",
            (
                "interaction participants must include every character from the "
                f"referenced relationship arc: {sorted(arc_participants)}"
            ),
            dynamic_id,
        )


def _check_mode_requirements(
    *,
    add: Any,
    base: str,
    dynamic: dict[str, Any],
) -> None:
    dynamic_id = dynamic["interaction_dynamic_id"]
    mode = dynamic["recommended_interaction_mode"]
    pressures = dynamic["pressures"]
    if mode == "negotiation":
        participants = set(dynamic["participant_character_ids"])
        has_mutual_dependency = any(
            pressure["pressure_type"] == "mutual_dependency"
            and len(
                set(pressure["affected_character_ids"]) & participants
            )
            >= 2
            for pressure in pressures
        )
        if not has_mutual_dependency:
            add(
                "negotiation_without_mutual_dependency",
                f"{base}.pressures",
                "negotiation requires explicit mutual dependency",
                dynamic_id,
            )
        if not dynamic["asymmetries"]:
            add(
                "negotiation_without_asymmetry",
                f"{base}.asymmetries",
                (
                    "negotiation requires at least one information, authority, "
                    "resource, status, relationship, emotional, or alternative "
                    "option asymmetry"
                ),
                dynamic_id,
            )
    elif mode == "emotional_exchange" and not pressures:
        add(
            "emotional_exchange_without_pressure",
            f"{base}.pressures",
            "emotional exchange requires at least one psychological or social pressure",
            dynamic_id,
        )
    elif mode == "nonverbal" and not dynamic["nonverbal_expression_options"]:
        add(
            "nonverbal_without_expression_option",
            f"{base}.nonverbal_expression_options",
            "nonverbal interaction requires observable expression options",
            dynamic_id,
        )
