from __future__ import annotations

from dataclasses import dataclass
import re
from typing import Any


@dataclass(frozen=True, slots=True)
class BodyInteractionValidationIssue:
    code: str
    path: str
    message: str
    entity_id: str | None = None
    severity: str = "error"


class BodyInteractionValidationError(ValueError):
    def __init__(self, issues: list[BodyInteractionValidationIssue]) -> None:
        if not issues:
            raise ValueError(
                "BodyInteractionValidationError requires at least one issue"
            )
        self.issues = tuple(issues)
        first = issues[0]
        suffix = (
            ""
            if len(issues) == 1
            else f" (and {len(issues) - 1} more issue(s))"
        )
        super().__init__(
            "Body interaction validation failed: "
            f"{first.code} at {first.path}: {first.message}{suffix}"
        )


def collect_body_interaction_validation_issues(
    *,
    outline_section: dict[str, Any],
    generated_section: dict[str, Any],
) -> tuple[BodyInteractionValidationIssue, ...]:
    issues: list[BodyInteractionValidationIssue] = []

    def add(
        code: str,
        path: str,
        message: str,
        entity_id: str | None = None,
        *,
        severity: str = "error",
    ) -> None:
        issues.append(
            BodyInteractionValidationIssue(
                code=code,
                path=path,
                message=message,
                entity_id=entity_id,
                severity=severity,
            )
        )

    subsections = outline_section.get("subsections", [])
    for subsection_index, subsection in enumerate(subsections):
        focus = subsection["psychological_focus"]
        blocks = _blocks_for_subsection(
            generated_section=generated_section,
            subsection_no=subsection["subsection_no"],
            subsection_count=len(subsections),
        )
        base = f"subsections[{subsection_index}].psychological_focus"
        dialogue_blocks = [
            block for block in blocks if block["type"] == "dialogue"
        ]
        if (
            focus["expression_channel"] == "nonverbal"
            and dialogue_blocks
        ):
            add(
                "nonverbal_focus_contains_dialogue",
                base,
                (
                    "a nonverbal psychological focus cannot be realized with "
                    "dialogue in its subsection"
                ),
                dialogue_blocks[0]["block_id"],
            )

        unspoken = {
            _normalize_text(item["statement"])
            for item in focus["unspoken_material"]
        }
        for block in dialogue_blocks:
            normalized_dialogue = _normalize_text(block["text"])
            disclosed = [
                statement
                for statement in unspoken
                if statement and statement in normalized_dialogue
            ]
            if disclosed:
                add(
                    "unspoken_material_spoken_directly",
                    f"narrative_blocks.{block['block_id']}",
                    (
                        "dialogue directly states material that the local "
                        "exposure boundary requires to remain unspoken"
                    ),
                    block["block_id"],
                )

        if (
            focus["expression_channel"] in {"dialogue", "mixed"}
            and focus["active_character_ids"]
            and not any(
                block["speaker_id"] in focus["active_character_ids"]
                for block in dialogue_blocks
            )
        ):
            add(
                "expected_dialogue_not_observed",
                base,
                (
                    "no active character speaks despite a dialogue-capable "
                    "expression channel; review whether nonverbal or internal "
                    "expression is more accurate"
                ),
                subsection["subsection_title"],
                severity="warning",
            )
    return tuple(issues)


def validate_body_interaction_realization(
    *,
    outline_section: dict[str, Any],
    generated_section: dict[str, Any],
) -> tuple[BodyInteractionValidationIssue, ...]:
    issues = collect_body_interaction_validation_issues(
        outline_section=outline_section,
        generated_section=generated_section,
    )
    errors = [issue for issue in issues if issue.severity == "error"]
    if errors:
        raise BodyInteractionValidationError(errors)
    return tuple(issue for issue in issues if issue.severity == "warning")


def _blocks_for_subsection(
    *,
    generated_section: dict[str, Any],
    subsection_no: int,
    subsection_count: int,
) -> list[dict[str, Any]]:
    blocks = generated_section["narrative_blocks"]
    if subsection_count == 1:
        return blocks
    prefix = (
        f"b-{generated_section['chapter_no']}-"
        f"{generated_section['section_no']}-{subsection_no}-"
    )
    return [
        block
        for block in blocks
        if block["block_id"].startswith(prefix)
    ]


def _normalize_text(value: str) -> str:
    return re.sub(r"\s+", "", value).casefold()
