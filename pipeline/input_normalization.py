from __future__ import annotations

import json
import re
from typing import Any


def normalize_story_rules(scenario_idea: dict[str, Any]) -> None:
    """Upgrade legacy story-rule objects to the generic list contract."""
    target_length = scenario_idea.get("target_length")
    if isinstance(target_length, dict):
        target_length.pop("total_sections", None)
        for key in list(target_length):
            if target_length[key] is None:
                target_length.pop(key)
        if not target_length:
            scenario_idea.pop("target_length")
    elif target_length is None:
        scenario_idea.pop("target_length", None)
    rules = scenario_idea.get("story_rules")
    if rules is None or isinstance(rules, list):
        return
    if not isinstance(rules, dict):
        return

    category_by_key = {
        "intellectual_property_handling": "continuity",
        "employee_candidate_separation": "character_identity",
        "closure_timeline": "chronology",
    }
    normalized = []
    for key, details in rules.items():
        if key == "section_treatment_types":
            continue
        rule_id = re.sub(r"[^a-z0-9]+", "-", key.casefold()).strip("-")
        normalized.append(
            {
                "rule_id": rule_id or "legacy-rule",
                "category": category_by_key.get(key, "other"),
                "description": json.dumps(details, ensure_ascii=False, sort_keys=True),
                "applies_to": ["outline", "scenario_body"],
            }
        )
    scenario_idea["story_rules"] = normalized


def validate_structure_settings(
    scenario_idea: dict[str, Any],
    *,
    beat_first_enabled: bool,
) -> None:
    target = scenario_idea.get("target_length")
    if not beat_first_enabled:
        if not isinstance(target, dict) or not {
            "chapter_count",
            "sections_per_chapter",
        } <= set(target):
            raise ValueError(
                "fixed_structure requires target_length.chapter_count and "
                "target_length.sections_per_chapter"
            )
        return
    if target is None:
        return
    if not isinstance(target, dict):
        raise ValueError("target_length must be an object when provided")
    preferred = target.get("preferred_chapter_count")
    maximum = target.get("max_chapter_count")
    if (
        preferred is not None
        and maximum is not None
        and int(preferred) > int(maximum)
    ):
        raise ValueError(
            "preferred_chapter_count cannot exceed max_chapter_count"
        )
