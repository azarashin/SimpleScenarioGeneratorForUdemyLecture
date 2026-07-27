from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True, slots=True)
class StoryChapterValidationIssue:
    code: str
    path: str
    message: str
    entity_id: str | None = None


class StoryChapterValidationError(ValueError):
    def __init__(self, issues: list[StoryChapterValidationIssue]) -> None:
        if not issues:
            raise ValueError(
                "StoryChapterValidationError requires at least one issue"
            )
        self.issues = tuple(issues)
        details = "; ".join(
            f"{issue.code} at {issue.path}: {issue.message}"
            for issue in issues
        )
        super().__init__(
            f"Story chapter validation failed ({len(issues)} issue(s)): "
            f"{details}"
        )


def collect_story_chapter_validation_issues(
    *,
    plot: dict[str, Any],
    scenes: dict[str, Any],
    chapters: dict[str, Any],
    structure_settings: dict[str, Any] | None = None,
) -> tuple[StoryChapterValidationIssue, ...]:
    issues: list[StoryChapterValidationIssue] = []
    scene_ids = [scene["scene_id"] for scene in scenes["scenes"]]
    scene_set = set(scene_ids)
    order = {scene_id: index for index, scene_id in enumerate(scene_ids)}
    if chapters["plot_id"] != plot["plot_id"]:
        issues.append(StoryChapterValidationIssue("plot_id_mismatch", "plot_id", "plot_id must match story-plot", chapters["plot_id"]))
    chapter_ids: set[str] = set()
    assigned: list[str] = []
    previous_position = -1
    chapter_items = chapters["chapters"]
    settings = structure_settings or {}
    max_chapters = settings.get("max_chapter_count")
    if max_chapters is not None and len(chapter_items) > int(max_chapters):
        issues.append(
            StoryChapterValidationIssue(
                "max_chapter_count_exceeded",
                "chapters",
                f"chapter count exceeds configured maximum {max_chapters}",
            )
        )
    for chapter_index, chapter in enumerate(chapter_items):
        chapter_id = chapter["chapter_id"]
        if chapter_id in chapter_ids:
            issues.append(StoryChapterValidationIssue("duplicate_chapter_id", f"chapters[{chapter_index}].chapter_id", "chapter_id is duplicated", chapter_id))
        chapter_ids.add(chapter_id)
        max_scenes = settings.get("max_scenes_per_chapter")
        if (
            max_scenes is not None
            and len(chapter["included_scene_ids"]) > int(max_scenes)
        ):
            issues.append(
                StoryChapterValidationIssue(
                    "max_scenes_per_chapter_exceeded",
                    f"chapters[{chapter_index}].included_scene_ids",
                    f"scene count exceeds configured maximum {max_scenes}",
                    chapter_id,
                )
            )
        positions: list[int] = []
        for ref_index, scene_id in enumerate(chapter["included_scene_ids"]):
            assigned.append(scene_id)
            if scene_id not in scene_set:
                issues.append(StoryChapterValidationIssue("unknown_scene_reference", f"chapters[{chapter_index}].included_scene_ids[{ref_index}]", "chapter references an unknown scene", scene_id))
            else:
                positions.append(order[scene_id])
        if positions != sorted(positions):
            issues.append(StoryChapterValidationIssue("chapter_scene_order_conflict", f"chapters[{chapter_index}].included_scene_ids", "scenes inside a chapter contradict story order", chapter_id))
        if positions and positions[0] <= previous_position:
            issues.append(StoryChapterValidationIssue("chapter_order_conflict", f"chapters[{chapter_index}]", "chapter order contradicts story order", chapter_id))
        if positions:
            previous_position = positions[-1]
        is_final = chapter_index == len(chapter_items) - 1
        if is_final and chapter["next_chapter_cause"] is not None:
            issues.append(StoryChapterValidationIssue("final_chapter_has_next_cause", f"chapters[{chapter_index}].next_chapter_cause", "final chapter must not create another chapter", chapter_id))
        if not is_final and chapter["next_chapter_cause"] is None:
            issues.append(StoryChapterValidationIssue("missing_next_chapter_cause", f"chapters[{chapter_index}].next_chapter_cause", "non-final chapter requires a next cause", chapter_id))
    counts = Counter(assigned)
    for scene_id in scene_ids:
        if counts[scene_id] == 0:
            issues.append(StoryChapterValidationIssue("unassigned_scene", "chapters", "reviewed scene is not assigned to a chapter", scene_id))
        elif counts[scene_id] > 1:
            issues.append(StoryChapterValidationIssue("duplicate_scene_assignment", "chapters", "reviewed scene is assigned to multiple chapters", scene_id))
    return tuple(issues)


def validate_story_chapters(
    *,
    plot: dict[str, Any],
    scenes: dict[str, Any],
    chapters: dict[str, Any],
    structure_settings: dict[str, Any] | None = None,
) -> None:
    issues = list(
        collect_story_chapter_validation_issues(
            plot=plot,
            scenes=scenes,
            chapters=chapters,
            structure_settings=structure_settings,
        )
    )
    if issues:
        raise StoryChapterValidationError(issues)
