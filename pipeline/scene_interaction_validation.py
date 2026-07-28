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
    scene_id: str | None = None
    dynamic_id: str | None = None
    related_scene_ids: tuple[str, ...] = ()


class SceneInteractionValidationError(ValueError):
    def __init__(self, issues: list[SceneInteractionValidationIssue]) -> None:
        if not issues:
            raise ValueError(
                "SceneInteractionValidationError requires at least one issue"
            )
        self.issues = tuple(issues)
        details = "; ".join(
            (
                f"{issue.code}{_format_issue_context(issue)} "
                f"at {issue.path}: {issue.message}"
            )
            for issue in issues
        )
        super().__init__(
            f"Scene interaction validation failed ({len(issues)} issue(s)): "
            f"{details}"
        )


def normalize_none_interaction_guidance(scenes: dict[str, Any]) -> None:
    """Clear interaction-only fields when a scene explicitly selects no interaction."""
    scene_items = scenes.get("scenes")
    if not isinstance(scene_items, list):
        return
    for scene in scene_items:
        if not isinstance(scene, dict):
            continue
        guidance = scene.get("interaction_guidance")
        if (
            not isinstance(guidance, dict)
            or guidance.get("interaction_mode") != "none"
        ):
            continue
        guidance["source_dynamic_ids"] = []
        guidance["completed_dynamic_ids"] = []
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
    beat_by_id = {
        beat["beat_id"]: beat
        for beat in beats["beats"]
    }
    beat_ids = set(beat_by_id)
    beat_order = {
        beat_id: index for index, beat_id in enumerate(plot["main_beat_ids"])
    }
    referenced_scenes: dict[str, list[dict[str, Any]]] = {
        dynamic_id: [] for dynamic_id in dynamic_by_id
    }
    completed_scenes: dict[str, list[dict[str, Any]]] = {
        dynamic_id: [] for dynamic_id in dynamic_by_id
    }

    def add(
        code: str,
        path: str,
        message: str,
        entity_id: str | None = None,
        *,
        severity: str = "error",
        scene_id: str | None = None,
        dynamic_id: str | None = None,
        related_scene_ids: tuple[str, ...] = (),
    ) -> None:
        issues.append(
            SceneInteractionValidationIssue(
                code=code,
                path=path,
                message=message,
                entity_id=entity_id,
                severity=severity,
                scene_id=scene_id,
                dynamic_id=dynamic_id,
                related_scene_ids=related_scene_ids,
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
        completed_dynamic_ids = guidance["completed_dynamic_ids"]
        if len(completed_dynamic_ids) > 1:
            add(
                "multiple_dynamic_completions_in_scene",
                f"{base}.completed_dynamic_ids",
                (
                    "one scene-level intended_change can complete at most one "
                    "interaction dynamic"
                ),
                scene_id,
                scene_id=scene_id,
            )

        unknown_scene_beats = included_beats - beat_ids
        if unknown_scene_beats:
            add(
                "scene_contains_unknown_beat",
                f"scenes[{scene_index}].included_beat_ids",
                f"scene contains unknown beats: {sorted(unknown_scene_beats)}",
                sorted(unknown_scene_beats)[0],
                scene_id=scene_id,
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
                    scene_id=scene_id,
                )

        undeclared_completions = (
            set(completed_dynamic_ids) - set(source_dynamic_ids)
        )
        for dynamic_id in sorted(undeclared_completions):
            add(
                "completed_dynamic_not_in_source_dynamics",
                f"{base}.completed_dynamic_ids",
                (
                    "a completed interaction dynamic must also be listed in "
                    "source_dynamic_ids"
                ),
                dynamic_id,
                scene_id=scene_id,
                dynamic_id=dynamic_id,
            )
        intended_change = guidance["intended_change"]
        if completed_dynamic_ids and intended_change is None:
            add(
                "completed_dynamic_without_intended_change",
                f"{base}.intended_change",
                (
                    "a scene completing an interaction dynamic must provide "
                    "its intended change"
                ),
                scene_id,
                scene_id=scene_id,
            )
        elif not completed_dynamic_ids and intended_change is not None:
            add(
                "intended_change_without_completed_dynamic",
                f"{base}.completed_dynamic_ids",
                (
                    "a non-null intended change requires at least one "
                    "completed interaction dynamic"
                ),
                scene_id,
                scene_id=scene_id,
            )

        for dynamic_id in completed_dynamic_ids:
            if dynamic_id in completed_scenes:
                completed_scenes[dynamic_id].append(scene)

        for dynamic_index, dynamic_id in enumerate(source_dynamic_ids):
            dynamic = dynamic_by_id.get(dynamic_id)
            path = f"{base}.source_dynamic_ids[{dynamic_index}]"
            if dynamic is None:
                add(
                    "unknown_interaction_dynamic",
                    path,
                    "scene references an unknown interaction dynamic",
                    dynamic_id,
                    scene_id=scene_id,
                    dynamic_id=dynamic_id,
                )
                continue
            referenced_scenes[dynamic_id].append(scene)
            dynamic_participants = set(
                dynamic["participant_character_ids"]
            )
            realized_source_beat_ids = [
                beat_id
                for beat_id in dynamic["source_beat_ids"]
                if beat_id in included_beats
            ]
            if not realized_source_beat_ids:
                add(
                    "dynamic_without_source_beat_in_scene",
                    path,
                    (
                        "scene must realize at least one source beat from the "
                        "referenced interaction dynamic"
                    ),
                    dynamic_id,
                    scene_id=scene_id,
                    dynamic_id=dynamic_id,
                )
            else:
                source_beat_participants = {
                    character_id
                    for beat_id in realized_source_beat_ids
                    if beat_id in beat_by_id
                    for character_id in beat_by_id[beat_id][
                        "participating_character_ids"
                    ]
                }
                required_participants = (
                    dynamic_participants & source_beat_participants
                )
                missing_participants = required_participants - participants
                if missing_participants:
                    add(
                        "dynamic_participant_missing_from_scene",
                        (
                            f"scenes[{scene_index}]"
                            ".participating_character_ids"
                        ),
                        (
                            "scene is missing interaction participants active "
                            f"in source beats {realized_source_beat_ids}: "
                            f"{sorted(missing_participants)}"
                        ),
                        dynamic_id,
                        scene_id=scene_id,
                        dynamic_id=dynamic_id,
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
                    scene_id=scene_id,
                    dynamic_id=dynamic_id,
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
                    scene_id=scene_id,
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
                    scene_id=scene_id,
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
                dynamic_id=dynamic_id,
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
                dynamic_id=dynamic_id,
                related_scene_ids=_scene_ids(assigned_scenes),
            )
        covered_participants = _covered_dynamic_participants(
            dynamic=dynamic,
            assigned_scenes=assigned_scenes,
            beat_by_id=beat_by_id,
        )
        uncovered_participants = (
            set(dynamic["participant_character_ids"]) - covered_participants
        )
        if uncovered_participants:
            add(
                "dynamic_participants_not_covered_by_assigned_scenes",
                "scenes",
                (
                    "assigned source-beat scenes do not cover every dynamic "
                    f"participant: {sorted(uncovered_participants)}"
                ),
                dynamic_id,
                dynamic_id=dynamic_id,
                related_scene_ids=_scene_ids(assigned_scenes),
            )
        change_scenes = completed_scenes[dynamic_id]
        if not change_scenes:
            add(
                "interaction_change_not_realized",
                "scenes",
                "one assigned scene must realize the intended change",
                dynamic_id,
                dynamic_id=dynamic_id,
                related_scene_ids=_scene_ids(assigned_scenes),
            )
        elif len(change_scenes) > 1:
            change_scene_ids = _scene_ids(change_scenes)
            add(
                "duplicate_interaction_change",
                "scenes",
                (
                    f"dynamic {dynamic_id} completes the same intended "
                    "psychological or relationship change in multiple scenes: "
                    f"{list(change_scene_ids)}"
                ),
                dynamic_id,
                dynamic_id=dynamic_id,
                related_scene_ids=change_scene_ids,
            )
        else:
            final_source_beat_id = dynamic["source_beat_ids"][-1]
            completion_scene = change_scenes[0]
            if final_source_beat_id not in completion_scene[
                "included_beat_ids"
            ]:
                add(
                    "dynamic_completion_without_final_source_beat",
                    "scenes",
                    (
                        f"dynamic {dynamic_id} must complete in a scene "
                        f"realizing its last source beat "
                        f"{final_source_beat_id}"
                    ),
                    dynamic_id,
                    dynamic_id=dynamic_id,
                    related_scene_ids=(completion_scene["scene_id"],),
                )
            elif completion_scene is not assigned_scenes[-1]:
                add(
                    "dynamic_completion_before_final_assigned_scene",
                    "scenes",
                    (
                        f"dynamic {dynamic_id} must complete in its final "
                        "assigned scene"
                    ),
                    dynamic_id,
                    dynamic_id=dynamic_id,
                    related_scene_ids=(
                        completion_scene["scene_id"],
                        assigned_scenes[-1]["scene_id"],
                    ),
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
        "completed_dynamic_ids": guidance["completed_dynamic_ids"],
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
                scene_id=scene_id,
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
                    scene_id=scene_id,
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
                dynamic_id=dynamic_id,
                related_scene_ids=_scene_ids(assigned_scenes),
            )


def _covered_dynamic_participants(
    *,
    dynamic: dict[str, Any],
    assigned_scenes: list[dict[str, Any]],
    beat_by_id: dict[str, dict[str, Any]],
) -> set[str]:
    dynamic_participants = set(dynamic["participant_character_ids"])
    source_beat_ids = set(dynamic["source_beat_ids"])
    covered: set[str] = set()
    for scene in assigned_scenes:
        realized_source_beat_ids = (
            source_beat_ids & set(scene["included_beat_ids"])
        )
        if not realized_source_beat_ids:
            continue
        active_participants = {
            character_id
            for beat_id in realized_source_beat_ids
            if beat_id in beat_by_id
            for character_id in beat_by_id[beat_id][
                "participating_character_ids"
            ]
        }
        covered.update(
            dynamic_participants
            & active_participants
            & set(scene["participating_character_ids"])
        )
    return covered


def _scene_ids(scenes: list[dict[str, Any]]) -> tuple[str, ...]:
    return tuple(dict.fromkeys(scene["scene_id"] for scene in scenes))


def _format_issue_context(issue: SceneInteractionValidationIssue) -> str:
    context: list[str] = []
    if issue.scene_id is not None:
        context.append(f"scene_id={issue.scene_id}")
    if issue.dynamic_id is not None:
        context.append(f"dynamic_id={issue.dynamic_id}")
    if issue.related_scene_ids:
        context.append(
            "scene_ids=" + ",".join(issue.related_scene_ids)
        )
    if not context:
        return ""
    return f" [{'; '.join(context)}]"
