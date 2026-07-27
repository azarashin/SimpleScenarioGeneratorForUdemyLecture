from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True, slots=True)
class StorySceneValidationIssue:
    code: str
    path: str
    message: str
    entity_id: str | None = None
    severity: str = "error"


class StorySceneValidationError(ValueError):
    def __init__(self, issues: list[StorySceneValidationIssue]) -> None:
        if not issues:
            raise ValueError(
                "StorySceneValidationError requires at least one issue"
            )
        self.issues = tuple(issues)
        details = "; ".join(
            f"{issue.code} at {issue.path}: {issue.message}"
            for issue in issues
        )
        super().__init__(
            f"Story scene validation failed ({len(issues)} issue(s)): "
            f"{details}"
        )


def collect_story_scene_validation_issues(
    *,
    beats: dict[str, Any],
    plot: dict[str, Any],
    design: dict[str, Any],
    scenes: dict[str, Any],
) -> tuple[StorySceneValidationIssue, ...]:
    issues: list[StorySceneValidationIssue] = []
    beat_ids = [item["beat_id"] for item in beats["beats"]]
    beat_set = set(beat_ids)
    beat_by_id = {item["beat_id"]: item for item in beats["beats"]}
    order = {beat_id: index for index, beat_id in enumerate(plot["main_beat_ids"])}
    if scenes["plot_id"] != plot["plot_id"]:
        issues.append(StorySceneValidationIssue("plot_id_mismatch", "plot_id", "plot_id must match story-plot", scenes["plot_id"]))
    scene_ids: set[str] = set()
    assigned: list[str] = []
    realized_functions: Counter[tuple[str, str]] = Counter()
    previous_position = -1
    for scene_index, scene in enumerate(scenes["scenes"]):
        scene_id = scene["scene_id"]
        if scene_id in scene_ids:
            issues.append(StorySceneValidationIssue("duplicate_scene_id", f"scenes[{scene_index}].scene_id", "scene_id is duplicated", scene_id))
        scene_ids.add(scene_id)
        realization_ids = [
            item["beat_id"] for item in scene["beat_realizations"]
        ]
        if realization_ids != scene["included_beat_ids"]:
            issues.append(
                StorySceneValidationIssue(
                    "beat_realization_mismatch",
                    f"scenes[{scene_index}].beat_realizations",
                    "beat_realizations must match included_beat_ids in order",
                    scene_id,
                )
            )
        positions: list[int] = []
        for ref_index, realization in enumerate(scene["beat_realizations"]):
            beat_id = realization["beat_id"]
            assigned.append(beat_id)
            if beat_id not in beat_set:
                issues.append(StorySceneValidationIssue("unknown_beat_reference", f"scenes[{scene_index}].beat_realizations[{ref_index}].beat_id", "scene references an unknown beat", beat_id))
            elif beat_id in order:
                positions.append(order[beat_id])
                required_functions = set(beat_by_id[beat_id]["scene_functions"])
                active_character_ids = {
                    state["character_id"]
                    for state in beat_by_id[beat_id]["character_states"]
                } & set(scene["participating_character_ids"])
                if not active_character_ids:
                    issues.append(
                        StorySceneValidationIssue(
                            "beat_realization_without_active_character",
                            f"scenes[{scene_index}].beat_realizations[{ref_index}]",
                            (
                                "scene must include at least one character whose "
                                "moment state belongs to the realized beat"
                            ),
                            beat_id,
                        )
                    )
                for function_index, scene_function in enumerate(
                    realization["scene_functions"]
                ):
                    realized_functions[(beat_id, scene_function)] += 1
                    if scene_function not in required_functions:
                        issues.append(
                            StorySceneValidationIssue(
                                "undeclared_scene_function",
                                (
                                    f"scenes[{scene_index}].beat_realizations"
                                    f"[{ref_index}].scene_functions[{function_index}]"
                                ),
                                "scene realizes a function not required by the beat",
                                beat_id,
                            )
                        )
        if positions != sorted(positions):
            issues.append(StorySceneValidationIssue("scene_beat_order_conflict", f"scenes[{scene_index}].included_beat_ids", "beats inside a scene contradict plot order", scene_id))
        if positions and positions[0] < previous_position:
            issues.append(StorySceneValidationIssue("scene_order_conflict", f"scenes[{scene_index}]", "scene order contradicts plot order", scene_id))
        if positions:
            previous_position = positions[-1]
    for beat_id in beat_ids:
        if beat_id not in assigned:
            issues.append(StorySceneValidationIssue("unassigned_beat", "scenes", "reviewed beat is not assigned to a scene", beat_id))
        beat = beat_by_id[beat_id]
        for scene_function in beat["scene_functions"]:
            count = realized_functions[(beat_id, scene_function)]
            if count == 0:
                issues.append(
                    StorySceneValidationIssue(
                        "unrealized_scene_function",
                        "scenes",
                        "required beat scene function is not assigned to a scene",
                        beat_id,
                    )
                )
            elif count > 1:
                issues.append(
                    StorySceneValidationIssue(
                        "duplicate_scene_function_realization",
                        "scenes",
                        "a beat scene function is realized more than once",
                        beat_id,
                    )
                )
    for requirement in design["scene_assembly_requirements"]:
        missing = set(requirement["beat_ids"]) - set(assigned)
        if missing:
            issues.append(StorySceneValidationIssue("assembly_requirement_missing_beat", "scene_assembly_requirements", "scene assembly requirement references an unassigned beat", sorted(missing)[0]))
    scene_types = [scene["scene_type"] for scene in scenes["scenes"]]
    exposition = scene_types.count("exposition")
    if scene_types and exposition / len(scene_types) > 0.2:
        issues.append(StorySceneValidationIssue("exposition_ratio", "scenes", "exposition scenes exceed 20 percent", severity="warning"))
    for index in range(len(scene_types) - 2):
        if len(set(scene_types[index:index + 3])) == 1:
            issues.append(StorySceneValidationIssue("repeated_scene_type", f"scenes[{index}:{index + 3}]", "same scene_type occurs three times consecutively", severity="warning"))
    locations = [scene["setting"]["location_id"] for scene in scenes["scenes"]]
    for index in range(len(locations) - 2):
        if len(set(locations[index:index + 3])) == 1:
            issues.append(StorySceneValidationIssue("repeated_location", f"scenes[{index}:{index + 3}]", "same location occurs three times consecutively", severity="warning"))
    return tuple(issues)


def validate_story_scenes(
    *,
    beats: dict[str, Any],
    plot: dict[str, Any],
    design: dict[str, Any],
    scenes: dict[str, Any],
) -> tuple[StorySceneValidationIssue, ...]:
    issues = collect_story_scene_validation_issues(
        beats=beats, plot=plot, design=design, scenes=scenes
    )
    errors = [issue for issue in issues if issue.severity == "error"]
    if errors:
        raise StorySceneValidationError(errors)
    return tuple(issue for issue in issues if issue.severity == "warning")
