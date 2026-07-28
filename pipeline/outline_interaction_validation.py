from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from .beat_first_outline_conversion import (
    _completed_dynamic_ids_for_beat,
)


@dataclass(frozen=True, slots=True)
class OutlineInteractionValidationIssue:
    code: str
    path: str
    message: str
    entity_id: str | None = None


class OutlineInteractionValidationError(ValueError):
    def __init__(self, issues: list[OutlineInteractionValidationIssue]) -> None:
        if not issues:
            raise ValueError(
                "OutlineInteractionValidationError requires at least one issue"
            )
        self.issues = tuple(issues)
        details = "; ".join(
            f"{issue.code} at {issue.path}: {issue.message}"
            for issue in issues
        )
        super().__init__(
            "Outline psychological focus validation failed "
            f"({len(issues)} issue(s)): {details}"
        )


def collect_outline_interaction_validation_issues(
    *,
    dynamics: dict[str, Any],
    scenes: dict[str, Any],
    outline: dict[str, Any],
    traceability: dict[str, Any],
) -> tuple[OutlineInteractionValidationIssue, ...]:
    issues: list[OutlineInteractionValidationIssue] = []
    dynamic_by_id = {
        dynamic["interaction_dynamic_id"]: dynamic
        for dynamic in dynamics["dynamics"]
    }
    scene_by_id = {scene["scene_id"]: scene for scene in scenes["scenes"]}
    trace_by_location = {
        (chapter["chapter_no"], section["section_no"]): section
        for chapter in traceability["chapters"]
        for section in chapter["sections"]
    }
    def add(
        code: str,
        path: str,
        message: str,
        entity_id: str | None = None,
    ) -> None:
        issues.append(
            OutlineInteractionValidationIssue(
                code=code,
                path=path,
                message=message,
                entity_id=entity_id,
            )
        )

    realized_changes: dict[str, int] = {
        dynamic_id: 0 for dynamic_id in dynamic_by_id
    }
    realized_onsets: dict[str, int] = {
        scene_id: 0 for scene_id in scene_by_id
    }
    completed_dynamic_ids = list(
        dict.fromkeys(
            dynamic_id
            for scene in scenes["scenes"]
            for dynamic_id in scene["interaction_guidance"][
                "completed_dynamic_ids"
            ]
            if dynamic_id in dynamic_by_id
        )
    )
    for chapter_index, chapter in enumerate(outline["chapters"]):
        chapter_no = chapter["chapter_no"]
        for section_index, section in enumerate(chapter["sections"]):
            location = (chapter_no, section["section_no"])
            trace_section = trace_by_location.get(location)
            base = (
                f"chapters[{chapter_index}].sections[{section_index}]"
            )
            if trace_section is None:
                add(
                    "missing_traceability_section",
                    base,
                    "outline section has no traceability entry",
                )
                continue
            scene_id = trace_section["scene_id"]
            scene = scene_by_id.get(scene_id)
            if scene is None:
                add(
                    "traceability_unknown_scene",
                    base,
                    "traceability references an unknown reviewed scene",
                    scene_id,
                )
                continue
            beat_by_event_id = {
                mapping["event_id"]: mapping["beat_id"]
                for mapping in trace_section["beat_event_mappings"]
            }
            guidance = scene["interaction_guidance"]
            for subsection_index, subsection in enumerate(
                section["subsections"]
            ):
                focus = subsection["psychological_focus"]
                focus_path = (
                    f"{base}.subsections[{subsection_index}]"
                    ".psychological_focus"
                )
                event_ids = {
                    event["event_id"] for event in subsection["key_events"]
                }
                beat_ids = {
                    beat_by_event_id[event_id]
                    for event_id in event_ids
                    if event_id in beat_by_event_id
                }
                ordered_beat_ids = [
                    mapping["beat_id"]
                    for mapping in trace_section["beat_event_mappings"]
                    if mapping["event_id"] in event_ids
                ]
                expected_dynamic_ids = [
                    dynamic_id
                    for dynamic_id in guidance["source_dynamic_ids"]
                    if beat_ids.intersection(
                        dynamic_by_id[dynamic_id]["source_beat_ids"]
                    )
                ]
                expected_change_dynamic_ids = list(
                    dict.fromkeys(
                        dynamic_id
                        for active_beat_id in ordered_beat_ids
                        for dynamic_id in _completed_dynamic_ids_for_beat(
                            scene=scene,
                            beat_id=active_beat_id,
                            dynamic_by_id=dynamic_by_id,
                        )
                    )
                )
                _check_focus(
                    add=add,
                    path=focus_path,
                    scene=scene,
                    focus=focus,
                    expected_dynamic_ids=expected_dynamic_ids,
                    expected_change_dynamic_ids=(
                        expected_change_dynamic_ids
                    ),
                    beat_character_ids=[
                        state["character_id"]
                        for state in subsection["character_states"]
                    ],
                    dynamic_by_id=dynamic_by_id,
                    realized_changes=realized_changes,
                    realized_onsets=realized_onsets,
                )

    for scene in scenes["scenes"]:
        guidance = scene["interaction_guidance"]
        if (
            guidance["conversation_onset"] is not None
            and realized_onsets[scene["scene_id"]] != 1
        ):
            add(
                "conversation_onset_realization_count",
                "chapters",
                (
                    "a scene-level conversation onset must appear in exactly "
                    "one matching subsection"
                ),
                scene["scene_id"],
            )
    for dynamic_id in completed_dynamic_ids:
        if realized_changes[dynamic_id] != 1:
            add(
                "psychological_change_realization_count",
                "chapters",
                (
                    "a completed scene dynamic's intended change must appear "
                    "in exactly one matching subsection"
                ),
                dynamic_id,
            )
    return tuple(issues)


def validate_outline_psychological_focus(
    *,
    dynamics: dict[str, Any],
    scenes: dict[str, Any],
    outline: dict[str, Any],
    traceability: dict[str, Any],
) -> None:
    issues = collect_outline_interaction_validation_issues(
        dynamics=dynamics,
        scenes=scenes,
        outline=outline,
        traceability=traceability,
    )
    if issues:
        raise OutlineInteractionValidationError(list(issues))


def _check_focus(
    *,
    add: Any,
    path: str,
    scene: dict[str, Any],
    focus: dict[str, Any],
    expected_dynamic_ids: list[str],
    expected_change_dynamic_ids: list[str],
    beat_character_ids: list[str],
    dynamic_by_id: dict[str, dict[str, Any]],
    realized_changes: dict[str, int],
    realized_onsets: dict[str, int],
) -> None:
    actual_dynamic_ids = focus["source_dynamic_ids"]
    if actual_dynamic_ids != expected_dynamic_ids:
        add(
            "psychological_focus_dynamic_mismatch",
            f"{path}.source_dynamic_ids",
            "subsection dynamics must match the dynamics active for its beats",
            scene["scene_id"],
        )
    local_character_ids = (
        set(beat_character_ids)
        & set(scene["participating_character_ids"])
    )
    expected_characters = list(
        dict.fromkeys(
            character_id
            for dynamic_id in expected_dynamic_ids
            for character_id in dynamic_by_id[dynamic_id][
                "participant_character_ids"
            ]
            if character_id in local_character_ids
        )
    )
    if focus["active_character_ids"] != expected_characters:
        add(
            "psychological_focus_character_mismatch",
            f"{path}.active_character_ids",
            "active characters must match the active dynamic participants",
            scene["scene_id"],
        )

    if not expected_dynamic_ids:
        nonempty_fields = {
            "source_dynamic_ids": actual_dynamic_ids,
            "active_character_ids": focus["active_character_ids"],
            "conversation_onset": focus["conversation_onset"],
            "surface_conflict": focus["surface_conflict"],
            "underlying_conflict": focus["underlying_conflict"],
            "protected_self_images": focus["protected_self_images"],
            "active_misreadings": focus["active_misreadings"],
            "unspoken_material": focus["unspoken_material"],
            "intended_change": focus["intended_change"],
        }
        if focus["expression_channel"] != "none" or any(
            value not in ([], None) for value in nonempty_fields.values()
        ):
            add(
                "inactive_psychological_focus_contains_content",
                path,
                "a subsection without an active dynamic must use an empty focus",
                scene["scene_id"],
            )
        return

    if focus["expression_channel"] == "none":
        add(
            "active_psychological_focus_without_expression",
            f"{path}.expression_channel",
            "an active psychological focus requires an expression channel",
            scene["scene_id"],
        )
    if (
        focus["conversation_onset"] is not None
        and focus["conversation_onset"]
        != scene["interaction_guidance"]["conversation_onset"]
    ):
        add(
            "psychological_focus_onset_mismatch",
            f"{path}.conversation_onset",
            "subsection onset must match the parent scene onset",
            scene["scene_id"],
        )
    if focus["conversation_onset"] is not None:
        realized_onsets[scene["scene_id"]] += 1
    if (
        scene["interaction_guidance"]["interaction_mode"] == "nonverbal"
        and focus["expression_channel"] != "nonverbal"
    ):
        add(
            "nonverbal_focus_channel_mismatch",
            f"{path}.expression_channel",
            "nonverbal scene guidance must remain nonverbal in the subsection",
            scene["scene_id"],
        )
    active_characters = set(focus["active_character_ids"])
    for field in (
        "protected_self_images",
        "active_misreadings",
        "unspoken_material",
    ):
        invalid = {
            item["character_id"]
            for item in focus[field]
            if item["character_id"] not in active_characters
        }
        if invalid:
            add(
                "psychological_statement_character_mismatch",
                f"{path}.{field}",
                f"psychological statements target inactive characters: {sorted(invalid)}",
                sorted(invalid)[0],
            )
    allowed_unspoken = set(
        scene["interaction_guidance"]["exposure_boundary"][
            "must_remain_unspoken"
        ]
    )
    invalid_unspoken = {
        item["statement"]
        for item in focus["unspoken_material"]
        if item["statement"] not in allowed_unspoken
    }
    if invalid_unspoken:
        add(
            "psychological_focus_invents_unspoken_material",
            f"{path}.unspoken_material",
            "subsection unspoken material must come from the scene exposure boundary",
            scene["scene_id"],
        )
    if focus["intended_change"] is not None:
        if (
            focus["intended_change"]
            != scene["interaction_guidance"]["intended_change"]
        ):
            add(
                "psychological_focus_change_mismatch",
                f"{path}.intended_change",
                "subsection intended change must match its parent scene",
                scene["scene_id"],
            )
        if not expected_change_dynamic_ids:
            add(
                "psychological_focus_change_wrong_subsection",
                f"{path}.intended_change",
                (
                    "an intended change may appear only at the final source "
                    "beat of a dynamic completed by the parent scene"
                ),
                scene["scene_id"],
            )
        for dynamic_id in expected_change_dynamic_ids:
            realized_changes[dynamic_id] += 1
