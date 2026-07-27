from __future__ import annotations

from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True, slots=True)
class SceneInteractionValidationIssue:
    code: str
    path: str
    message: str
    entity_id: str | None = None
    severity: str = "error"


class SceneInteractionValidationError(ValueError):
    def __init__(self, issues: list[SceneInteractionValidationIssue]) -> None:
        if not issues:
            raise ValueError(
                "SceneInteractionValidationError requires at least one issue"
            )
        self.issues = tuple(issues)
        details = "; ".join(
            f"{issue.code} at {issue.path}: {issue.message}"
            for issue in issues
        )
        super().__init__(
            f"Scene interaction validation failed ({len(issues)} issue(s)): "
            f"{details}"
        )


def normalize_none_interaction_guidance(scenes: dict[str, Any]) -> None:
    """Clear interaction-only fields when a scene explicitly selects no interaction."""
    for scene in scenes["scenes"]:
        guidance = scene["interaction_guidance"]
        if guidance["interaction_mode"] != "none":
            continue
        guidance["source_dynamic_ids"] = []
        guidance["psychological_pressures"] = []
        guidance["conversation_onset"] = None
        guidance["observable_nonverbal_behavior"] = []
        guidance["intended_change"] = None


def collect_scene_interaction_validation_issues(
    *,
    dynamics: dict[str, Any],
    scenes: dict[str, Any],
    beats: dict[str, Any],
    plot: dict[str, Any],
) -> tuple[SceneInteractionValidationIssue, ...]:
    issues: list[SceneInteractionValidationIssue] = []
    dynamic_by_id = {
        dynamic["interaction_dynamic_id"]: dynamic
        for dynamic in dynamics["dynamics"]
    }
    beat_ids = {beat["beat_id"] for beat in beats["beats"]}
    beat_order = {
        beat_id: index for index, beat_id in enumerate(plot["main_beat_ids"])
    }
    referenced_scenes: dict[str, list[dict[str, Any]]] = {
        dynamic_id: [] for dynamic_id in dynamic_by_id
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
            SceneInteractionValidationIssue(
                code=code,
                path=path,
                message=message,
                entity_id=entity_id,
                severity=severity,
            )
        )

    if scenes["plot_id"] != plot["plot_id"]:
        add(
            "plot_id_mismatch",
            "plot_id",
            "scene plot_id must match story plot",
            scenes["plot_id"],
        )
    if dynamics["plot_id"] != plot["plot_id"]:
        add(
            "dynamics_plot_id_mismatch",
            "plot_id",
            "interaction dynamics plot_id must match story plot",
            dynamics["plot_id"],
        )

    for scene_index, scene in enumerate(scenes["scenes"]):
        base = f"scenes[{scene_index}].interaction_guidance"
        scene_id = scene["scene_id"]
        participants = set(scene["participating_character_ids"])
        included_beats = set(scene["included_beat_ids"])
        guidance = scene["interaction_guidance"]
        mode = guidance["interaction_mode"]
        source_dynamic_ids = guidance["source_dynamic_ids"]

        unknown_scene_beats = included_beats - beat_ids
        if unknown_scene_beats:
            add(
                "scene_contains_unknown_beat",
                f"scenes[{scene_index}].included_beat_ids",
                f"scene contains unknown beats: {sorted(unknown_scene_beats)}",
                sorted(unknown_scene_beats)[0],
            )

        if mode == "none":
            _check_none_guidance(
                add=add,
                base=base,
                scene_id=scene_id,
                guidance=guidance,
            )
        else:
            if not source_dynamic_ids:
                add(
                    "active_guidance_without_dynamic",
                    f"{base}.source_dynamic_ids",
                    "active interaction guidance requires a source dynamic",
                    scene_id,
                )

        for dynamic_index, dynamic_id in enumerate(source_dynamic_ids):
            dynamic = dynamic_by_id.get(dynamic_id)
            path = f"{base}.source_dynamic_ids[{dynamic_index}]"
            if dynamic is None:
                add(
                    "unknown_interaction_dynamic",
                    path,
                    "scene references an unknown interaction dynamic",
                    dynamic_id,
                )
                continue
            referenced_scenes[dynamic_id].append(scene)
            dynamic_participants = set(
                dynamic["participant_character_ids"]
            )
            missing_participants = dynamic_participants - participants
            if missing_participants:
                add(
                    "dynamic_participant_missing_from_scene",
                    f"scenes[{scene_index}].participating_character_ids",
                    (
                        "scene must include every participant from its source "
                        f"dynamic: {sorted(missing_participants)}"
                    ),
                    dynamic_id,
                )
            source_beats = set(dynamic["source_beat_ids"])
            if not source_beats.intersection(included_beats):
                add(
                    "dynamic_without_source_beat_in_scene",
                    path,
                    (
                        "scene must realize at least one source beat from the "
                        "referenced interaction dynamic"
                    ),
                    dynamic_id,
                )
            if mode != dynamic["recommended_interaction_mode"]:
                add(
                    "interaction_mode_deviation",
                    f"{base}.interaction_mode",
                    (
                        "scene mode differs from the dynamic's recommendation; "
                        "keep only when the scene context justifies the change"
                    ),
                    dynamic_id,
                    severity="warning",
                )

        onset = guidance["conversation_onset"]
        if onset is not None:
            initiator = onset["initiator_character_id"]
            if initiator not in participants:
                add(
                    "conversation_initiator_not_in_scene",
                    f"{base}.conversation_onset.initiator_character_id",
                    "conversation initiator must participate in the scene",
                    initiator,
                )

        for pressure_index, pressure in enumerate(
            guidance["psychological_pressures"]
        ):
            invalid = (
                set(pressure["affected_character_ids"]) - participants
            )
            if invalid:
                add(
                    "scene_pressure_targets_nonparticipant",
                    (
                        f"{base}.psychological_pressures"
                        f"[{pressure_index}].affected_character_ids"
                    ),
                    "scene pressure targets non-participants: "
                    f"{sorted(invalid)}",
                    sorted(invalid)[0],
                )

        _check_exposure_boundary(
            add=add,
            base=base,
            scene_id=scene_id,
            boundary=guidance["exposure_boundary"],
        )

    for dynamic_id, dynamic in dynamic_by_id.items():
        assigned_scenes = referenced_scenes[dynamic_id]
        if not assigned_scenes:
            add(
                "unassigned_interaction_dynamic",
                "scenes",
                "every planned interaction dynamic must be assigned to a scene",
                dynamic_id,
            )
            continue
        realized_beats = {
            beat_id
            for scene in assigned_scenes
            for beat_id in scene["included_beat_ids"]
        }
        missing_beats = (
            set(dynamic["source_beat_ids"]) - realized_beats
        )
        if missing_beats:
            add(
                "unrealized_dynamic_source_beat",
                "scenes",
                (
                    "assigned scenes do not cover every source beat from the "
                    f"interaction dynamic: {sorted(missing_beats)}"
                ),
                dynamic_id,
            )
        change_scenes = [
            scene
            for scene in assigned_scenes
            if scene["interaction_guidance"]["intended_change"] is not None
        ]
        if not change_scenes:
            add(
                "interaction_change_not_realized",
                "scenes",
                "one assigned scene must realize the intended change",
                dynamic_id,
            )
        elif len(change_scenes) > 1:
            add(
                "duplicate_interaction_change",
                "scenes",
                (
                    "the same intended psychological or relationship change "
                    "must not be completed in multiple scenes"
                ),
                dynamic_id,
            )
        _check_dynamic_availability(
            add=add,
            dynamic_id=dynamic_id,
            dynamic=dynamic,
            assigned_scenes=assigned_scenes,
            beat_order=beat_order,
        )

    return tuple(issues)


def validate_scene_interaction_guidance(
    *,
    dynamics: dict[str, Any],
    scenes: dict[str, Any],
    beats: dict[str, Any],
    plot: dict[str, Any],
) -> tuple[SceneInteractionValidationIssue, ...]:
    issues = collect_scene_interaction_validation_issues(
        dynamics=dynamics,
        scenes=scenes,
        beats=beats,
        plot=plot,
    )
    errors = [issue for issue in issues if issue.severity == "error"]
    if errors:
        raise SceneInteractionValidationError(errors)
    return tuple(issue for issue in issues if issue.severity == "warning")


def _check_none_guidance(
    *,
    add: Any,
    base: str,
    scene_id: str,
    guidance: dict[str, Any],
) -> None:
    forbidden = {
        "source_dynamic_ids": guidance["source_dynamic_ids"],
        "psychological_pressures": guidance["psychological_pressures"],
        "conversation_onset": guidance["conversation_onset"],
        "observable_nonverbal_behavior": guidance[
            "observable_nonverbal_behavior"
        ],
        "intended_change": guidance["intended_change"],
    }
    for field, value in forbidden.items():
        if value not in ([], None):
            add(
                "none_guidance_contains_interaction",
                f"{base}.{field}",
                "interaction_mode=none cannot contain interaction content",
                scene_id,
            )


def _check_exposure_boundary(
    *,
    add: Any,
    base: str,
    scene_id: str,
    boundary: dict[str, list[str]],
) -> None:
    fields = (
        "may_be_spoken_directly",
        "may_be_implied_only",
        "must_remain_unspoken",
    )
    for first_index, first in enumerate(fields):
        for second in fields[first_index + 1 :]:
            overlap = set(boundary[first]).intersection(boundary[second])
            if overlap:
                add(
                    "overlapping_exposure_boundary",
                    f"{base}.exposure_boundary",
                    (
                        "the same material cannot have two exposure levels: "
                        f"{sorted(overlap)}"
                    ),
                    scene_id,
                )


def _check_dynamic_availability(
    *,
    add: Any,
    dynamic_id: str,
    dynamic: dict[str, Any],
    assigned_scenes: list[dict[str, Any]],
    beat_order: dict[str, int],
) -> None:
    scene_positions = [
        beat_order[beat_id]
        for scene in assigned_scenes
        for beat_id in scene["included_beat_ids"]
        if beat_id in beat_order
    ]
    if not scene_positions:
        return
    latest_scene_position = max(scene_positions)
    for asymmetry_index, asymmetry in enumerate(dynamic["asymmetries"]):
        available_from = asymmetry["available_from_beat_id"]
        if available_from is None or available_from not in beat_order:
            continue
        if beat_order[available_from] > latest_scene_position:
            add(
                "scene_uses_asymmetry_before_available",
                (
                    "character_interaction_dynamics."
                    f"{dynamic_id}.asymmetries[{asymmetry_index}]"
                ),
                (
                    "an interaction dynamic cannot finish before a planned "
                    "asymmetry becomes available"
                ),
                dynamic_id,
            )
