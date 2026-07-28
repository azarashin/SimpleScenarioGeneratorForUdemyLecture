from __future__ import annotations

import hashlib
import json
from copy import deepcopy
from pathlib import Path
from typing import Any, Callable

from .errors import ConsistencyCheckError, is_non_retryable_provider_error
from .body_interaction_validation import (
    validate_body_interaction_realization,
)
from .input_normalization import normalize_story_rules
from .prose_metadata_validation import (
    PRODUCTION_NOTE_PROMPT_CONTRACT,
    find_production_note_leakage,
    validate_no_production_notes,
)
from .scenario_quality import ScenarioBodyQualityChecker
from .scenario_validators import (
    StructuralBudgetValidator,
    aggregate_structural_budget_ratios,
)
from .text_generation import (
    _scenario_section_response_schema,
    generate_json_with_optional_timeout,
)
from .types import Step, StepContext, StepResult


class OutlineReviewUnitExhausted(RuntimeError):
    """Raised after one outline review unit has exhausted feedback retries."""


class SectionReviewUnitExhausted(RuntimeError):
    """Raised after one section review unit has exhausted local retries."""


SECTION_END_STATE_AUTHORITY_CONTRACT = (
    "\n- SECTION OUTLINE is authoritative about this section's temporal boundary. "
    "For each subsection, start_state is already true before its prose and end_state "
    "plus planned_state_updates.resulting_state_summary define how far the prose may "
    "advance. Do not preview, execute, or report a later section's state change. When "
    "a broad key-event description conflicts with the more specific end_state, "
    "intended_change.observable_evidence, or resulting_state_summary, obey those "
    "specific fields. Likewise, do not reject a current required event as a duplicate "
    "solely because PREVIOUS REVIEWED SECTION accidentally previewed it; repair the "
    "boundary according to the current and previous section outlines."
)


def _review_report_schema() -> dict[str, Any]:
    return {
        "type": "object",
        "required": ["passed", "score", "repair_scope", "findings"],
        "additionalProperties": False,
        "properties": {
            "passed": {"type": "boolean"},
            "score": {"type": "integer", "minimum": 0, "maximum": 100},
            "repair_scope": {
                "type": "string",
                "enum": ["none", "local", "section", "outline"],
            },
            "findings": {
                "type": "array",
                "items": {
                    "type": "object",
                    "required": [
                        "severity",
                        "category",
                        "block_ids",
                        "problem",
                        "repair_instruction",
                    ],
                    "additionalProperties": False,
                    "properties": {
                        "severity": {
                            "type": "string",
                            "enum": ["info", "warning", "critical"],
                        },
                        "category": {"type": "string", "minLength": 1},
                        "block_ids": {
                            "type": "array",
                            "items": {"type": "string", "minLength": 1},
                        },
                        "problem": {"type": "string", "minLength": 1},
                        "repair_instruction": {"type": "string", "minLength": 1},
                    },
                },
            },
        },
    }


def _inline_common_refs(schema: dict[str, Any], schemas_dir: Path) -> dict[str, Any]:
    common = json.loads((schemas_dir / "common.schema.json").read_text(encoding="utf-8"))

    def visit(value: Any, local_defs: dict[str, Any]) -> Any:
        if isinstance(value, list):
            return [visit(item, local_defs) for item in value]
        if not isinstance(value, dict):
            return value
        ref = value.get("$ref")
        common_prefix = "common.schema.json#/$defs/"
        local_prefix = "#/$defs/"
        if isinstance(ref, str) and ref.startswith(common_prefix):
            replacement = deepcopy(common["$defs"][ref[len(common_prefix) :]])
            replacement.update(
                {
                    key: visit(item, local_defs)
                    for key, item in value.items()
                    if key != "$ref"
                }
            )
            return visit(replacement, common.get("$defs", {}))
        if isinstance(ref, str) and ref.startswith(local_prefix):
            replacement = deepcopy(local_defs[ref[len(local_prefix) :]])
            replacement.update(
                {
                    key: visit(item, local_defs)
                    for key, item in value.items()
                    if key != "$ref"
                }
            )
            return visit(replacement, local_defs)
        if isinstance(ref, str) and "#/$defs/" in ref:
            schema_name, definition_name = ref.split("#/$defs/", 1)
            external = json.loads(
                (schemas_dir / schema_name).read_text(encoding="utf-8")
            )
            external_defs = external.get("$defs", {})
            replacement = deepcopy(external_defs[definition_name])
            replacement.update(
                {
                    key: visit(item, local_defs)
                    for key, item in value.items()
                    if key != "$ref"
                }
            )
            return visit(replacement, external_defs)
        result = {
            key: visit(item, local_defs)
            for key, item in value.items()
            if key not in {"$schema", "$id", "$defs"}
        }
        properties = result.get("properties")
        if isinstance(properties, dict):
            result["required"] = list(properties)
            result["additionalProperties"] = False
        return result

    return visit(schema, schema.get("$defs", {}))


class ReviewOutlineStep(Step):
    name = "step-02-review-outline"
    schema_name = "step-02-review-outline.schema.json"
    input_keys = ("scenario_idea", "character_profiles", "scenario_outline")

    def run(self, context: StepContext) -> StepResult:
        schemas_dir = Path(__file__).resolve().parent.parent / "schemas"
        outline_schema = json.loads(
            (schemas_dir / "scenario-outline.schema.json").read_text(encoding="utf-8")
        )
        api_outline_schema = _inline_common_refs(outline_schema, schemas_dir)
        story_plan_schema = api_outline_schema["properties"]["story_plan"]
        chapter_schema = api_outline_schema["properties"]["chapters"]["items"]
        plan_response_schema = {
            "type": "object",
            "required": ["review_report", "story_plan"],
            "additionalProperties": False,
            "properties": {
                "review_report": _review_report_schema(),
                "story_plan": story_plan_schema,
            },
        }
        shared_input = context.shared_data["input"]
        profiles = context.shared_data["character_profiles"]
        draft_outline = context.shared_data["scenario_outline"]
        plan_prompt = (
            "Design and review the global story ledger before prose generation.\n"
            "This is a repair step, not a rejection-only audit. Generic placeholders, empty "
            "planning ledgers, and missing concrete story details are defects you MUST repair in "
            "the returned story_plan. Return passed=true after making all repairs that can be "
            "derived from PLANNING INPUT and CHARACTER PROFILES. Set "
            "passed=false only for a genuine contradiction in those authoritative inputs that "
            "cannot be resolved without a human decision.\n\n"
            f"PLANNING INPUT\n{json.dumps(shared_input, ensure_ascii=False, indent=2)}\n\n"
            f"CHARACTER PROFILES\n{json.dumps(profiles, ensure_ascii=False, indent=2)}\n\n"
            f"DRAFT OUTLINE EVENT MAP\n{json.dumps(self._event_map(draft_outline), ensure_ascii=False, indent=2)}\n\n"
            "Inventory every continuing plot thread, planted clue and payoff, and character "
            "arc. Use only event IDs from DRAFT OUTLINE EVENT MAP. Open/plant/turn events must "
            "precede resolve/payoff events. Cover the complete story, not only early chapters."
        )
        plan_data, plan_metrics = self._generate_review_unit(
            context=context,
            unit_key="story-plan",
            prompt=plan_prompt,
            response_schema=plan_response_schema,
            response_name="scenario_story_plan_review",
            transform=lambda data: self._validated_story_plan(data),
        )
        reports = [plan_data["review_report"]]
        story_plan = plan_data["value"]
        reviewed_chapters: list[dict[str, Any]] = []
        prompts = [plan_prompt]
        input_tokens = plan_metrics["input_tokens"]
        output_tokens = plan_metrics["output_tokens"]
        last_model = plan_metrics["model"]

        chapter_response_schema = {
            "type": "object",
            "required": ["review_report", "chapter"],
            "additionalProperties": False,
            "properties": {
                "review_report": _review_report_schema(),
                "chapter": chapter_schema,
            },
        }
        for draft_chapter in draft_outline["chapters"]:
            chapter_no = draft_chapter["chapter_no"]
            previous_reviewed_chapter = (
                reviewed_chapters[-1] if reviewed_chapters else None
            )
            prior_reviewed_chapters = tuple(reviewed_chapters)
            chapter_prompt = self._chapter_prompt(
                shared_input=shared_input,
                profiles=profiles,
                story_plan=story_plan,
                previous_chapter=previous_reviewed_chapter,
                draft_chapter=draft_chapter,
            )
            chapter_data, chapter_metrics = self._generate_review_unit(
                context=context,
                unit_key=f"chapter-{chapter_no:03d}",
                prompt=chapter_prompt,
                response_schema=chapter_response_schema,
                response_name=f"scenario_outline_chapter_{chapter_no}_review",
                transform=lambda data, draft=draft_chapter, number=chapter_no,
                prior=prior_reviewed_chapters: (
                    self._validated_chapter(data, draft, number, prior)
                ),
            )
            reviewed_chapters.append(chapter_data["value"])
            reports.append(chapter_data["review_report"])
            prompts.append(chapter_prompt)
            input_tokens += chapter_metrics["input_tokens"]
            output_tokens += chapter_metrics["output_tokens"]
            last_model = chapter_metrics["model"]

        reviewed_outline = {
            "title": shared_input["scenario_idea"]["title"],
            "logline": shared_input["scenario_idea"]["premise"],
            "story_plan": story_plan,
            "location_catalog": self._build_location_catalog(reviewed_chapters),
            "chapters": reviewed_chapters,
        }
        reviewed_outline = self._align_plan_transitions(reviewed_outline)
        report = self._aggregate_reports(reports)
        combined_prompt = "\n\n--- NEXT OUTLINE REVIEW UNIT ---\n\n".join(prompts)
        return StepResult(
            output={
                "scenario_outline": reviewed_outline,
                "outline_review_report": report,
            },
            prompt=combined_prompt,
            prompt_version="v2",
            prompt_hash=hashlib.sha256(combined_prompt.encode("utf-8")).hexdigest(),
            model=last_model,
            temperature=context.config.temperature_for(self.name),
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            metadata={"review_unit_count": len(prompts)},
        )

    @staticmethod
    def _event_map(outline: dict[str, Any]) -> list[dict[str, Any]]:
        return [
            {
                "chapter_no": chapter["chapter_no"],
                "section_no": section["section_no"],
                "event_ids": [event["event_id"] for event in section["key_events"]],
            }
            for chapter in outline["chapters"]
            for section in chapter["sections"]
        ]

    @staticmethod
    def _align_plan_transitions(outline: dict[str, Any]) -> dict[str, Any]:
        """Place thread/clue lifecycle IDs at their authoritative ledger events."""
        aligned = deepcopy(outline)
        updates_by_event: dict[str, dict[str, Any]] = {}
        arc_characters = {
            arc["character_id"] for arc in aligned["story_plan"]["character_arcs"]
        }
        arc_descriptions: dict[str, list[str]] = {
            character_id: [] for character_id in arc_characters
        }
        for chapter in aligned["chapters"]:
            for section in chapter["sections"]:
                for subsection in section.get("subsections", []):
                    updates = subsection["planned_state_updates"]
                    updates["opened_thread_ids"] = []
                    updates["resolved_thread_ids"] = []
                    updates["planted_clue_ids"] = []
                    updates["paid_off_clue_ids"] = []
                    for change in updates["character_arc_changes"]:
                        character_id = change["character_id"]
                        if character_id in arc_descriptions:
                            arc_descriptions[character_id].append(
                                change["description"]
                            )
                    updates["character_arc_changes"] = [
                        change
                        for change in updates["character_arc_changes"]
                        if change["character_id"] not in arc_characters
                    ]
                    for event in subsection["key_events"]:
                        updates_by_event[event["event_id"]] = updates

        for thread in aligned["story_plan"]["plot_threads"]:
            open_updates = updates_by_event.get(thread["open_event_id"])
            if open_updates is None:
                raise ValueError(
                    f"Plot thread {thread['thread_id']} references unknown open event "
                    f"{thread['open_event_id']}"
                )
            open_updates["opened_thread_ids"].append(
                thread["thread_id"]
            )
            if thread["resolve_event_id"] is not None:
                resolve_updates = updates_by_event.get(thread["resolve_event_id"])
                if resolve_updates is None:
                    raise ValueError(
                        f"Plot thread {thread['thread_id']} references unknown resolve "
                        f"event {thread['resolve_event_id']}"
                    )
                resolve_updates["resolved_thread_ids"].append(thread["thread_id"])
        for clue in aligned["story_plan"]["foreshadowing"]:
            plant_updates = updates_by_event.get(clue["plant_event_id"])
            payoff_updates = updates_by_event.get(clue["payoff_event_id"])
            if plant_updates is None or payoff_updates is None:
                raise ValueError(
                    f"Foreshadow {clue['clue_id']} references an unknown plant or "
                    "payoff event"
                )
            plant_updates["planted_clue_ids"].append(
                clue["clue_id"]
            )
            payoff_updates["paid_off_clue_ids"].append(
                clue["clue_id"]
            )
        for arc in aligned["story_plan"]["character_arcs"]:
            descriptions = arc_descriptions[arc["character_id"]]
            for index, event_id in enumerate(arc["turning_event_ids"]):
                turning_updates = updates_by_event.get(event_id)
                if turning_updates is None:
                    raise ValueError(
                        f"Character arc {arc['character_id']} references unknown turning "
                        f"event {event_id}"
                    )
                description = (
                    descriptions[index]
                    if index < len(descriptions)
                    else (
                        f"{arc['character_id']} changes from {arc['initial_state']} "
                        f"toward {arc['final_state']}."
                    )
                )
                turning_updates["character_arc_changes"].append(
                    {
                        "character_id": arc["character_id"],
                        "description": description,
                    }
                )
        return aligned

    @staticmethod
    def _require_passed(report: dict[str, Any], unit: str) -> None:
        if report["passed"]:
            return
        problems = "; ".join(item["problem"] for item in report["findings"])
        raise ValueError(f"Reviewed {unit} still has unresolved issues: {problems}")

    @classmethod
    def _validated_story_plan(cls, data: dict[str, Any]) -> dict[str, Any]:
        cls._require_passed(data["review_report"], "global story plan")
        return data["story_plan"]

    @classmethod
    def _validated_chapter(
        cls,
        data: dict[str, Any],
        draft: dict[str, Any],
        chapter_no: int,
        prior_chapters: tuple[dict[str, Any], ...] = (),
    ) -> dict[str, Any]:
        cls._require_passed(data["review_report"], f"chapter {chapter_no}")
        chapter = cls._restore_chapter_identity(data["chapter"], draft)
        cls._normalize_chapter_presence_history(chapter, prior_chapters)
        cls._validate_chapter_participation(chapter)
        previous_chapter = prior_chapters[-1] if prior_chapters else None
        cls._normalize_chapter_elapsed_times(chapter, previous_chapter)
        cls._validate_chapter_timeline(chapter, previous_chapter)
        cls._validate_chapter_character_transitions(chapter, prior_chapters)
        data["chapter"] = deepcopy(chapter)
        return chapter

    @classmethod
    def _validate_chapter_character_transitions(
        cls,
        chapter: dict[str, Any],
        prior_chapters: tuple[dict[str, Any], ...] = (),
    ) -> None:
        """Reject impossible participant movement before caching a reviewed chapter."""
        character_last_end: dict[str, int] = {}
        for historical_chapter in (*prior_chapters, chapter):
            for section in historical_chapter["sections"]:
                relation = section["scene_time"].get(
                    "temporal_relation", "after_previous"
                )
                if relation in {"flashback", "flashforward"}:
                    continue
                scene_start = cls._scene_start_minutes(section["scene_time"])
                scene_end = (
                    scene_start + section["scene_time"]["duration_minutes"]
                )
                for entry in section["participant_presence"]:
                    character_id = entry["character_id"]
                    prior_end = character_last_end.get(character_id)
                    if (
                        historical_chapter is chapter
                        and prior_end is not None
                        and scene_start - prior_end
                        < entry["required_transition_minutes"]
                    ):
                        raise ConsistencyCheckError(
                            f"Consistency check failed: character {character_id} "
                            "lacks required transition time at chapter "
                            f"{chapter['chapter_no']} section {section['section_no']}"
                        )
                    character_last_end[character_id] = scene_end

    @classmethod
    def _normalize_chapter_presence_history(
        cls,
        chapter: dict[str, Any],
        prior_chapters: tuple[dict[str, Any], ...] = (),
    ) -> None:
        """Normalize identity and exact prior locations from authoritative history."""
        introduced: set[str] = set()
        last_in_person_locations: dict[str, tuple[str, str]] = {}
        last_in_person_end: dict[str, int] = {}
        locations_by_description: dict[str, str] = {}

        for prior_chapter in prior_chapters:
            for section in prior_chapter["sections"]:
                location_id = section.get("scene_location_id")
                if location_id is None:
                    location_id = cls._legacy_location_id(section["scene_location"])
                    section["scene_location_id"] = location_id
                locations_by_description.setdefault(
                    section["scene_location"], location_id
                )
                scene_end = (
                    cls._scene_start_minutes(section["scene_time"])
                    + section["scene_time"]["duration_minutes"]
                )
                for entry in section["participant_presence"]:
                    character_id = entry["character_id"]
                    introduced.add(character_id)
                    if entry["presence_mode"] == "in_person":
                        last_in_person_locations[character_id] = (
                            location_id,
                            section["scene_location"],
                        )
                        last_in_person_end[character_id] = scene_end

        for section in chapter["sections"]:
            scene_location_id = section.get("scene_location_id")
            if scene_location_id is None:
                scene_location_id = locations_by_description.get(
                    section["scene_location"]
                ) or cls._legacy_location_id(section["scene_location"])
                section["scene_location_id"] = scene_location_id
            locations_by_description.setdefault(
                section["scene_location"], scene_location_id
            )
            scene_start = cls._scene_start_minutes(section["scene_time"])
            scene_end = scene_start + section["scene_time"]["duration_minutes"]
            participant_ids = section["participating_characters"]
            presence_by_id = {
                entry["character_id"]: entry
                for entry in section["participant_presence"]
            }
            if (
                len(presence_by_id) == len(section["participant_presence"])
                and set(presence_by_id) == set(participant_ids)
            ):
                section["participant_presence"] = [
                    presence_by_id[character_id]
                    for character_id in participant_ids
                ]

            for entry in section["participant_presence"]:
                character_id = entry["character_id"]
                is_first_appearance = character_id not in introduced
                entry["first_appearance"] = is_first_appearance
                if is_first_appearance:
                    entry["location_status_before"] = "not_introduced"
                    entry["location_before"] = None
                    entry["location_before_id"] = None
                elif entry["location_status_before"] == "not_introduced":
                    previous_location_data = last_in_person_locations.get(character_id)
                    if previous_location_data is None:
                        entry["location_status_before"] = "unknown"
                        entry["location_before"] = None
                        entry["location_before_id"] = None
                    else:
                        previous_location_id, previous_location = (
                            previous_location_data
                        )
                        entry["location_status_before"] = "known"
                        entry["location_before"] = previous_location
                        entry["location_before_id"] = previous_location_id
                        if (
                            entry["presence_mode"] == "in_person"
                            and previous_location_id != scene_location_id
                            and entry["required_transition_minutes"] == 0
                        ):
                            available = scene_start - last_in_person_end.get(
                                character_id, scene_start
                            )
                            if available > 0:
                                entry["required_transition_minutes"] = min(
                                    30, available
                                )
                elif entry["location_status_before"] == "known":
                    previous_location_data = last_in_person_locations.get(character_id)
                    if previous_location_data is not None:
                        previous_location_id, previous_location = previous_location_data
                        entry["location_before"] = previous_location
                        entry["location_before_id"] = previous_location_id
                        if (
                            entry["presence_mode"] == "in_person"
                            and previous_location_id != scene_location_id
                            and entry["required_transition_minutes"] == 0
                        ):
                            available = scene_start - last_in_person_end.get(
                                character_id, scene_start
                            )
                            if available > 0:
                                entry["required_transition_minutes"] = min(
                                    30, available
                                )
                elif entry["location_before"] is not None:
                    entry["location_before"] = None
                    entry["location_before_id"] = None
                else:
                    entry["location_before_id"] = None

                introduced.add(character_id)
                if entry["presence_mode"] == "in_person":
                    last_in_person_locations[character_id] = (
                        scene_location_id,
                        section["scene_location"],
                    )
                    last_in_person_end[character_id] = scene_end

    @staticmethod
    def _legacy_location_id(description: str) -> str:
        digest = hashlib.sha256(description.strip().encode("utf-8")).hexdigest()[:12]
        return f"loc-legacy-{digest}"

    @classmethod
    def _build_location_catalog(
        cls, chapters: list[dict[str, Any]]
    ) -> list[dict[str, Any]]:
        catalog: dict[str, dict[str, Any]] = {}
        for chapter in chapters:
            for section in chapter["sections"]:
                location_id = section["scene_location_id"]
                description = section["scene_location"]
                catalog.setdefault(
                    location_id,
                    {
                        "location_id": location_id,
                        "name": description.split("。", 1)[0],
                        "description": description,
                        "parent_location_id": None,
                    },
                )
        return list(catalog.values())

    @staticmethod
    def _validate_chapter_participation(chapter: dict[str, Any]) -> None:
        """Reject invalid review units before they are cached."""
        for section in chapter["sections"]:
            participants = set(section["participating_characters"])
            presence_ids = {
                entry["character_id"] for entry in section["participant_presence"]
            }
            if presence_ids != participants:
                missing = sorted(participants - presence_ids)
                extra = sorted(presence_ids - participants)
                raise ValueError(
                    f"Reviewed chapter {chapter['chapter_no']} section "
                    f"{section['section_no']} participant_presence mismatch; "
                    f"missing={missing}, extra={extra}"
                )
            for link in section["causal_links"]:
                absent_actors = sorted(
                    set(link["actor_character_ids"]) - participants
                )
                if absent_actors:
                    raise ValueError(
                        f"Reviewed chapter {chapter['chapter_no']} section "
                        f"{section['section_no']} causal link {link['event_id']} has "
                        f"actors who are not scene participants: {absent_actors}. "
                        "Add each acting character to participating_characters and "
                        "participant_presence; use presence_mode=remote when appropriate."
                    )

    @classmethod
    def _validate_chapter_timeline(
        cls,
        chapter: dict[str, Any],
        previous_chapter: dict[str, Any] | None = None,
    ) -> None:
        """Validate scene-time arithmetic before caching a reviewed chapter."""
        previous_section = None
        if previous_chapter is not None:
            previous_section = previous_chapter["sections"][-1]

        for section in chapter["sections"]:
            scene_time = section["scene_time"]
            scene_start = cls._scene_start_minutes(scene_time)
            relation = scene_time["temporal_relation"]

            if previous_section is None:
                if scene_time["elapsed_since_previous_minutes"] != 0:
                    raise ValueError(
                        "Reviewed chapter 1 section 1 must have zero "
                        "elapsed_since_previous_minutes"
                    )
            else:
                previous_time = previous_section["scene_time"]
                previous_start = cls._scene_start_minutes(previous_time)
                previous_end = previous_start + previous_time["duration_minutes"]
                if relation in {"after_previous", "continuous", "flashforward"}:
                    gap = scene_start - previous_end
                    if gap < 0:
                        raise ValueError(
                            f"Reviewed chapter {chapter['chapter_no']} section "
                            f"{section['section_no']} starts before the previous scene ends"
                        )
                    if scene_time["elapsed_since_previous_minutes"] != gap:
                        raise ValueError(
                            f"Reviewed chapter {chapter['chapter_no']} section "
                            f"{section['section_no']} elapsed_since_previous_minutes "
                            f"must be {gap}, measured from the previous scene end"
                        )
                    if gap < scene_time["minimum_elapsed_since_previous_minutes"]:
                        raise ValueError(
                            f"Reviewed chapter {chapter['chapter_no']} section "
                            f"{section['section_no']} does not allow its required "
                            "minimum elapsed time"
                        )
                    if relation == "continuous" and (
                        gap != 0
                        or section["scene_location"]
                        != previous_section["scene_location"]
                    ):
                        raise ValueError(
                            f"Reviewed chapter {chapter['chapter_no']} section "
                            f"{section['section_no']} continuous scene must begin "
                            "immediately at the same location"
                        )
                elif relation == "parallel":
                    offset = scene_start - previous_start
                    if (
                        offset < 0
                        or scene_time["elapsed_since_previous_minutes"] != offset
                    ):
                        raise ValueError(
                            f"Reviewed chapter {chapter['chapter_no']} section "
                            f"{section['section_no']} parallel elapsed time must be "
                            f"{offset}, measured from the previous scene start"
                        )

                if scene_time["requires_overnight_gap"]:
                    previous_end_day = previous_end // (24 * 60) + 1
                    if scene_time["day"] <= previous_end_day:
                        raise ValueError(
                            f"Reviewed chapter {chapter['chapter_no']} section "
                            f"{section['section_no']} requires an overnight gap but "
                            "remains on the same day"
                        )

            if (
                scene_time["minimum_elapsed_since_previous_minutes"] > 0
                or scene_time["requires_overnight_gap"]
            ) and not (scene_time["constraint_reason"] or "").strip():
                raise ValueError(
                    f"Reviewed chapter {chapter['chapter_no']} section "
                    f"{section['section_no']} must explain its time constraint"
                )
            previous_section = section

    @classmethod
    def _normalize_chapter_elapsed_times(
        cls,
        chapter: dict[str, Any],
        previous_chapter: dict[str, Any] | None = None,
    ) -> None:
        """Recompute elapsed time, which is derived rather than creative data."""
        previous_section = None
        if previous_chapter is not None:
            previous_section = previous_chapter["sections"][-1]

        for section in chapter["sections"]:
            scene_time = section["scene_time"]
            if previous_section is None:
                scene_time["elapsed_since_previous_minutes"] = 0
            else:
                previous_time = previous_section["scene_time"]
                previous_start = cls._scene_start_minutes(previous_time)
                scene_start = cls._scene_start_minutes(scene_time)
                relation = scene_time["temporal_relation"]
                if relation in {"after_previous", "continuous", "flashforward"}:
                    previous_end = (
                        previous_start + previous_time["duration_minutes"]
                    )
                    gap = scene_start - previous_end
                    if gap >= 0:
                        scene_time["elapsed_since_previous_minutes"] = gap
                elif relation == "parallel":
                    offset = scene_start - previous_start
                    if offset >= 0:
                        scene_time["elapsed_since_previous_minutes"] = offset
            previous_section = section

    @staticmethod
    def _scene_start_minutes(scene_time: dict[str, Any]) -> int:
        hour, minute = (
            int(part) for part in scene_time["start_time"].split(":")
        )
        return (scene_time["day"] - 1) * 24 * 60 + hour * 60 + minute

    def _generate_review_unit(
        self,
        *,
        context: StepContext,
        unit_key: str,
        prompt: str,
        response_schema: dict[str, Any],
        response_name: str,
        transform: Callable[[dict[str, Any]], Any],
    ) -> tuple[dict[str, Any], dict[str, Any]]:
        """Retry and checkpoint one review unit with its exact validation feedback."""
        fingerprint = hashlib.sha256(
            json.dumps(
                {
                    "prompt": prompt,
                    "model": context.config.text_generation.model,
                    "schema": response_schema,
                },
                ensure_ascii=False,
                sort_keys=True,
            ).encode("utf-8")
        ).hexdigest()
        checkpoint_dir = Path(context.artifacts_dir) / "outline-review-units"
        checkpoint_path = checkpoint_dir / f"{unit_key}.json"
        checkpoint_failure_reason = ""
        if checkpoint_path.exists() and not context.force:
            try:
                checkpoint = json.loads(checkpoint_path.read_text(encoding="utf-8"))
                if checkpoint.get("fingerprint") == fingerprint:
                    data = checkpoint["response"]
                    value = transform(data)
                    context.trace_logger.log(
                        {
                            "run_id": context.run_id,
                            "step": self.name,
                            "event": "outline_review_unit_checkpoint_loaded",
                            "unit": unit_key,
                        }
                    )
                    return {
                        "review_report": data["review_report"],
                        "value": value,
                    }, {
                        "input_tokens": 0,
                        "output_tokens": 0,
                        "model": context.config.text_generation.model,
                    }
            except (
                KeyError,
                OSError,
                TypeError,
                ValueError,
                json.JSONDecodeError,
            ) as exc:
                checkpoint_failure_reason = str(exc)
                context.trace_logger.log(
                    {
                        "run_id": context.run_id,
                        "step": self.name,
                        "event": "outline_review_unit_checkpoint_rejected",
                        "unit": unit_key,
                        "failure_reason": str(exc),
                    }
                )

        strategy = context.config.retry_strategy
        phases = ["initial"]
        phases.extend("short_retry" for _ in range(strategy.short_retries))
        phases.extend(
            "prompt_revision" for _ in range(strategy.prompt_revision_retries)
        )
        if strategy.fallback_enabled:
            phases.append("fallback")
        failure_reason = checkpoint_failure_reason
        input_tokens = 0
        output_tokens = 0
        for attempt, phase in enumerate(phases, start=1):
            attempt_prompt = prompt
            if failure_reason:
                attempt_prompt += (
                    "\n\nPREVIOUS ATTEMPT VALIDATION FAILURE\n"
                    f"{failure_reason}\n\n"
                    "Correct this exact failure. Return the complete requested unit, not a "
                    "partial patch or summary. Recount every required array before responding."
                )
            context.trace_logger.log(
                {
                    "run_id": context.run_id,
                    "step": self.name,
                    "event": "outline_review_unit_started",
                    "unit": unit_key,
                    "unit_attempt": attempt,
                    "retry_phase": phase,
                    "previous_failure_reason": failure_reason or None,
                }
            )
            try:
                response = generate_json_with_optional_timeout(
                    context.text_generation_provider,
                    prompt=attempt_prompt,
                    model=context.config.text_generation.model,
                    temperature=context.config.temperature_for(self.name),
                    response_schema=response_schema,
                    response_name=response_name,
                    timeout_seconds=(
                        context.config.text_generation.timeout_override_for(
                            self.name
                        )
                    ),
                )
                input_tokens += response.input_tokens or 0
                output_tokens += response.output_tokens or 0
                value = transform(response.data)
            except Exception as exc:  # noqa: BLE001
                if is_non_retryable_provider_error(exc):
                    raise
                failure_reason = str(exc)
                context.trace_logger.log(
                    {
                        "run_id": context.run_id,
                        "step": self.name,
                        "event": "outline_review_unit_failed",
                        "unit": unit_key,
                        "unit_attempt": attempt,
                        "retry_phase": phase,
                        "failure_reason": failure_reason,
                    }
                )
                continue

            checkpoint_dir.mkdir(parents=True, exist_ok=True)
            checkpoint_temp = checkpoint_path.with_suffix(".tmp")
            checkpoint_temp.write_text(
                json.dumps(
                    {"fingerprint": fingerprint, "response": response.data},
                    ensure_ascii=False,
                    indent=2,
                ),
                encoding="utf-8",
            )
            checkpoint_temp.replace(checkpoint_path)
            context.trace_logger.log(
                {
                    "run_id": context.run_id,
                    "step": self.name,
                    "event": "outline_review_unit_succeeded",
                    "unit": unit_key,
                    "unit_attempt": attempt,
                    "retry_phase": phase,
                }
            )
            return {
                "review_report": response.data["review_report"],
                "value": value,
            }, {
                "input_tokens": input_tokens,
                "output_tokens": output_tokens,
                "model": response.model,
            }

        raise OutlineReviewUnitExhausted(
            f"Outline review unit {unit_key} exhausted {len(phases)} attempts. "
            f"Last error: {failure_reason}"
        )

    def retry_phase_for_error(self, error: Exception) -> str | None:
        if isinstance(error, (OutlineReviewUnitExhausted, ConsistencyCheckError)):
            return "none"
        return None

    @staticmethod
    def _chapter_prompt(
        *,
        shared_input: dict[str, Any],
        profiles: list[dict[str, Any]],
        story_plan: dict[str, Any],
        previous_chapter: dict[str, Any] | None,
        draft_chapter: dict[str, Any],
    ) -> str:
        return (
            "Review and REWRITE exactly one scenario chapter before prose generation.\n"
            "This is a repair step, not a rejection-only audit. Rewrite every generic "
            "placeholder into a concrete, causally connected story event. Return passed=true "
            "after repairing all issues derivable from the authoritative inputs. Set "
            "passed=false only for an irreconcilable input contradiction.\n\n"
            f"PLANNING INPUT\n{json.dumps(shared_input, ensure_ascii=False, indent=2)}\n\n"
            f"CHARACTER PROFILES\n{json.dumps(profiles, ensure_ascii=False, indent=2)}\n\n"
            f"GLOBAL STORY PLAN\n{json.dumps(story_plan, ensure_ascii=False, indent=2)}\n\n"
            f"PREVIOUS REVIEWED CHAPTER\n{json.dumps(previous_chapter, ensure_ascii=False, indent=2)}\n\n"
            f"DRAFT CHAPTER\n{json.dumps(draft_chapter, ensure_ascii=False, indent=2)}\n\n"
            "Return this chapter only. Preserve its chapter number, every section and "
            "subsection count, all ordering, and every event_id. Preserve valid character "
            "IDs. For every key event, populate exactly one causal_links entry that states "
            "who acts (actor_character_ids and actor_description), what action they take, "
            "who or what is affected (target_character_ids, target_description, and "
            "affected_object), why it happens (causal_origin and earlier cause_event_ids), "
            "and the observable outcome. Use prior_event only with one or more strictly earlier "
            "event IDs. Use character_decision, external_trigger, or background_condition when "
            "an event begins a new causal chain, and make that origin concrete rather than "
            "leaving the event unmotivated. Actors who act directly in the scene must be scene "
            "participants. Ensure each outcome becomes the next relevant start state or a "
            "planned state update; do not merely restate the event description. Give every "
            "section a chapter-specific purpose and every subsection a "
            "distinct start state, irreversible state change, resulting state, and handoff. "
            "Populate planned_state_updates so every GLOBAL STORY PLAN thread opening, "
            "resolution, clue plant, clue payoff, and character turning point assigned to "
            "this chapter appears at its declared event ID. Ensure the first state follows "
            "PREVIOUS REVIEWED CHAPTER and later states never replay completed scenes. Do "
            "not invent an extra central case when PLANNING INPUT assigns cases to chapters. "
            "Obey every scenario_idea.story_rules item that applies to outline generation. "
            "Assign each section exactly one treatment_type: scene for a continuous dramatic "
            "scene, scene_and_montage for a central scene plus compressed surrounding events, "
            "or chronology for concise timeline treatment. Do not copy treatment definitions "
            "back into story_rules. "
            "Character timing does not need to follow an original work or the order of the "
            "input source, but introductions must feel narratively earned. Introduce major "
            "characters gradually as the story needs them instead of assembling them all at "
            "the opening for convenience. Give every section a concrete scene_location, "
            "and a stable scene_location_id beginning with loc-. Reuse the same ID whenever "
            "the physical place is the same even if the prose description changes. Use a new "
            "ID only for a genuinely different place. Set each known location_before_id to "
            "the exact ID of that character's last in-person location; names and descriptions "
            "are display text, not identity. "
            "scene_activity describing what is currently happening, and scene_phase describing "
            "the scene's narrative stage rather than merely its topic. Give every section a "
            "scene_time using story-relative day and 24-hour start_time. Estimate a realistic "
            "duration_minutes and explain it in duration_basis. Make elapsed_since_previous_minutes "
            "match the actual gap after the previous scene ends, and set a defensible "
            "minimum_elapsed_since_previous_minutes for travel, investigation, treatment, sleep, "
            "analysis, hearings, or other work that cannot happen instantly. Set "
            "requires_overnight_gap when the story must cross into a later day, and explain every "
            "nonzero minimum or overnight requirement in constraint_reason. Use continuous only "
            "for an immediate continuation, parallel only for a genuinely simultaneous scene, "
            "and flashback or flashforward only for an intentional chronology break. Do not "
            "compress incompatible travel or long-running tasks into the same day. Give every section "
            "a participant_presence entry for every participating character. Use "
            "location_status_before=not_introduced only at a character's first appearance; "
            "otherwise distinguish a known prior location from an unknown current location. "
            "Use unknown only when an earlier event genuinely makes the character's whereabouts "
            "untracked; do not use it merely to avoid planning a transition. "
            "Use presence_mode=remote for calls, transmissions, memories, or other participation "
            "that does not put the character physically at scene_location. The entry_explanation "
            "must state how an in-person character arrived or remained there, or how a remote "
            "character connects to the scene. For every participant, define a distinct "
            "scene_role, a concrete current_activity compatible with scene_activity, and a "
            "participation_status of active, observing, waiting, or incapacitated. Do not make "
            "every attendee active by default: only characters who directly advance the current "
            "event should be active, while others must have a credible non-speaking or supporting "
            "activity. Before placing a character in "
            "participating_characters, establish that character's first appearance in this "
            "or an earlier event. Give each first appearance and first direct conversation a "
            "clear story purpose, a reason the character is present, and enough context for "
            "the audience to understand the current relationship. If already-acquainted "
            "characters speak at their first on-page meeting, establish or reveal why they "
            "meet and what their relationship is before or during that event. Repair any "
            "premature participation, unexplained meeting, or relationship assumed before "
            "its introduction. A character may be foreshadowed by name or reputation before "
            "appearing, but that alone does not make the character a scene participant. When "
            "a known location differs from scene_location, include a plausible movement, "
            "summons, or meeting transition before the character participates in person. Record "
            "the minimum plausible movement or preparation time in required_transition_minutes; "
            "it must fit between that character's previous scene and this one."
        )

    @staticmethod
    def _restore_chapter_identity(
        reviewed: dict[str, Any], draft: dict[str, Any]
    ) -> dict[str, Any]:
        """Restore structural IDs and reject incomplete chapter responses."""
        restored = deepcopy(reviewed)
        if len(restored["sections"]) != len(draft["sections"]):
            raise ValueError(
                f"Reviewed chapter {draft['chapter_no']} returned "
                f"{len(restored['sections'])} sections; expected {len(draft['sections'])}"
            )
        restored["chapter_no"] = draft["chapter_no"]
        for reviewed_section, draft_section in zip(
            restored["sections"], draft["sections"], strict=True
        ):
            reviewed_section["section_no"] = draft_section["section_no"]
            draft_subsections = draft_section.get("subsections", [])
            reviewed_subsections = reviewed_section.get("subsections", [])
            if len(reviewed_subsections) != len(draft_subsections):
                raise ValueError(
                    f"Reviewed chapter {draft['chapter_no']} section "
                    f"{draft_section['section_no']} returned {len(reviewed_subsections)} "
                    f"subsections; expected {len(draft_subsections)}"
                )
            if len(reviewed_section["key_events"]) != len(
                draft_section["key_events"]
            ):
                raise ValueError(
                    f"Reviewed chapter {draft['chapter_no']} section "
                    f"{draft_section['section_no']} changed the event count"
                )
            if len(reviewed_section["causal_links"]) != len(
                draft_section["causal_links"]
            ):
                raise ValueError(
                    f"Reviewed chapter {draft['chapter_no']} section "
                    f"{draft_section['section_no']} changed the causal link count"
                )
            for reviewed_event, draft_event in zip(
                reviewed_section["key_events"],
                draft_section["key_events"],
                strict=True,
            ):
                reviewed_event["event_id"] = draft_event["event_id"]
            for reviewed_link, draft_link in zip(
                reviewed_section["causal_links"],
                draft_section["causal_links"],
                strict=True,
            ):
                reviewed_link["event_id"] = draft_link["event_id"]
            for reviewed_subsection, draft_subsection in zip(
                reviewed_subsections, draft_subsections, strict=True
            ):
                reviewed_subsection["subsection_no"] = draft_subsection[
                    "subsection_no"
                ]
                if len(reviewed_subsection["key_events"]) != len(
                    draft_subsection["key_events"]
                ):
                    raise ValueError(
                        f"Reviewed chapter {draft['chapter_no']} section "
                        f"{draft_section['section_no']} subsection "
                        f"{draft_subsection['subsection_no']} changed the event count"
                    )
                for reviewed_event, draft_event in zip(
                    reviewed_subsection["key_events"],
                    draft_subsection["key_events"],
                    strict=True,
                ):
                    reviewed_event["event_id"] = draft_event["event_id"]
                state_event_id = draft_subsection["state_change"]["event_id"]
                reviewed_subsection["state_change"] = deepcopy(
                    next(
                        event
                        for event in reviewed_subsection["key_events"]
                        if event["event_id"] == state_event_id
                    )
                )
        return restored

    @staticmethod
    def _aggregate_reports(reports: list[dict[str, Any]]) -> dict[str, Any]:
        scope_order = {"none": 0, "local": 1, "section": 2, "outline": 3}
        return {
            "passed": all(report["passed"] for report in reports),
            "score": min(report["score"] for report in reports),
            "repair_scope": max(
                (report["repair_scope"] for report in reports),
                key=scope_order.__getitem__,
            ),
            "findings": [
                finding
                for report in reports
                for finding in report["findings"]
            ],
        }

    @staticmethod
    def _restore_immutable_fields(
        outline: dict[str, Any], scenario_idea: dict[str, Any]
    ) -> dict[str, Any]:
        """Keep identity fields authoritative even if a reviewer paraphrases them."""
        restored = deepcopy(outline)
        restored["title"] = scenario_idea["title"]
        restored["logline"] = scenario_idea["premise"]
        return restored

    def requires_review_after_success(self, context: StepContext) -> bool:
        return context.config.scenario_review.require_human_review


class ReviewSectionsStep(Step):
    name = "step-04-review-sections"
    schema_name = "step-04-review-sections.schema.json"
    input_keys = ("scenario_idea", "character_profiles", "scenario_outline", "scenario_sections")

    def prepare_context(self, context: StepContext) -> None:
        normalize_story_rules(context.shared_data["input"]["scenario_idea"])

    def retry_phase_for_error(self, error: Exception) -> str | None:
        # A post-review consistency failure will reproduce the same full reviewed
        # output; repeating every section is expensive and provides no new feedback.
        if isinstance(
            error,
            (SectionReviewUnitExhausted, ConsistencyCheckError),
        ):
            return "none"
        return None

    def run(self, context: StepContext) -> StepResult:
        outline_by_location = {
            (chapter["chapter_no"], section["section_no"]): section
            for chapter in context.shared_data["scenario_outline"]["chapters"]
            for section in chapter["sections"]
        }
        section_response = _scenario_section_response_schema()
        response_schema = {
            "type": "object",
            "required": ["review_report", "scenario_sections"],
            "additionalProperties": False,
            "properties": {
                "review_report": _review_report_schema(),
                "scenario_sections": section_response["properties"]["scenario_sections"],
            },
        }
        reviewed: list[dict[str, Any]] = []
        reports: list[dict[str, Any]] = []
        prompts: list[str] = []
        input_tokens = 0
        output_tokens = 0
        for section in context.shared_data["scenario_sections"]:
            location = (section["chapter_no"], section["section_no"])
            outline_section = outline_by_location[location]
            previous_reviewed_section = reviewed[-1] if reviewed else None
            previous_outline_section = (
                outline_by_location[
                    (
                        previous_reviewed_section["chapter_no"],
                        previous_reviewed_section["section_no"],
                    )
                ]
                if previous_reviewed_section is not None
                else None
            )
            prompt = (
                "Review and repair one completed scenario section. Return exactly one revised section. "
                "The report must assess the revised section, and passed may be true only when no "
                "critical issue remains.\n\n"
                f"SCENARIO IDEA\n{json.dumps(context.shared_data['input']['scenario_idea'], ensure_ascii=False, indent=2)}\n\n"
                f"CHARACTER PROFILES\n{json.dumps(context.shared_data['character_profiles'], ensure_ascii=False, indent=2)}\n\n"
                f"SECTION OUTLINE\n{json.dumps(outline_section, ensure_ascii=False, indent=2)}\n\n"
                f"PREVIOUS SECTION OUTLINE\n{json.dumps(previous_outline_section, ensure_ascii=False, indent=2)}\n\n"
                f"PREVIOUS REVIEWED SECTION\n{json.dumps(previous_reviewed_section, ensure_ascii=False, indent=2)}\n\n"
                f"GENERATED SECTION\n{json.dumps(section, ensure_ascii=False, indent=2)}\n\n"
                "Check chronology and location continuity, speaker attribution, character voice, planning "
                "alignment, unauthorized events or characters, repeated actions and slogans, actual scene "
                "progress, internal instruction leakage, and domain plausibility. Correct every finding while "
                "checking that every SECTION OUTLINE planned_state_updates commitment becomes observable "
                "in the prose and durable changes are represented by state_updates. "
                "preserving chapter_no, section_no, section_title, required completed_event_ids, and globally "
                "unique block IDs. Preserve all durable state_updates facts unless the repair explicitly makes "
                "one invalid. Continue from PREVIOUS REVIEWED SECTION without resetting its outcome. Only "
                "report this section's SECTION OUTLINE event IDs in completed_event_ids; never copy completed "
                "event IDs from PREVIOUS REVIEWED SECTION. Preserve explained_concepts, "
                "demonstrated_claims, and forbidden_restatements as an anti-repetition "
                "ledger. Do not re-explain or restate an item recorded by the previous "
                "reviewed section. "
                "character IDs in the profiles may speak; render incidental NPC speech as "
                "narration unless that NPC has a profile. Audit every subsection's "
                "psychological_focus. Treat direct speech of unspoken_material and "
                "dialogue inside a nonverbal focus as critical structural defects. "
                "Treat a weak conversation onset, abrupt movement from entry_topic to "
                "underlying conflict, shallow psychological expression, premature "
                "disclosure that is not an exact boundary violation, or an unrealized "
                "misreading/self-image as warning-level findings unless a small local "
                "repair is clearly necessary. Warnings may remain when passed=true. "
                "Do not demand a dialogue count, fixed exchange sequence, greeting, "
                "small talk, or repeated objection. Do not merely describe the repair."
                f"{PRODUCTION_NOTE_PROMPT_CONTRACT}"
                f"{SECTION_END_STATE_AUTHORITY_CONTRACT}"
            )
            reviewed_section, report, metrics = self._review_section_unit(
                context=context,
                prompt=prompt,
                response_schema=response_schema,
                location=location,
                original_section=section,
                outline_section=outline_section,
                previous_outline_section=previous_outline_section,
                previous_reviewed_section=previous_reviewed_section,
            )
            reviewed.append(reviewed_section)
            reports.append(
                {"chapter_no": location[0], "section_no": location[1], "report": report}
            )
            prompts.append(prompt)
            input_tokens += metrics["input_tokens"]
            output_tokens += metrics["output_tokens"]
        combined_prompt = "\n\n--- NEXT SECTION REVIEW ---\n\n".join(prompts)
        return StepResult(
            output={"scenario_sections": reviewed, "section_review_reports": reports},
            prompt=combined_prompt,
            prompt_version="v1",
            prompt_hash=hashlib.sha256(combined_prompt.encode("utf-8")).hexdigest(),
            model=context.config.text_generation.model,
            temperature=context.config.temperature_for(self.name),
            input_tokens=input_tokens,
            output_tokens=output_tokens,
        )

    def _review_section_unit(
        self,
        *,
        context: StepContext,
        prompt: str,
        response_schema: dict[str, Any],
        location: tuple[int, int],
        original_section: dict[str, Any],
        outline_section: dict[str, Any],
        previous_outline_section: dict[str, Any] | None,
        previous_reviewed_section: dict[str, Any] | None,
    ) -> tuple[dict[str, Any], dict[str, Any], dict[str, int]]:
        unit_key = f"chapter-{location[0]:03d}-section-{location[1]:03d}"
        fingerprint = hashlib.sha256(
            json.dumps(
                {
                    "prompt": prompt,
                    "model": context.config.text_generation.model,
                    "schema": response_schema,
                },
                ensure_ascii=False,
                sort_keys=True,
            ).encode("utf-8")
        ).hexdigest()
        checkpoint_dir = Path(context.artifacts_dir) / "section-review-units"
        checkpoint_path = checkpoint_dir / f"{unit_key}.json"

        if checkpoint_path.exists() and not context.force:
            try:
                checkpoint = json.loads(checkpoint_path.read_text(encoding="utf-8"))
                if checkpoint.get("fingerprint") == fingerprint:
                    reviewed, report = self._validate_reviewed_section(
                        checkpoint["response"],
                        context=context,
                        location=location,
                        original_section=original_section,
                        outline_section=outline_section,
                        previous_reviewed_section=previous_reviewed_section,
                    )
                    context.trace_logger.log(
                        {
                            "run_id": context.run_id,
                            "step": self.name,
                            "event": "section_review_unit_checkpoint_loaded",
                            "unit": unit_key,
                        }
                    )
                    return reviewed, report, {"input_tokens": 0, "output_tokens": 0}
            except (
                KeyError,
                OSError,
                TypeError,
                ValueError,
                json.JSONDecodeError,
            ) as exc:
                context.trace_logger.log(
                    {
                        "run_id": context.run_id,
                        "step": self.name,
                        "event": "section_review_unit_checkpoint_rejected",
                        "unit": unit_key,
                        "failure_reason": str(exc),
                    }
                )

        audit_schema = {
            "type": "object",
            "required": ["review_report"],
            "additionalProperties": False,
            "properties": {"review_report": _review_report_schema()},
        }
        audit_prompt = (
            "Audit one completed scenario section without rewriting it. Return only "
            "review_report. Set passed=true and repair_scope=none when no critical "
            "defect requires changing the prose. Warnings may remain in findings. "
            "Set passed=false only when a concrete defect requires a prose or state "
            "repair, and identify its exact block_ids. Do not treat style preference "
            "or optional improvement as a critical defect.\n\n"
            f"SCENARIO IDEA\n{json.dumps(context.shared_data['input']['scenario_idea'], ensure_ascii=False, indent=2)}\n\n"
            f"CHARACTER PROFILES\n{json.dumps(context.shared_data['character_profiles'], ensure_ascii=False, indent=2)}\n\n"
            f"SECTION OUTLINE\n{json.dumps(outline_section, ensure_ascii=False, indent=2)}\n\n"
            f"PREVIOUS SECTION OUTLINE\n{json.dumps(previous_outline_section, ensure_ascii=False, indent=2)}\n\n"
            f"PREVIOUS REVIEWED SECTION\n{json.dumps(previous_reviewed_section, ensure_ascii=False, indent=2)}\n\n"
            f"SECTION TO AUDIT\n{json.dumps(original_section, ensure_ascii=False, indent=2)}"
            f"{PRODUCTION_NOTE_PROMPT_CONTRACT}"
            f"{SECTION_END_STATE_AUTHORITY_CONTRACT}"
            f"{self._section_prose_balance_contract(outline_section, original_section)}"
        )
        audit_response = generate_json_with_optional_timeout(
            context.text_generation_provider,
            prompt=audit_prompt,
            model=context.config.text_generation.model,
            temperature=context.config.temperature_for(self.name),
            response_schema=audit_schema,
            response_name=f"scenario_section_audit_{location[0]}_{location[1]}",
            timeout_seconds=(
                context.config.text_generation.timeout_override_for(self.name)
            ),
        )
        audit_report = self._merge_production_note_findings(
            audit_response.data["review_report"],
            section=original_section,
        )
        if audit_report["passed"]:
            reviewed, report = self._validate_reviewed_section(
                {
                    "review_report": audit_report,
                    "scenario_sections": [original_section],
                },
                context=context,
                location=location,
                original_section=original_section,
                outline_section=outline_section,
                previous_reviewed_section=previous_reviewed_section,
            )
            checkpoint_dir.mkdir(parents=True, exist_ok=True)
            temporary_path = checkpoint_path.with_suffix(".tmp")
            temporary_path.write_text(
                json.dumps(
                    {
                        "fingerprint": fingerprint,
                        "response": {
                            "review_report": report,
                            "scenario_sections": [reviewed],
                        },
                    },
                    ensure_ascii=False,
                    indent=2,
                ),
                encoding="utf-8",
            )
            temporary_path.replace(checkpoint_path)
            context.trace_logger.log(
                {
                    "run_id": context.run_id,
                    "step": self.name,
                    "event": "section_review_unit_audit_succeeded",
                    "unit": unit_key,
                }
            )
            return reviewed, report, {
                "input_tokens": audit_response.input_tokens or 0,
                "output_tokens": audit_response.output_tokens or 0,
            }

        strategy = context.config.retry_strategy
        phases = ["initial"]
        phases.extend("short_retry" for _ in range(strategy.short_retries))
        phases.extend(
            "prompt_revision" for _ in range(strategy.prompt_revision_retries)
        )
        if strategy.fallback_enabled:
            phases.append("fallback")
        failure_reason = "; ".join(
            finding["problem"] for finding in audit_report["findings"]
        )
        input_tokens = audit_response.input_tokens or 0
        output_tokens = audit_response.output_tokens or 0
        patch_schema = self._section_patch_response_schema()
        patch_prompt = self._section_patch_prompt(
            context=context,
            original_section=original_section,
            outline_section=outline_section,
            previous_reviewed_section=previous_reviewed_section,
            audit_report=audit_report,
            previous_outline_section=previous_outline_section,
        )
        for attempt, phase in enumerate(phases, start=1):
            attempt_prompt = patch_prompt
            if failure_reason:
                attempt_prompt += (
                    "\n\nPREVIOUS ATTEMPT VALIDATION FAILURE\n"
                    f"{failure_reason}\n\nCorrect this exact failure by returning a "
                    "new patch against the unchanged ORIGINAL SECTION. Do not return "
                    "the complete section."
                )
            context.trace_logger.log(
                {
                    "run_id": context.run_id,
                    "step": self.name,
                    "event": "section_review_unit_started",
                    "unit": unit_key,
                    "unit_attempt": attempt,
                    "retry_phase": phase,
                    "previous_failure_reason": failure_reason or None,
                }
            )
            try:
                response = generate_json_with_optional_timeout(
                    context.text_generation_provider,
                    prompt=attempt_prompt,
                    model=context.config.text_generation.model,
                    temperature=context.config.temperature_for(self.name),
                    response_schema=patch_schema,
                    response_name=f"scenario_section_patch_{location[0]}_{location[1]}",
                    timeout_seconds=(
                        context.config.text_generation.timeout_override_for(
                            self.name
                        )
                    ),
                )
                input_tokens += response.input_tokens or 0
                output_tokens += response.output_tokens or 0
                patched_section = self._apply_section_patch(
                    original_section=original_section,
                    patch_data=response.data,
                    audit_report=audit_report,
                )
                reviewed, report = self._validate_reviewed_section(
                    {
                        "review_report": response.data["review_report"],
                        "scenario_sections": [patched_section],
                    },
                    context=context,
                    location=location,
                    original_section=original_section,
                    outline_section=outline_section,
                    previous_reviewed_section=previous_reviewed_section,
                )
            except Exception as exc:  # noqa: BLE001
                if is_non_retryable_provider_error(exc):
                    raise
                failure_reason = str(exc)
                context.trace_logger.log(
                    {
                        "run_id": context.run_id,
                        "step": self.name,
                        "event": "section_review_unit_failed",
                        "unit": unit_key,
                        "unit_attempt": attempt,
                        "retry_phase": phase,
                        "failure_reason": failure_reason,
                    }
                )
                continue

            checkpoint_dir.mkdir(parents=True, exist_ok=True)
            temporary_path = checkpoint_path.with_suffix(".tmp")
            temporary_path.write_text(
                json.dumps(
                    {
                        "fingerprint": fingerprint,
                        "response": {
                            "review_report": report,
                            "scenario_sections": [reviewed],
                        },
                    },
                    ensure_ascii=False,
                    indent=2,
                ),
                encoding="utf-8",
            )
            temporary_path.replace(checkpoint_path)
            context.trace_logger.log(
                {
                    "run_id": context.run_id,
                    "step": self.name,
                    "event": "section_review_unit_succeeded",
                    "unit": unit_key,
                    "unit_attempt": attempt,
                    "retry_phase": phase,
                }
            )
            return reviewed, report, {
                "input_tokens": input_tokens,
                "output_tokens": output_tokens,
            }

        raise SectionReviewUnitExhausted(
            f"Section review unit {unit_key} exhausted {len(phases)} attempts. "
            f"Last error: {failure_reason}"
        )

    @staticmethod
    def _section_patch_response_schema() -> dict[str, Any]:
        section_schema = _scenario_section_response_schema()["properties"][
            "scenario_sections"
        ]["items"]
        block_schema = deepcopy(
            section_schema["properties"]["narrative_blocks"]["items"]
        )
        state_updates_schema = deepcopy(
            section_schema["properties"]["state_updates"]
        )
        state_updates_schema["required"] = [
            field
            for field in state_updates_schema["required"]
            if field != "completed_event_ids"
        ]
        state_updates_schema["properties"].pop("completed_event_ids")
        return {
            "type": "object",
            "required": [
                "review_report",
                "block_replacements",
                "state_updates",
            ],
            "additionalProperties": False,
            "properties": {
                "review_report": _review_report_schema(),
                "block_replacements": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "required": ["block_id", "replacement_blocks"],
                        "additionalProperties": False,
                        "properties": {
                            "block_id": {"type": "string", "minLength": 1},
                            "replacement_blocks": {
                                "type": "array",
                                "items": block_schema,
                            },
                        },
                    },
                },
                "state_updates": {
                    "anyOf": [state_updates_schema, {"type": "null"}]
                },
            },
        }

    @classmethod
    def _section_patch_prompt(
        cls,
        *,
        context: StepContext,
        original_section: dict[str, Any],
        outline_section: dict[str, Any],
        previous_reviewed_section: dict[str, Any] | None,
        audit_report: dict[str, Any],
        previous_outline_section: dict[str, Any] | None = None,
    ) -> str:
        return (
            "Repair a completed scenario section by returning a block-level patch. "
            "Never return or rewrite the complete section. The application preserves "
            "every original block that is not explicitly targeted.\n\n"
            f"AUDIT FINDINGS\n{json.dumps(audit_report, ensure_ascii=False, indent=2)}\n\n"
            f"SECTION OUTLINE\n{json.dumps(outline_section, ensure_ascii=False, indent=2)}\n\n"
            f"PREVIOUS SECTION OUTLINE\n{json.dumps(previous_outline_section, ensure_ascii=False, indent=2)}\n\n"
            f"PREVIOUS REVIEWED SECTION\n{json.dumps(previous_reviewed_section, ensure_ascii=False, indent=2)}\n\n"
            f"ORIGINAL SECTION\n{json.dumps(original_section, ensure_ascii=False, indent=2)}"
            f"{cls._section_size_contract(context, original_section)}\n\n"
            f"{cls._section_prose_balance_contract(outline_section, original_section)}\n\n"
            "PATCH RULES\n"
            "- block_replacements[].block_id must identify an existing ORIGINAL "
            "SECTION block cited by AUDIT FINDINGS.\n"
            "- replacement_blocks replaces only that block at the same position. "
            "Use an empty array only when the cited block must be deleted.\n"
            "- Preserve the target block_id when returning one corrected block. When "
            "splitting or adding turns, use globally unique IDs derived from it.\n"
            "- Do not include unchanged blocks in block_replacements.\n"
            "- state_updates is an application-owned durable-state contract that "
            "already passed generation validation. Always set state_updates to "
            "null. Repair the cited prose so the existing state change remains "
            "observable; do not redesign thread lifecycle, event evidence, or "
            "completed state.\n"
            "- The patched result must satisfy both size ranges and every outline, "
            "continuity, speaker, event, and state requirement.\n"
            "- review_report must assess the patched result and passed=true only when "
            "the audit findings are resolved."
            "\n- Preserve and repair SECTION OUTLINE.subsections[].psychological_focus. "
            "Never convert nonverbal focus into dialogue or directly speak "
            "unspoken_material. Repair conversation onset through the planned concrete "
            "context without adding filler or a fixed number of turns."
            f"{PRODUCTION_NOTE_PROMPT_CONTRACT}"
            f"{SECTION_END_STATE_AUTHORITY_CONTRACT}"
        )

    @staticmethod
    def _merge_production_note_findings(
        report: dict[str, Any],
        *,
        section: dict[str, Any],
    ) -> dict[str, Any]:
        """Keep leakage findings internal and force their prose to be repaired."""
        merged = deepcopy(report)
        issues = find_production_note_leakage(section)
        if not issues:
            return merged

        leaked_block_ids = list(
            dict.fromkeys(issue.block_id for issue in issues)
        )
        existing = next(
            (
                finding
                for finding in merged["findings"]
                if finding["category"] == "production_note_leakage"
            ),
            None,
        )
        if existing is None:
            merged["findings"].append(
                {
                    "severity": "critical",
                    "category": "production_note_leakage",
                    "block_ids": leaked_block_ids,
                    "problem": (
                        "Review or source-provenance commentary leaked into "
                        "audience-facing scenario prose."
                    ),
                    "repair_instruction": (
                        "Remove the production note from each cited block and "
                        "rewrite the remaining content as natural story prose. "
                        "Keep factual-boundary analysis in this finding only."
                    ),
                }
            )
        else:
            existing["severity"] = "critical"
            existing["block_ids"] = list(
                dict.fromkeys(
                    [*existing["block_ids"], *leaked_block_ids]
                )
            )
        merged["passed"] = False
        merged["score"] = min(merged["score"], 80)
        if merged["repair_scope"] == "none":
            merged["repair_scope"] = "local"
        return merged

    @staticmethod
    def _apply_section_patch(
        *,
        original_section: dict[str, Any],
        patch_data: dict[str, Any],
        audit_report: dict[str, Any],
    ) -> dict[str, Any]:
        replacements = patch_data["block_replacements"]
        replacement_ids = [item["block_id"] for item in replacements]
        if len(replacement_ids) != len(set(replacement_ids)):
            raise ConsistencyCheckError(
                "Section patch contains duplicate replacement block IDs"
            )

        original_ids = {
            block["block_id"] for block in original_section["narrative_blocks"]
        }
        unknown_ids = set(replacement_ids) - original_ids
        if unknown_ids:
            raise ConsistencyCheckError(
                f"Section patch targets unknown block IDs: {sorted(unknown_ids)}"
            )
        cited_ids = {
            block_id
            for finding in audit_report["findings"]
            for block_id in finding["block_ids"]
            if block_id in original_ids
        }
        uncited_ids = set(replacement_ids) - cited_ids
        if uncited_ids:
            raise ConsistencyCheckError(
                "Section patch targets blocks not cited by the audit: "
                f"{sorted(uncited_ids)}"
            )
        if not replacements and patch_data["state_updates"] is None:
            raise ConsistencyCheckError("Section patch does not contain any repair")

        reserved_ids = set(original_ids)
        replacements_by_id: dict[str, list[dict[str, Any]]] = {}
        for item in replacements:
            target_id = item["block_id"]
            normalized = deepcopy(item["replacement_blocks"])
            for index, block in enumerate(normalized):
                if index == 0:
                    block["block_id"] = target_id
                    continue
                suffix = index
                candidate = f"{target_id}-r{suffix:03d}"
                while candidate in reserved_ids:
                    suffix += 1
                    candidate = f"{target_id}-r{suffix:03d}"
                block["block_id"] = candidate
                reserved_ids.add(candidate)
            replacements_by_id[target_id] = normalized
        patched = deepcopy(original_section)
        patched_blocks: list[dict[str, Any]] = []
        for block in original_section["narrative_blocks"]:
            patched_blocks.extend(
                replacements_by_id.get(block["block_id"], [deepcopy(block)])
            )
        patched["narrative_blocks"] = patched_blocks
        # Section review repairs prose. The original state update has already
        # passed event-evidence, thread-lifecycle, and beat-first state
        # validation. Letting a reviewer replace it here can create a new state
        # transition without recomputing downstream scenario state.
        patched["state_updates"] = deepcopy(original_section["state_updates"])
        return patched

    @staticmethod
    def _section_size_contract(
        context: StepContext,
        original_section: dict[str, Any],
    ) -> str:
        body = context.config.scenario_body_generation
        completed_event_ids = original_section.get("state_updates", {}).get(
            "completed_event_ids"
        )
        subsection_count = (
            max(1, len(completed_event_ids))
            if completed_event_ids is not None
            else body.subsections_per_section
        )
        blocks = original_section["narrative_blocks"]
        original_characters = sum(
            not character.isspace()
            for block in blocks
            for character in str(block.get("text", ""))
        )
        min_characters = body.min_characters * subsection_count
        max_characters = body.max_characters * subsection_count
        return (
            "\n\nSECTION SIZE CONTRACT\n"
            f"The original accepted section has {original_characters} "
            "non-whitespace characters.\n"
            f"The reviewed section MUST contain {min_characters}-{max_characters} "
            "non-whitespace characters. Dialogue quantity is not a size target.\n"
            "Do not summarize, condense, or replace the section "
            "with a shorter retelling. Preserve the original narrative blocks unless "
            "a specific defect requires changing them, and make the smallest repair "
            "that resolves that defect. If no critical defect exists, return the "
            "GENERATED SECTION verbatim with a passing report.\n"
            "For repair_scope=local, list every existing block you change or remove in "
            "findings[].block_ids. Every existing block not cited there must be copied "
            "byte-for-byte, including block_id, type, text, and speaker_id. Give every "
            "new block a new globally unique block_id."
        )

    @staticmethod
    def _section_prose_balance_contract(
        outline_section: dict[str, Any],
        original_section: dict[str, Any],
    ) -> str:
        try:
            dialogue_ratio, narration_ratio = (
                aggregate_structural_budget_ratios(outline_section)
            )
        except ValueError:
            return ""

        dialogue_characters = sum(
            not character.isspace()
            for block in original_section["narrative_blocks"]
            if block["type"] == "dialogue"
            for character in block["text"]
        )
        narration_characters = sum(
            not character.isspace()
            for block in original_section["narrative_blocks"]
            if block["type"] == "narration"
            for character in block["text"]
        )
        total_characters = dialogue_characters + narration_characters
        original_dialogue_ratio = (
            dialogue_characters / total_characters
            if total_characters
            else 0.0
        )
        tolerance = StructuralBudgetValidator.ratio_tolerance
        return (
            "\n\nSECTION PROSE BALANCE CONTRACT\n"
            f"The complete section targets dialogue_ratio={dialogue_ratio:.2f} "
            f"and narration_ratio={narration_ratio:.2f}, each with tolerance "
            f"{tolerance:.2f}. The original section dialogue ratio is "
            f"{original_dialogue_ratio:.2f}.\n"
            "The repaired section must remain inside both ratio bands. Preserve "
            "dialogue blocks and psychologically motivated exchange unless a cited "
            "defect requires changing their content. A factual-boundary finding does "
            "not authorize converting all direct speech to narration. When removing "
            "a repeated exchange, replace it with new dialogue that realizes this "
            "section's own planned pressure, decision, consequence, or unresolved "
            "question; do not add filler or a prescribed number of turns."
        )

    def _validate_reviewed_section(
        self,
        data: dict[str, Any],
        *,
        context: StepContext,
        location: tuple[int, int],
        original_section: dict[str, Any],
        outline_section: dict[str, Any],
        previous_reviewed_section: dict[str, Any] | None,
        enforce_minimal_repair: bool = False,
    ) -> tuple[dict[str, Any], dict[str, Any]]:
        report = data["review_report"]
        if report["repair_scope"] == "outline" or not report["passed"]:
            problems = "; ".join(item["problem"] for item in report["findings"])
            raise ValueError(
                f"Reviewed section has unresolved issues at chapter {location[0]} "
                f"section {location[1]}: {problems}"
            )
        sections = data["scenario_sections"]
        if len(sections) != 1:
            raise ValueError("Section review must return exactly one scenario section")
        reviewed = self._restore_section_contract(
            sections[0],
            original_section=original_section,
            outline_section=outline_section,
        )
        if enforce_minimal_repair:
            reviewed = self._enforce_minimal_section_repair(
                original_section=original_section,
                reviewed_section=reviewed,
                report=report,
            )
        previous_block_ids = {
            block["block_id"]
            for block in (previous_reviewed_section or {}).get("narrative_blocks", [])
        }
        repeated = previous_block_ids.intersection(
            block["block_id"] for block in reviewed["narrative_blocks"]
        )
        if repeated:
            raise ConsistencyCheckError(
                f"reviewed section repeats previous block IDs: {sorted(repeated)}"
            )
        body = context.config.scenario_body_generation
        subsection_count = max(1, len(outline_section.get("subsections", [])))
        ScenarioBodyQualityChecker().check_section(
            generated_section=reviewed,
            outline_section=outline_section,
            valid_character_ids={
                profile["character_id"]
                for profile in context.shared_data["character_profiles"]
            },
            min_characters=body.min_characters * subsection_count,
            max_characters=body.max_characters * subsection_count,
            require_event_mentions=body.require_event_mentions,
        )
        validate_no_production_notes(reviewed)
        interaction_warnings = validate_body_interaction_realization(
            outline_section=outline_section,
            generated_section=reviewed,
        )
        existing_categories = {
            finding["category"] for finding in report["findings"]
        }
        for warning in interaction_warnings:
            if warning.code in existing_categories:
                continue
            report["findings"].append(
                {
                    "severity": "warning",
                    "category": warning.code,
                    "block_ids": [],
                    "problem": warning.message,
                    "repair_instruction": (
                        "Review the local expression channel and preserve the "
                        "planned psychology without adding filler dialogue."
                    ),
                }
            )
        return reviewed, report

    @staticmethod
    def _enforce_minimal_section_repair(
        *,
        original_section: dict[str, Any],
        reviewed_section: dict[str, Any],
        report: dict[str, Any],
    ) -> dict[str, Any]:
        findings = report["findings"]
        if not findings:
            return deepcopy(original_section)
        if report["repair_scope"] != "local":
            return reviewed_section

        cited_block_ids = {
            block_id
            for finding in findings
            for block_id in finding["block_ids"]
        }
        reviewed_by_id = {
            block["block_id"]: block
            for block in reviewed_section["narrative_blocks"]
        }
        changed_without_finding = []
        for original_block in original_section["narrative_blocks"]:
            block_id = original_block["block_id"]
            if block_id in cited_block_ids:
                continue
            if reviewed_by_id.get(block_id) != original_block:
                changed_without_finding.append(block_id)
        if changed_without_finding:
            raise ConsistencyCheckError(
                "Local section review changed or removed blocks not cited in "
                f"findings.block_ids: {sorted(changed_without_finding)}"
            )
        return reviewed_section

    @staticmethod
    def _restore_section_contract(
        reviewed_section: dict[str, Any],
        *,
        original_section: dict[str, Any],
        outline_section: dict[str, Any],
    ) -> dict[str, Any]:
        """Keep reviewer output bound to the section's immutable plan contract."""
        restored = deepcopy(reviewed_section)
        restored["chapter_no"] = original_section["chapter_no"]
        restored["section_no"] = original_section["section_no"]
        restored["section_title"] = original_section["section_title"]
        if "structure_metrics" in original_section:
            restored["structure_metrics"] = deepcopy(
                original_section["structure_metrics"]
            )
        restored["state_updates"] = deepcopy(original_section["state_updates"])
        return restored

    def requires_review_after_success(self, context: StepContext) -> bool:
        return context.config.scenario_review.require_human_review
