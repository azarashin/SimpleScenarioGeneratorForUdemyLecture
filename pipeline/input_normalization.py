from __future__ import annotations

import json
import re
from typing import Any


def normalize_story_rules(scenario_idea: dict[str, Any]) -> None:
    """Upgrade legacy story-rule objects to the generic list contract."""
    target_length = scenario_idea.get("target_length")
    if isinstance(target_length, dict):
        target_length.pop("total_sections", None)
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
