from __future__ import annotations

import hashlib
from copy import deepcopy
from io import BytesIO
import json
from pathlib import Path
import re
from typing import Any

from PIL import Image
from jsonschema import Draft202012Validator

from .asset_manager import CharacterAssetResolver
from .artifact_loader import PipelineArtifactLoader
from .beat_first_state_validation import (
    validate_final_beat_first_state,
    validate_subsection_state_realization,
)
from .body_interaction_validation import (
    validate_body_interaction_realization,
)
from .character_image_prompt import CharacterImagePromptBuilder, EXPRESSION_CONCEPTS
from .consistency import PipelineConsistencyChecker
from .errors import ScenarioGenerationFallbackError
from .prompts import resolve_step_prompt
from .schema_validation import StepSchemaValidator
from .scenario_quality import (
    LocallyRepairableScenarioQualityError,
    ScenarioBodyQualityChecker,
)
from .scenario_state import (
    advance_scenario_state,
    create_initial_scenario_state,
    validate_scenario_state,
)
from .section_prompt import ScenarioSectionPromptBuilder
from .text_generation import generate_json_with_optional_timeout
from .html_templates import render_chapter_page, render_index_page, render_section_page
from .html_output import HtmlOutputWriter
from .html_validation import HtmlOutputValidator
from .input_normalization import normalize_story_rules, validate_structure_settings
from .types import Step, StepContext, StepResult


def _schema_validation_details(errors: list[Any]) -> str:
    return "; ".join(
        (
            f"{'.'.join(str(part) for part in error.path) or '<root>'}: "
            f"{error.message}"
        )
        for error in errors
    )


class GeneratePlanningInputStep(Step):
    name = "step-00-generate-planning-input"
    schema_name = "step-00-generate-planning-input.schema.json"
    input_keys = ("rough_idea",)

    def run(self, context: StepContext) -> StepResult:
        return self._run(context)

    def run_with_prompt_revision(
        self, context: StepContext, failure_reason: str
    ) -> StepResult:
        return self._run(context, failure_reason=failure_reason)

    def run_fallback(
        self, context: StepContext, failure_reason: str
    ) -> StepResult:
        return self._run(context, failure_reason=failure_reason)

    def _run(
        self,
        context: StepContext,
        *,
        failure_reason: str | None = None,
    ) -> StepResult:
        schema_path = (
            Path(__file__).resolve().parent.parent
            / "schemas"
            / "ai-pipeline-input.schema.json"
        )
        response_schema = json.loads(schema_path.read_text(encoding="utf-8"))
        # OpenAI Structured Outputs accepts only a subset of JSON Schema.
        # Keep the full artifact schema for local validation, while sending a
        # dereferenced strict-compatible form to the API.
        from .beat_first_steps import _dereference_schema, _strict_api_schema

        api_response_schema = _strict_api_schema(
            _dereference_schema(response_schema, response_schema)
        )
        generation_prompt = self._generation_prompt(
            context,
            response_schema=response_schema,
            failure_reason=failure_reason,
        )
        response = generate_json_with_optional_timeout(
            context.text_generation_provider,
            prompt=generation_prompt,
            model=context.config.text_generation.model,
            temperature=context.config.temperature_for(self.name),
            response_schema=api_response_schema,
            response_name="planning_input_generation",
            timeout_seconds=(
                context.config.text_generation.timeout_override_for(self.name)
            ),
        )
        errors = sorted(
            Draft202012Validator(response_schema).iter_errors(response.data),
            key=lambda error: list(error.path),
        )
        if errors:
            raise ValueError(
                "AI planning input schema validation failed "
                f"({len(errors)} issue(s)): "
                f"{_schema_validation_details(errors)}"
            )
        self._complete_expression_ranges(response.data)
        normalize_story_rules(response.data["scenario_idea"])
        validate_structure_settings(
            response.data["scenario_idea"],
            beat_first_enabled=context.config.beat_first_outline.enabled,
        )
        character_ids = [
            item["character_id"] for item in response.data["character_overviews"]
        ]
        if len(character_ids) != len(set(character_ids)):
            raise ValueError("AI planning input contains duplicate character IDs.")
        known_ids = set(character_ids)
        for character in response.data["character_overviews"]:
            character_id = character["character_id"]
            unknown_relationship_ids = {
                relationship["target_character_id"]
                for relationship in character["relationships"]
                if relationship["target_character_id"] not in known_ids
            }
            if unknown_relationship_ids:
                raise ValueError(
                    f"AI planning input character {character_id} references unknown "
                    f"character IDs: {sorted(unknown_relationship_ids)}"
                )
            emotion_range = set(character["emotion_range"])
            if "neutral" not in emotion_range:
                raise ValueError(
                    f"AI planning input character {character_id} emotion_range must "
                    "include neutral."
                )
        return StepResult(
            output={"input": response.data},
            prompt=generation_prompt,
            prompt_version="ai-v1",
            prompt_hash=hashlib.sha256(generation_prompt.encode("utf-8")).hexdigest(),
            model=response.model,
            temperature=context.config.temperature_for(self.name),
            input_tokens=response.input_tokens,
            output_tokens=response.output_tokens,
            metadata={"human_review_required": True},
        )

    def _generation_prompt(
        self,
        context: StepContext,
        *,
        response_schema: dict[str, Any],
        failure_reason: str | None,
    ) -> str:
        rough_idea = str(context.shared_data["rough_idea"]).strip()
        if not rough_idea:
            raise ValueError("The free-form scenario idea must not be empty.")
        structure_instruction = (
            "Use optional preferred_chapter_count, max_chapter_count, "
            "max_scenes_per_chapter, and target_total_length. Do not invent fixed "
            "chapter_count or sections_per_chapter."
            if context.config.beat_first_outline.enabled
            else "Generate fixed chapter_count and sections_per_chapter."
        )
        correction_instruction = (
            "\n\nCORRECTION REQUIRED\n"
            "The previous response failed validation for this exact reason:\n"
            f"{failure_reason}\n"
            "Correct that failure while preserving all valid planning details."
            if failure_reason
            else ""
        )
        return (
            "Convert the following free-form scenario idea into a concrete planning input "
            "for a scenario generation pipeline. Preserve explicit user intent and fill only "
            "missing details needed to create an outline and character profiles. Do not import "
            "themes, terminology, or facts from unrelated requests. Character IDs must be unique "
            "lowercase identifiers such as c001, c002. must_include and must_avoid must clearly "
            "separate requirements from prohibitions. Generate every character attribute in the "
            "schema with concrete story-relevant detail; do not reduce characters to names and "
            "summaries. Differentiate their values, strengths, weaknesses, growth arcs, voices, "
            "relationships, visual identity, and expression rules. Relationships may reference "
            "only IDs generated in this response. emotion_range must contain neutral, and every "
            "expression rule must use an expression in emotion_range. "
            "Create story_rules as generic cross-step constraints only when needed to preserve "
            "continuity, character identity, chronology, or presentation; otherwise return an "
            "empty array. Do not put per-section treatment assignments in story_rules. "
            "Return only JSON matching the schema."
            f"{correction_instruction}\n\n"
            "STRUCTURE MODE\n"
            f"{structure_instruction}\n\n"
            "FREE-FORM IDEA\n"
            f"{rough_idea}\n\n"
            "OUTPUT JSON SCHEMA\n"
            f"{json.dumps(response_schema, ensure_ascii=False, indent=2)}"
        )

    @staticmethod
    def _complete_expression_ranges(planning_input: dict[str, Any]) -> None:
        canonical_order = [name for name, _ in EXPRESSION_CONCEPTS]
        for character in planning_input["character_overviews"]:
            required = {
                rule["expression"] for rule in character["expression_rules"]
            }
            current = set(character["emotion_range"])
            character["emotion_range"] = [
                expression
                for expression in canonical_order
                if expression in current or expression in required
            ]

    def requires_review_after_success(self, context: StepContext) -> bool:
        return context.config.planning_input_generation.require_review


class GenerateCharacterProfilesStep(Step):
    name = "step-01-generate-character-profiles"
    schema_name = "step-01-generate-character-profiles.schema.json"
    input_keys = ("character_overviews",)

    def run(self, context: StepContext) -> StepResult:
        prompt = resolve_step_prompt(context, self.name)
        input_data = context.shared_data["input"]
        if context.config.beat_first_outline.enabled:
            from .text_generation import ScenarioBodyMockTextGenerationProvider

            if isinstance(
                context.text_generation_provider,
                ScenarioBodyMockTextGenerationProvider,
            ):
                context.shared_data["_beat_first_golden_mock"] = True
                profiles = json.loads(
                    (
                        Path(__file__).resolve().parent.parent
                        / "examples"
                        / "beat-first"
                        / "character-profiles.json"
                    ).read_text(encoding="utf-8")
                )
                return StepResult(
                    output={"character_profiles": profiles},
                    prompt=prompt.text,
                    prompt_version=prompt.version,
                    prompt_hash=prompt.content_hash,
                    model="beat-first-golden-mock",
                    temperature=context.config.temperature_for(self.name),
                    input_tokens=max(1, len(prompt.text) // 4),
                    output_tokens=max(
                        1, len(json.dumps(profiles, ensure_ascii=False)) // 4
                    ),
                )
        if context.config.character_profile_generation.enabled:
            schema_path = (
                Path(__file__).resolve().parent.parent
                / "schemas"
                / "ai-character-profiles.schema.json"
            )
            response_schema = json.loads(schema_path.read_text(encoding="utf-8"))
            api_response_schema = dict(response_schema)
            api_response_schema.pop("$schema", None)
            generation_prompt = self._ai_generation_prompt(
                input_data,
                response_schema,
            )
            response = generate_json_with_optional_timeout(
                context.text_generation_provider,
                prompt=generation_prompt,
                model=context.config.text_generation.model,
                temperature=context.config.temperature_for(self.name),
                response_schema=api_response_schema,
                response_name="character_profile_generation",
                timeout_seconds=(
                    context.config.text_generation.timeout_override_for(
                        self.name
                    )
                ),
            )
            schema_errors = sorted(
                Draft202012Validator(response_schema).iter_errors(response.data),
                key=lambda error: list(error.path),
            )
            if schema_errors:
                raise ValueError(
                    "AI character profile schema validation failed "
                    f"({len(schema_errors)} issue(s)): "
                    f"{_schema_validation_details(schema_errors)}"
                )
            return StepResult(
                output={"character_profiles": response.data["character_profiles"]},
                prompt=generation_prompt,
                prompt_version="ai-v1",
                prompt_hash=hashlib.sha256(
                    generation_prompt.encode("utf-8")
                ).hexdigest(),
                model=response.model,
                temperature=context.config.temperature_for(self.name),
                input_tokens=response.input_tokens,
                output_tokens=response.output_tokens,
                metadata={"human_review_required": True},
            )

        profiles: list[dict[str, Any]] = []
        for item in input_data["character_overviews"]:
            speech_profile = item.get("speech_profile", {})
            profiles.append(
                {
                    "character_id": item["character_id"],
                    "name": item["name"],
                    "role": item["role"],
                    "personality": {
                        "core_traits": item.get(
                            "personality_traits", ["thoughtful"]
                        ),
                        "values": item.get("values", ["integrity"]),
                        "strengths": item.get("strengths", []),
                        "weaknesses": item.get("weaknesses", ["hesitation"]),
                    },
                    "speech": {
                        "style": speech_profile.get(
                            "style", item.get("speech_style_hint", "natural")
                        ),
                        "sentence_length": speech_profile.get(
                            "sentence_length", "medium"
                        ),
                        "politeness_level": speech_profile.get(
                            "politeness_level", "context-appropriate"
                        ),
                        "first_person": speech_profile.get("first_person", "I"),
                        "second_person": speech_profile.get(
                            "second_person", "name or role"
                        ),
                        "verbal_tics": speech_profile.get("common_phrases", []),
                        "forbidden_phrases": speech_profile.get(
                            "forbidden_phrases", []
                        ),
                        "sample_lines": speech_profile.get("sample_lines", []),
                    },
                    "appearance": {
                        "age_impression": item.get("age_range", "adult"),
                        "gender": item.get("gender", "unknown"),
                        "position": item.get("position", item["role"]),
                        "features": [item.get("appearance_hint", "distinctive")],
                        "costume": item.get(
                            "costume", "scene-appropriate clothing"
                        ),
                        "standing_pose": item.get(
                            "standing_pose", "relaxed neutral standing pose"
                        ),
                        "image_prompt_hint": item.get(
                            "image_prompt_hint", item.get("appearance_hint", "distinctive")
                        ),
                    },
                    "background": item.get("background_hint", item["summary"]),
                    "narrative": {
                        "conversation_role": item.get(
                            "conversation_role", item["role"]
                        ),
                        "growth_arc": item.get(
                            "growth_arc", "Develop through the central conflict"
                        ),
                        "relationship_to_protagonist": item.get(
                            "relationship_to_protagonist", "not specified"
                        ),
                    },
                    "relationships": item.get("relationships", []),
                    "emotion_model": {
                        "available_expressions": [
                            name for name, _ in EXPRESSION_CONCEPTS
                        ],
                        "preferred_expressions": item.get(
                            "emotion_range",
                            [name for name, _ in EXPRESSION_CONCEPTS],
                        ),
                        "expression_rules": item.get("expression_rules", []),
                    },
                }
            )

        return StepResult(
            output={"character_profiles": profiles},
            prompt=prompt.text,
            prompt_version=prompt.version,
            prompt_hash=prompt.content_hash,
            model=context.config.model_name,
            temperature=context.config.temperature_for(self.name),
            input_tokens=120,
            output_tokens=240,
        )

    def requires_review_after_success(self, context: StepContext) -> bool:
        config = context.config.character_profile_generation
        return config.enabled and config.require_review

    @staticmethod
    def _ai_generation_prompt(
        input_data: dict[str, Any], response_schema: dict[str, Any]
    ) -> str:
        canonical_expressions = [name for name, _ in EXPRESSION_CONCEPTS]
        return (
            "You are designing canonical character profiles for a structured scenario.\n\n"
            "SCENARIO IDEA\n"
            f"{json.dumps(input_data['scenario_idea'], ensure_ascii=False, indent=2)}\n\n"
            "CHARACTER SEEDS\n"
            f"{json.dumps(input_data['character_overviews'], ensure_ascii=False, indent=2)}\n\n"
            "CANONICAL EXPRESSIONS\n"
            f"{json.dumps(canonical_expressions, ensure_ascii=False)}\n\n"
            "OUTPUT JSON SCHEMA\n"
            f"{json.dumps(response_schema, ensure_ascii=False, indent=2)}\n\n"
            "Requirements:\n"
            "- Preserve every character_id, name, and role exactly; do not add or remove characters.\n"
            "- Expand underspecified seeds into concrete, mutually consistent profiles useful for story, dialogue, continuity, and image generation.\n"
            "- Avoid generic traits. Make strengths, weaknesses, values, growth arcs, speech differences, and relationships produce usable dramatic tension.\n"
            "- relationships may reference only character IDs from CHARACTER SEEDS.\n"
            "- available_expressions must equal CANONICAL EXPRESSIONS in exactly that order.\n"
            "- preferred_expressions must be a non-empty subset containing neutral.\n"
            "- Every expression_rules.expression must occur in preferred_expressions.\n"
            "- Provide at least three natural sample lines per character and keep forbidden_phrases clearly distinct from their voice.\n"
            "- Return only the JSON object required by OUTPUT JSON SCHEMA."
        )


class GenerateOutlineStep(Step):
    name = "step-02-generate-outline"
    schema_name = "step-02-generate-outline.schema.json"
    input_keys = ("scenario_idea", "character_profiles")

    def prepare_context(self, context: StepContext) -> None:
        normalize_story_rules(context.shared_data["input"]["scenario_idea"])
        validate_structure_settings(
            context.shared_data["input"]["scenario_idea"],
            beat_first_enabled=False,
        )

    def run(self, context: StepContext) -> StepResult:
        prompt = resolve_step_prompt(context, self.name)
        input_data = context.shared_data["input"]
        if context.config.character_profile_generation.enabled:
            schema_path = (
                Path(__file__).resolve().parent.parent
                / "schemas"
                / "ai-character-profiles.schema.json"
            )
            response_schema = json.loads(schema_path.read_text(encoding="utf-8"))
            schema_errors = sorted(
                Draft202012Validator(response_schema).iter_errors(
                    {"character_profiles": context.shared_data["character_profiles"]}
                ),
                key=lambda error: list(error.path),
            )
            if schema_errors:
                raise ValueError(
                    "Reviewed character profile schema validation failed "
                    f"({len(schema_errors)} issue(s)): "
                    f"{_schema_validation_details(schema_errors)}"
                )
        PipelineConsistencyChecker().check(
            context.shared_data,
            {"character_profiles": context.shared_data["character_profiles"]},
        )
        profiles = context.shared_data["character_profiles"]
        target = input_data["scenario_idea"]["target_length"]
        participation = self._plan_participation(
            profiles,
            chapter_count=target["chapter_count"],
            sections_per_chapter=target["sections_per_chapter"],
        )

        chapters = []
        appeared_character_ids: set[str] = set()
        last_planned_locations: dict[str, tuple[str, str]] = {}
        previous_story_event_id: str | None = None
        location_catalog = []
        for chapter_no in range(1, target["chapter_count"] + 1):
            sections = []
            for section_no in range(1, target["sections_per_chapter"] + 1):
                phase = (chapter_no - 1) * target["sections_per_chapter"] + section_no
                start_absolute_minutes = 9 * 60 + (phase - 1) * 120
                scene_day = start_absolute_minutes // (24 * 60) + 1
                scene_minute_of_day = start_absolute_minutes % (24 * 60)
                purpose = (
                    f"Develop the theme '{input_data['scenario_idea']['theme']}' "
                    f"through story phase {phase}"
                )
                subsection_count = (
                    context.config.scenario_body_generation.subsections_per_section
                )
                key_events = [
                    self._unique_beat_event(phase, subsection_no, subsection_count)
                    for subsection_no in range(1, subsection_count + 1)
                ]
                subsections = []
                for subsection_no, event in enumerate(key_events, start=1):
                    previous_event = (
                        key_events[subsection_no - 2]
                        if subsection_no > 1
                        else None
                    )
                    next_event = (
                        key_events[subsection_no]
                        if subsection_no < subsection_count
                        else None
                    )
                    subsections.append(
                        {
                            "subsection_no": subsection_no,
                            "subsection_title": (
                                f"Beat {chapter_no}-{section_no}-{subsection_no}"
                            ),
                            "subsection_purpose": (
                                f"Advance {purpose} by completing a new, irreversible "
                                f"change in beat {subsection_no} of {subsection_count}"
                            ),
                            "key_events": [event],
                            "start_state": (
                                "Begin after the cumulative recent_context; the prior "
                                "section is already complete."
                                if previous_event is None
                                else (
                                    "The previous outcome is already complete: "
                                    f"{previous_event['description']}"
                                )
                            ),
                            "state_change": event,
                            "end_state": (
                                f"Complete '{event['description']}' and hand off to "
                                f"'{next_event['description']}'."
                                if next_event is not None
                                else (
                                    f"Complete '{event['description']}' and establish "
                                    "the next section state."
                                )
                            ),
                            "psychological_focus": {
                                "source_dynamic_ids": [],
                                "active_character_ids": [],
                                "expression_channel": "none",
                                "conversation_onset": None,
                                "surface_conflict": None,
                                "underlying_conflict": None,
                                "protected_self_images": [],
                                "active_misreadings": [],
                                "unspoken_material": [],
                                "intended_change": None,
                            },
                            "planned_state_updates": {
                                "character_locations": [],
                                "possessions": [],
                                "known_information": [event["description"]],
                                "relationship_changes": [],
                                "introduced_entities": [],
                                "opened_thread_ids": [],
                                "resolved_thread_ids": [],
                                "planted_clue_ids": [],
                                "paid_off_clue_ids": [],
                                "character_arc_changes": [],
                                "resulting_state_summary": (
                                    f"After {event['description']} the story advances "
                                    f"beyond beat {subsection_no}."
                                ),
                            },
                            "must_not_repeat": [
                                "Do not restart the section introduction or repeat prior setup.",
                                (
                                    "Do not replay the previous section's completed action."
                                    if previous_event is None
                                    else (
                                        "Do not replay or re-explain the previous change: "
                                        f"{previous_event['description']}"
                                    )
                                ),
                            ],
                        }
                    )
                participants = participation[(chapter_no, section_no)]
                scene_location = (
                    "Establish a concrete story location during outline review"
                )
                scene_location_id = "loc-unresolved"
                if not location_catalog:
                    location_catalog.append(
                        {
                            "location_id": scene_location_id,
                            "name": "Unresolved story location",
                            "description": scene_location,
                            "parent_location_id": None,
                        }
                    )
                participant_presence = []
                for character_id in participants:
                    first_appearance = character_id not in appeared_character_ids
                    prior_location_data = last_planned_locations.get(character_id)
                    prior_location_id = (
                        prior_location_data[0] if prior_location_data else None
                    )
                    prior_location = (
                        prior_location_data[1] if prior_location_data else None
                    )
                    participant_presence.append(
                        {
                            "character_id": character_id,
                            "presence_mode": "in_person",
                            "first_appearance": first_appearance,
                            "location_status_before": (
                                "not_introduced"
                                if first_appearance
                                else ("known" if prior_location else "unknown")
                            ),
                            "location_before": prior_location,
                            "location_before_id": prior_location_id,
                            "entry_explanation": (
                                "Establish this character's first appearance and reason "
                                "for being present in the reviewed outline."
                                if first_appearance
                                else "Establish how this previously introduced character "
                                "joins or remains in the scene."
                            ),
                            "scene_role": (
                                "Establish this character's distinct function in the scene"
                            ),
                            "current_activity": (
                                "Establish what this character is doing during the scene"
                            ),
                            "participation_status": "active",
                            "required_transition_minutes": 0,
                        }
                    )
                    appeared_character_ids.add(character_id)
                    last_planned_locations[character_id] = (
                        scene_location_id,
                        scene_location,
                    )
                causal_links = []
                for event in key_events:
                    cause_event_ids = (
                        [previous_story_event_id]
                        if previous_story_event_id is not None
                        else []
                    )
                    causal_links.append(
                        {
                            "event_id": event["event_id"],
                            "actor_character_ids": participants[:1],
                            "actor_description": (
                                "The primary scene participant"
                                if participants
                                else "An external story force"
                            ),
                            "action": event["description"],
                            "target_character_ids": participants[1:2],
                            "target_description": (
                                "Another scene participant"
                                if len(participants) > 1
                                else "The current story situation"
                            ),
                            "affected_object": "The current story situation",
                            "causal_origin": (
                                "prior_event"
                                if cause_event_ids
                                else "background_condition"
                            ),
                            "cause_event_ids": cause_event_ids,
                            "outcome": (
                                f"The event produces the planned state change: "
                                f"{event['description']}"
                            ),
                        }
                    )
                    previous_story_event_id = event["event_id"]
                sections.append(
                    {
                        "section_no": section_no,
                        "section_title": f"Section {chapter_no}-{section_no}",
                        "section_purpose": purpose,
                        "scene_location": scene_location,
                        "scene_location_id": scene_location_id,
                        "scene_activity": (
                            "Establish the concrete action currently unfolding during review"
                        ),
                        "scene_phase": "Establish the scene's narrative phase during review",
                        "treatment_type": "scene",
                        "scene_time": {
                            "day": scene_day,
                            "start_time": (
                                f"{scene_minute_of_day // 60:02d}:"
                                f"{scene_minute_of_day % 60:02d}"
                            ),
                            "duration_minutes": 60,
                            "elapsed_since_previous_minutes": 0 if phase == 1 else 60,
                            "temporal_relation": "after_previous",
                            "minimum_elapsed_since_previous_minutes": 0,
                            "requires_overnight_gap": False,
                            "duration_basis": (
                                "Replace with a realistic duration for the reviewed scene"
                            ),
                            "constraint_reason": None,
                        },
                        "key_events": key_events,
                        "causal_links": causal_links,
                        "participating_characters": participants,
                        "participant_presence": participant_presence,
                        "subsections": subsections,
                    }
                )
            chapters.append(
                {
                    "chapter_no": chapter_no,
                    "chapter_title": f"Chapter {chapter_no}",
                    "chapter_goal": "Progress central conflict",
                    "sections": sections,
                }
            )

        outline = {
            "title": input_data["scenario_idea"]["title"],
            "logline": input_data["scenario_idea"]["premise"],
            "story_plan": {
                "initial_state_summary": input_data["scenario_idea"]["premise"],
                "final_state_goal": (
                    f"Resolve the central conflict while expressing the theme "
                    f"'{input_data['scenario_idea']['theme']}'."
                ),
                "plot_threads": [],
                "foreshadowing": [],
                "character_arcs": [],
            },
            "location_catalog": location_catalog,
            "chapters": chapters,
        }

        return StepResult(
            output={"scenario_outline": outline},
            prompt=prompt.text,
            prompt_version=prompt.version,
            prompt_hash=prompt.content_hash,
            model=context.config.model_name,
            temperature=context.config.temperature_for(self.name),
            input_tokens=180,
            output_tokens=360,
        )

    @staticmethod
    def _events_for_subsection(
        events: list[dict[str, str]], count: int, subsection_no: int
    ) -> list[dict[str, str]]:
        if count > len(events):
            raise ValueError(
                "Cannot assign subsection events by recycling completed events: "
                f"{count} subsections require at least {count} unique events, got "
                f"{len(events)}"
            )
        assigned = [
            event
            for event_index, event in enumerate(events)
            if event_index % count == subsection_no - 1
        ]
        if assigned:
            return assigned
        raise ValueError(f"No unique event is available for subsection {subsection_no}")

    @staticmethod
    def _unique_beat_event(
        phase: int, beat_no: int, beat_count: int
    ) -> dict[str, str]:
        beat_roles = (
            "establish the changed situation",
            "introduce a concrete obstacle",
            "discover actionable information",
            "force a consequential response",
            "apply the consequence and escalate",
            "commit to the next course of action",
        )
        role_index = min(
            len(beat_roles) - 1,
            (beat_no - 1) * len(beat_roles) // max(1, beat_count),
        )
        return {
            "event_id": f"phase-{phase}-beat-{beat_no}",
            "description": f"{beat_roles[role_index].capitalize()}.",
        }

    @classmethod
    def _plan_participation(
        cls,
        profiles: list[dict[str, Any]],
        *,
        chapter_count: int,
        sections_per_chapter: int,
    ) -> dict[tuple[int, int], list[str]]:
        """Plan gradual character introductions and bounded scene casts."""
        total_sections = chapter_count * sections_per_chapter
        ordered_ids = [profile["character_id"] for profile in profiles]
        profile_by_id = {profile["character_id"]: profile for profile in profiles}

        protagonists = [
            character_id
            for character_id in ordered_ids
            if cls._is_role(profile_by_id[character_id], "protagonist")
        ]
        if not protagonists:
            protagonists = ordered_ids[:1]

        companions = [
            character_id
            for character_id in ordered_ids
            if character_id not in protagonists
            and cls._is_role(profile_by_id[character_id], "companion")
            and cls._chapter_scope(profile_by_id[character_id], chapter_count) is None
        ]
        core_ids = [*protagonists, *companions[:1]]
        secondary_ids = [item for item in ordered_ids if item not in core_ids]
        secondary_ids.sort(
            key=lambda item: (
                cls._role_priority(profile_by_id[item]),
                ordered_ids.index(item),
            )
        )

        introduction_slot: dict[str, int] = {item: 0 for item in core_ids}
        unscoped = [
            item
            for item in secondary_ids
            if cls._chapter_scope(profile_by_id[item], chapter_count) is None
        ]
        introduction_horizon = max(1, total_sections // 2)
        for index, character_id in enumerate(unscoped):
            introduction_slot[character_id] = 1 + (
                index * max(1, introduction_horizon - 1) // max(1, len(unscoped))
            )

        for chapter_no in range(1, chapter_count + 1):
            scoped = [
                item
                for item in secondary_ids
                if (scope := cls._chapter_scope(profile_by_id[item], chapter_count))
                is not None
                and chapter_no in scope
                and item not in introduction_slot
            ]
            for index, character_id in enumerate(scoped):
                section_offset = (
                    index * sections_per_chapter // max(1, len(scoped))
                )
                introduction_slot[character_id] = (
                    (chapter_no - 1) * sections_per_chapter + section_offset
                )

        result: dict[tuple[int, int], list[str]] = {}
        for slot in range(total_sections):
            chapter_no = slot // sections_per_chapter + 1
            section_no = slot % sections_per_chapter + 1
            progress = slot / max(1, total_sections - 1)
            if slot == 0:
                cast_limit = 2
            elif progress < 0.34:
                cast_limit = 3
            elif progress < 0.67:
                cast_limit = 4
            else:
                cast_limit = 5

            eligible = [
                item
                for item in ordered_ids
                if introduction_slot.get(item, total_sections) <= slot
                and cls._eligible_for_chapter(
                    profile_by_id[item], chapter_no, chapter_count
                )
            ]
            selected = [item for item in core_ids if item in eligible][:cast_limit]
            newcomers = [
                item
                for item in eligible
                if introduction_slot.get(item) == slot and item not in selected
            ]
            for character_id in newcomers:
                if len(selected) >= cast_limit:
                    break
                selected.append(character_id)

            rotating = [item for item in eligible if item not in selected]
            if rotating:
                offset = slot % len(rotating)
                rotating = rotating[offset:] + rotating[:offset]
            for character_id in rotating:
                if len(selected) >= cast_limit:
                    break
                selected.append(character_id)

            result[(chapter_no, section_no)] = selected or protagonists[:1]
        return result

    @staticmethod
    def _profile_role_text(profile: dict[str, Any]) -> str:
        narrative = profile.get("narrative", {})
        return " ".join(
            str(value).casefold()
            for value in (
                profile.get("role", ""),
                narrative.get("conversation_role", ""),
                narrative.get("relationship_to_protagonist", ""),
            )
        )

    @classmethod
    def _is_role(cls, profile: dict[str, Any], category: str) -> bool:
        role = str(profile.get("role", "")).casefold()
        narrative = profile.get("narrative", {})
        conversation_role = str(narrative.get("conversation_role", "")).casefold()
        relationship = str(
            narrative.get("relationship_to_protagonist", "")
        ).strip().casefold()
        if category == "protagonist":
            return any(
                keyword in role
                for keyword in ("主人公", "主役", "protagonist", "main character", "hero")
            ) or relationship in {"本人", "self"}
        return any(
            keyword in f"{role} {conversation_role}"
            for keyword in (
                "相棒",
                "助手",
                "パートナー",
                "companion",
                "assistant",
                "sidekick",
                "partner",
            )
        )

    @classmethod
    def _role_priority(cls, profile: dict[str, Any]) -> int:
        role_text = cls._profile_role_text(profile)
        categories = (
            (("師匠", "導き手", "mentor", "guide"), 0),
            (("刑事", "捜査", "investigator", "detective"), 1),
            (("ライバル", "rival"), 2),
            (("親友", "友人", "friend"), 3),
            (("敵", "犯人", "antagonist", "villain"), 4),
        )
        return next(
            (
                priority
                for words, priority in categories
                if any(word in role_text for word in words)
            ),
            2,
        )

    @classmethod
    def _chapter_scope(
        cls, profile: dict[str, Any], chapter_count: int
    ) -> set[int] | None:
        role_text = cls._profile_role_text(profile)
        match = re.search(r"第\s*(\d+)\s*(?:[〜～\-]\s*(\d+))?\s*(?:話|章)", role_text)
        if match is None:
            match = re.search(
                r"chapter\s*(\d+)\s*(?:[-–—]\s*(\d+))?", role_text
            )
        if match is None:
            return None
        start = max(1, int(match.group(1)))
        end = min(chapter_count, int(match.group(2) or match.group(1)))
        return set(range(start, end + 1)) if start <= end else set()

    @classmethod
    def _eligible_for_chapter(
        cls, profile: dict[str, Any], chapter_no: int, chapter_count: int
    ) -> bool:
        scope = cls._chapter_scope(profile, chapter_count)
        return scope is None or chapter_no in scope


class GenerateCharacterImagesStep(Step):
    name = "step-03-generate-character-images"
    schema_name = "step-03-generate-character-images.schema.json"
    input_keys = ("character_profiles",)

    def run(self, context: StepContext) -> StepResult:
        profiles = context.shared_data["character_profiles"]
        config = context.config.image_generation
        requested_version = context.config.prompt_versions.get(self.name)
        prompt_builder = CharacterImagePromptBuilder()
        run_root = Path(context.artifacts_dir).parent
        checkpoint_root = Path(context.artifacts_dir) / "images"
        assets: list[dict[str, Any]] = []
        rendered_prompts = []

        for profile in profiles:
            character_id = profile["character_id"]
            character_dir = run_root / "assets" / "characters" / character_id
            base_prompt = prompt_builder.build_base(
                character_profile=profile,
                width=config.width,
                height=config.height,
                style_preset=config.style_preset,
                version=requested_version,
            )
            rendered_prompts.append(base_prompt)
            base_relative = self._resolve_image(
                context=context,
                prompt=base_prompt,
                label="base",
                image_stem="base",
                character_id=character_id,
                character_dir=character_dir,
                checkpoint_path=checkpoint_root / character_id / "base.json",
                run_root=run_root,
                reference_image_path=None,
                width=config.width,
                height=config.height,
            )
            sheet_prompt = prompt_builder.build_expression_sheet(
                character_profile=profile,
                width=config.expression_sheet_width,
                height=config.expression_sheet_height,
                style_preset=config.style_preset,
                version=requested_version,
            )
            rendered_prompts.append(sheet_prompt)
            sheet_relative = self._resolve_image(
                context=context,
                prompt=sheet_prompt,
                label="expression-sheet",
                image_stem="expression-sheet",
                character_id=character_id,
                character_dir=character_dir,
                checkpoint_path=checkpoint_root
                / character_id
                / "expression-sheet.json",
                run_root=run_root,
                reference_image_path=run_root / base_relative,
                width=config.expression_sheet_width,
                height=config.expression_sheet_height,
            )
            expression_images = self._crop_expression_sheet(
                context=context,
                character_id=character_id,
                expressions=profile["emotion_model"]["available_expressions"],
                sheet_path=run_root / sheet_relative,
                character_dir=character_dir,
                checkpoint_dir=checkpoint_root / character_id / "expressions",
                run_root=run_root,
            )

            assets.append(
                {
                    "character_id": character_id,
                    "base_image_path": base_relative,
                    "expression_images": expression_images,
                }
            )

        prompt_hash = hashlib.sha256(
            "\n".join(prompt.rendered_hash for prompt in rendered_prompts).encode("utf-8")
        ).hexdigest()
        first_prompt = rendered_prompts[0]
        return StepResult(
            output={"character_image_assets": assets},
            prompt=first_prompt.text,
            prompt_version=first_prompt.version,
            prompt_hash=prompt_hash,
            model=config.model,
            metadata={
                "image_count": len(rendered_prompts),
                "character_count": len(assets),
                "assets_root": "assets/characters",
                "checkpoint_root": "artifacts/images",
                "expression_sheet_count": len(assets),
                "expression_crop_count": sum(
                    len(asset["expression_images"]) for asset in assets
                ),
            },
        )

    def _resolve_image(
        self,
        *,
        context: StepContext,
        prompt: Any,
        label: str,
        image_stem: str,
        character_id: str,
        character_dir: Path,
        checkpoint_path: Path,
        run_root: Path,
        reference_image_path: Path | None,
        width: int,
        height: int,
    ) -> str:
        config = context.config.image_generation
        reference_image_bytes = (
            reference_image_path.read_bytes()
            if reference_image_path is not None
            else None
        )
        reference_image_hash = (
            hashlib.sha256(reference_image_bytes).hexdigest()
            if reference_image_bytes is not None
            else None
        )
        request_hash = self._request_hash(
            rendered_hash=prompt.rendered_hash,
            provider=config.provider,
            model=config.model,
            width=width,
            height=height,
            style_preset=config.style_preset,
            quality=config.quality,
            output_format=config.output_format,
            label=label,
            reference_image_hash=reference_image_hash,
        )
        if not context.force:
            checkpoint_image = self._load_image_checkpoint(
                checkpoint_path=checkpoint_path,
                expected_request_hash=request_hash,
                run_root=run_root,
                expected_width=width,
                expected_height=height,
            )
            if checkpoint_image is not None:
                context.trace_logger.log(
                    {
                        "run_id": context.run_id,
                        "step": self.name,
                        "event": "image_checkpoint_loaded",
                        "character_id": character_id,
                        "expression": label,
                        "image_path": checkpoint_image,
                    }
                )
                return checkpoint_image

        response = context.image_generation_provider.generate_image(
            prompt=prompt.text,
            model=config.model,
            width=width,
            height=height,
            style_preset=config.style_preset,
            reference_image_bytes=reference_image_bytes,
            reference_mime_type=(
                self._mime_type_for_path(reference_image_path)
                if reference_image_path is not None
                else None
            ),
        )
        self._validate_image_content(
            response.image_bytes,
            mime_type=response.mime_type,
            expected_width=width,
            expected_height=height,
        )
        image_path = character_dir / (
            f"{image_stem}{self._extension_for(response.mime_type)}"
        )
        self._write_image(image_path, response.image_bytes)
        relative_path = image_path.relative_to(run_root).as_posix()
        self._write_image_checkpoint(
            checkpoint_path=checkpoint_path,
            request_hash=request_hash,
            image_hash=hashlib.sha256(response.image_bytes).hexdigest(),
            image_path=relative_path,
            mime_type=response.mime_type,
            model=response.model,
        )
        context.trace_logger.log(
            {
                "run_id": context.run_id,
                "step": self.name,
                "event": "image_generated",
                "character_id": character_id,
                "expression": label,
                "image_path": relative_path,
                "checkpoint_path": str(checkpoint_path),
            }
        )
        return relative_path

    def _crop_expression_sheet(
        self,
        *,
        context: StepContext,
        character_id: str,
        expressions: list[str],
        sheet_path: Path,
        character_dir: Path,
        checkpoint_dir: Path,
        run_root: Path,
    ) -> dict[str, str]:
        if len(expressions) != 16:
            raise ValueError("A 4x4 expression sheet requires exactly 16 expressions")
        config = context.config.image_generation
        crop_width = config.expression_sheet_width // 4
        crop_height = config.expression_sheet_height // 4
        sheet_bytes = sheet_path.read_bytes()
        sheet_hash = hashlib.sha256(sheet_bytes).hexdigest()
        extension = self._extension_for_output_format(config.output_format)
        mime_type = self._mime_type_for_output_format(config.output_format)
        expression_images: dict[str, str] = {}

        with Image.open(BytesIO(sheet_bytes)) as sheet:
            sheet.load()
            if sheet.size != (
                config.expression_sheet_width,
                config.expression_sheet_height,
            ):
                raise ValueError(
                    "Expression sheet dimensions differ from config: "
                    f"{sheet.width}x{sheet.height}"
                )
            for index, expression in enumerate(expressions):
                row, column = divmod(index, 4)
                image_stem = self._expression_filename(expression)
                image_path = (
                    character_dir / "expressions" / f"{image_stem}{extension}"
                )
                checkpoint_path = checkpoint_dir / f"{image_stem}.json"
                request_hash = self._request_hash(
                    rendered_hash=sheet_hash,
                    provider="derived-grid-crop",
                    model=config.model,
                    width=crop_width,
                    height=crop_height,
                    style_preset=config.style_preset,
                    quality=config.quality,
                    output_format=config.output_format,
                    label=f"{index}:{expression}",
                    reference_image_hash=sheet_hash,
                )
                if not context.force:
                    checkpoint_image = self._load_image_checkpoint(
                        checkpoint_path=checkpoint_path,
                        expected_request_hash=request_hash,
                        run_root=run_root,
                        expected_width=crop_width,
                        expected_height=crop_height,
                    )
                    if checkpoint_image is not None:
                        expression_images[expression] = checkpoint_image
                        context.trace_logger.log(
                            {
                                "run_id": context.run_id,
                                "step": self.name,
                                "event": "expression_crop_checkpoint_loaded",
                                "character_id": character_id,
                                "expression": expression,
                                "image_path": checkpoint_image,
                            }
                        )
                        continue

                box = (
                    column * crop_width,
                    row * crop_height,
                    (column + 1) * crop_width,
                    (row + 1) * crop_height,
                )
                crop_bytes = self._encode_crop(
                    sheet.crop(box), output_format=config.output_format
                )
                self._write_image(image_path, crop_bytes)
                relative_path = image_path.relative_to(run_root).as_posix()
                self._write_image_checkpoint(
                    checkpoint_path=checkpoint_path,
                    request_hash=request_hash,
                    image_hash=hashlib.sha256(crop_bytes).hexdigest(),
                    image_path=relative_path,
                    mime_type=mime_type,
                    model="derived-grid-crop",
                )
                expression_images[expression] = relative_path
                context.trace_logger.log(
                    {
                        "run_id": context.run_id,
                        "step": self.name,
                        "event": "expression_crop_generated",
                        "character_id": character_id,
                        "expression": expression,
                        "cell_index": index,
                        "image_path": relative_path,
                    }
                )
        return expression_images

    @staticmethod
    def _encode_crop(image: Image.Image, *, output_format: str) -> bytes:
        buffer = BytesIO()
        if output_format == "jpeg" and image.mode not in {"RGB", "L"}:
            image = image.convert("RGB")
        pillow_format = {
            "png": "PNG",
            "jpeg": "JPEG",
            "webp": "WEBP",
        }[output_format]
        image.save(buffer, format=pillow_format)
        return buffer.getvalue()

    @staticmethod
    def _extension_for_output_format(output_format: str) -> str:
        return {"png": ".png", "jpeg": ".jpg", "webp": ".webp"}[output_format]

    @staticmethod
    def _mime_type_for_output_format(output_format: str) -> str:
        return {
            "png": "image/png",
            "jpeg": "image/jpeg",
            "webp": "image/webp",
        }[output_format]

    @staticmethod
    def _request_hash(
        *,
        rendered_hash: str,
        provider: str,
        model: str,
        width: int,
        height: int,
        style_preset: str,
        quality: str,
        output_format: str,
        label: str,
        reference_image_hash: str | None,
    ) -> str:
        payload = json.dumps(
            {
                "rendered_hash": rendered_hash,
                "provider": provider,
                "model": model,
                "width": width,
                "height": height,
                "style_preset": style_preset,
                "quality": quality,
                "output_format": output_format,
                "label": label,
                "reference_image_hash": reference_image_hash,
            },
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        )
        return hashlib.sha256(payload.encode("utf-8")).hexdigest()

    @staticmethod
    def _load_image_checkpoint(
        *,
        checkpoint_path: Path,
        expected_request_hash: str,
        run_root: Path,
        expected_width: int,
        expected_height: int,
    ) -> str | None:
        if not checkpoint_path.is_file():
            return None
        try:
            checkpoint = json.loads(checkpoint_path.read_text(encoding="utf-8"))
            if checkpoint["request_hash"] != expected_request_hash:
                return None
            relative_path = checkpoint["image_path"]
            if not isinstance(relative_path, str):
                return None
            image_path = (run_root / relative_path).resolve()
            image_path.relative_to(run_root.resolve())
            image_bytes = image_path.read_bytes()
            if not image_bytes:
                return None
            if hashlib.sha256(image_bytes).hexdigest() != checkpoint["image_hash"]:
                return None
            GenerateCharacterImagesStep._validate_image_content(
                image_bytes,
                mime_type=checkpoint["mime_type"],
                expected_width=expected_width,
                expected_height=expected_height,
            )
        except (KeyError, OSError, ValueError, json.JSONDecodeError):
            return None
        return relative_path

    @staticmethod
    def _validate_image_content(
        image_bytes: bytes,
        *,
        mime_type: str,
        expected_width: int,
        expected_height: int,
    ) -> None:
        image_format, width, height = PipelineConsistencyChecker._image_info(
            image_bytes
        )
        expected_format = {
            "image/png": "png",
            "image/jpeg": "jpeg",
            "image/webp": "webp",
        }.get(mime_type.casefold())
        if expected_format != image_format:
            raise ValueError(
                f"Generated image MIME type {mime_type!r} does not match "
                f"its {image_format} content"
            )
        if (width, height) != (expected_width, expected_height):
            raise ValueError(
                "Generated image dimensions differ from config: "
                f"{width}x{height} != {expected_width}x{expected_height}"
            )

    @staticmethod
    def _write_image_checkpoint(
        *,
        checkpoint_path: Path,
        request_hash: str,
        image_hash: str,
        image_path: str,
        mime_type: str,
        model: str,
    ) -> None:
        checkpoint_path.parent.mkdir(parents=True, exist_ok=True)
        temporary_path = checkpoint_path.with_suffix(".tmp")
        temporary_path.write_text(
            json.dumps(
                {
                    "request_hash": request_hash,
                    "image_hash": image_hash,
                    "image_path": image_path,
                    "mime_type": mime_type,
                    "model": model,
                },
                ensure_ascii=False,
                indent=2,
            ),
            encoding="utf-8",
        )
        temporary_path.replace(checkpoint_path)

    @staticmethod
    def _write_image(path: Path, image_bytes: bytes) -> None:
        if not image_bytes:
            raise ValueError(f"Image provider returned empty content for {path.name}")
        path.parent.mkdir(parents=True, exist_ok=True)
        temporary_path = path.with_suffix(f"{path.suffix}.tmp")
        temporary_path.write_bytes(image_bytes)
        temporary_path.replace(path)

    @staticmethod
    def _extension_for(mime_type: str) -> str:
        extensions = {
            "image/png": ".png",
            "image/jpeg": ".jpg",
            "image/webp": ".webp",
        }
        try:
            return extensions[mime_type.casefold()]
        except KeyError as exc:
            raise ValueError(f"Unsupported generated image MIME type: {mime_type}") from exc

    @staticmethod
    def _mime_type_for_path(path: Path) -> str:
        mime_types = {
            ".png": "image/png",
            ".jpg": "image/jpeg",
            ".jpeg": "image/jpeg",
            ".webp": "image/webp",
        }
        try:
            return mime_types[path.suffix.casefold()]
        except KeyError as exc:
            raise ValueError(f"Unsupported reference image extension: {path.suffix}") from exc

    @staticmethod
    def _expression_filename(expression: str) -> str:
        normalized = re.sub(r"[^A-Za-z0-9_-]+", "-", expression).strip("-_").lower()
        if normalized:
            return normalized
        digest = hashlib.sha256(expression.encode("utf-8")).hexdigest()[:12]
        return f"expression-{digest}"


class GenerateSectionsStep(Step):
    name = "step-04-generate-sections"
    schema_name = "step-04-generate-sections.schema.json"
    input_keys = ("character_profiles", "scenario_outline")
    _locally_repairable_failure_markers = (
        "must contain narration",
        "body length must be",
        "dialogue ratio must be",
        "narration ratio must be",
    )

    def prepare_context(self, context: StepContext) -> None:
        normalize_story_rules(context.shared_data["input"]["scenario_idea"])
        if context.config.beat_first_outline.enabled:
            loaded = PipelineArtifactLoader(Path(context.artifacts_dir)).load_missing(
                context.shared_data,
                required_keys=(),
                optional_keys=("scenario_outline_traceability",),
            )
            if loaded:
                context.trace_logger.log(
                    {
                        "run_id": context.run_id,
                        "step": self.name,
                        "event": "artifacts_auto_loaded",
                        "outputs": list(loaded),
                    }
                )

    def run(self, context: StepContext) -> StepResult:
        return self._run(context, retry_feedback=None)

    def run_with_prompt_revision(
        self, context: StepContext, failure_reason: str
    ) -> StepResult:
        return self._run(context, retry_feedback=failure_reason)

    def run_fallback(self, context: StepContext, failure_reason: str) -> StepResult:
        if self._failure_reason_is_locally_repairable(failure_reason):
            return self._run(
                context,
                retry_feedback=failure_reason,
            )
        raise ScenarioGenerationFallbackError(
            "Scenario section generation exhausted retries; no synthetic fallback "
            f"content was saved. Last error: {failure_reason}"
        )

    @classmethod
    def _failure_reason_is_locally_repairable(
        cls,
        failure_reason: str,
    ) -> bool:
        _, separator, details = failure_reason.partition("): ")
        if not separator:
            return False
        issues = [
            issue.strip()
            for issue in details.split("; ")
            if issue.strip()
        ]
        return bool(issues) and all(
            any(marker in issue for marker in cls._locally_repairable_failure_markers)
            for issue in issues
        )

    def retry_phase_for_error(self, error: Exception) -> str | None:
        if self._is_transient_provider_error(error):
            return "short_retry"
        if isinstance(error, ValueError):
            return "prompt_revision"
        return None

    @staticmethod
    def _is_transient_provider_error(error: Exception) -> bool:
        if isinstance(error, (ConnectionError, TimeoutError)):
            return True
        error_name = type(error).__name__.casefold()
        return "timeout" in error_name or "connection" in error_name

    def _run(
        self,
        context: StepContext,
        retry_feedback: str | None,
    ) -> StepResult:
        outline = context.shared_data["scenario_outline"]
        scenario_idea = context.shared_data["input"]["scenario_idea"]
        character_profiles = context.shared_data["character_profiles"]
        requested_version = context.config.prompt_versions.get(self.name)
        prompt_builder = ScenarioSectionPromptBuilder()
        schema_validator = StepSchemaValidator()
        quality_checker = ScenarioBodyQualityChecker()
        quality_config = context.config.scenario_body_generation
        valid_character_ids = {
            profile["character_id"] for profile in character_profiles
        }
        rendered_prompts = []
        causal_debts = context.shared_data.get("story_causal_debts")
        traceability = context.shared_data.get("scenario_outline_traceability")
        previous_state = create_initial_scenario_state(
            valid_character_ids,
            causal_debts=causal_debts,
            traceability=traceability if causal_debts is not None else None,
        )
        sections_out: list[dict[str, Any]] = []
        input_tokens = 0
        output_tokens = 0
        checkpoint_dir = Path(context.artifacts_dir) / "sections"

        for chapter in outline["chapters"]:
            for section in chapter["sections"]:
                merged_blocks: list[dict[str, Any]] = []
                merged_updates: dict[str, Any] | None = None
                merged_structure_metrics = {
                    "scene_count": 0,
                    "state_change_count": 0,
                    "major_decision_count": 0,
                }
                subsection_count = (
                    len(section.get("subsections", []))
                    if "story_chapters" in context.shared_data
                    else quality_config.subsections_per_section
                )
                subsections = self._subsections_for(section, subsection_count)
                for subsection in subsections:
                    self._reconcile_unresolved_element_budget(subsection)
                    subsection_no = int(subsection["subsection_no"])
                    target_section = {
                        "section_no": section["section_no"],
                        "section_title": section["section_title"],
                        "section_purpose": subsection["subsection_purpose"],
                        "scene_location": section["scene_location"],
                        "scene_location_id": section["scene_location_id"],
                        "scene_activity": section["scene_activity"],
                        "scene_phase": section["scene_phase"],
                        "scene_time": section["scene_time"],
                        "key_events": subsection["key_events"],
                        "causal_links": [
                            link
                            for link in section["causal_links"]
                            if link["event_id"]
                            in {event["event_id"] for event in subsection["key_events"]}
                        ],
                        "participating_characters": section[
                            "participating_characters"
                        ],
                        "participant_presence": section["participant_presence"],
                        # Keep the active contract attached for compact plan-progress
                        # accounting after the generated prose passes validation.
                        "subsections": [subsection],
                    }
                    rendered_prompt = prompt_builder.build(
                        scenario_idea=scenario_idea,
                        character_profiles=character_profiles,
                        chapter=chapter,
                        section=target_section,
                        subsection=subsection,
                        previous_state=previous_state,
                        target_characters=quality_config.target_characters,
                        min_characters=quality_config.min_characters,
                        max_characters=quality_config.max_characters,
                        version=requested_version,
                    )
                    rendered_prompts.append(rendered_prompt)
                    checkpoint_name = (
                        f"chapter-{chapter['chapter_no']:03d}-"
                        f"section-{section['section_no']:03d}.json"
                        if len(subsections) == 1
                        else (
                            f"chapter-{chapter['chapter_no']:03d}-"
                            f"section-{section['section_no']:03d}-"
                            f"subsection-{subsection_no:03d}.json"
                        )
                    )
                    checkpoint_path = checkpoint_dir / checkpoint_name
                    checkpoint = self._load_checkpoint(
                        checkpoint_path,
                        rendered_prompt.rendered_hash,
                        schema_validator,
                        chapter,
                        target_section,
                        quality_checker,
                        valid_character_ids,
                        quality_config.min_characters,
                        quality_config.max_characters,
                        quality_config.require_event_mentions,
                        previous_state,
                        "scenario_outline_traceability" in context.shared_data,
                    )
                    if checkpoint is not None:
                        generated_section, state_after = checkpoint
                        context.trace_logger.log(
                            {
                                "run_id": context.run_id,
                                "step": self.name,
                                "event": (
                                    "section_checkpoint_loaded"
                                    if len(subsections) == 1
                                    else "subsection_checkpoint_loaded"
                                ),
                                "chapter_no": chapter["chapter_no"],
                                "section_no": section["section_no"],
                                "subsection_no": subsection_no,
                            }
                        )
                    else:
                        context.trace_logger.log(
                            {
                                "run_id": context.run_id,
                                "step": self.name,
                                "event": "subsection_generation_started",
                                "chapter_no": chapter["chapter_no"],
                                "section_no": section["section_no"],
                                "subsection_no": subsection_no,
                            }
                        )
                        generation_prompt = rendered_prompt.text
                        if "scenario_outline_traceability" in context.shared_data:
                            generation_prompt += (
                                "\n\nBEAT_FIRST_STATE_CONTRACT\n"
                                "The structured beat-first state realization rules above "
                                "are mandatory."
                            )
                        if retry_feedback:
                            generation_prompt += self._prompt_revision(retry_feedback)
                        response = generate_json_with_optional_timeout(
                            context.text_generation_provider,
                            prompt=generation_prompt,
                            model=context.config.text_generation.model,
                            temperature=context.config.temperature_for(self.name),
                            timeout_seconds=(
                                context.config.text_generation.timeout_override_for(
                                    self.name
                                )
                            ),
                        )
                        if len(response.data["scenario_sections"]) != 1:
                            raise ValueError(
                                "Subsection generation must return exactly one section"
                            )
                        generated_section = response.data["scenario_sections"][0]
                        self._restore_target_identity(
                            generated_section, chapter, section
                        )
                        removed_character_ids = (
                            self._normalize_character_state_updates(
                                generated_section, valid_character_ids
                            )
                        )
                        if removed_character_ids:
                            context.trace_logger.log(
                                {
                                    "run_id": context.run_id,
                                    "step": self.name,
                                    "event": "unknown_character_state_updates_removed",
                                    "chapter_no": chapter["chapter_no"],
                                    "section_no": section["section_no"],
                                    "subsection_no": subsection_no,
                                    "character_ids": sorted(removed_character_ids),
                                }
                            )
                        self._validate_target(generated_section, chapter, section)
                        if isinstance(
                            generated_section.get("narrative_blocks"), list
                        ):
                            self._normalize_block_ids(
                                generated_section,
                                chapter_no=chapter["chapter_no"],
                                section_no=section["section_no"],
                                subsection_no=subsection_no,
                            )
                        self._restore_generated_structure_contract(
                            generated_section,
                            target_section=target_section,
                            subsection=subsection,
                        )
                        schema_validator.validate(
                            schema_name=self.schema_name,
                            section="output",
                            instance=response.data,
                        )
                        self._validate_forward_progress(
                            generated_section,
                            previous_state=previous_state,
                            target_section=target_section,
                        )
                        if "scenario_outline_traceability" in context.shared_data:
                            validate_subsection_state_realization(
                                subsection=subsection,
                                generated_section=generated_section,
                            )
                        repair_input_tokens = 0
                        repair_output_tokens = 0
                        try:
                            quality_checker.check_section(
                                generated_section=generated_section,
                                outline_section=target_section,
                                valid_character_ids=valid_character_ids,
                                min_characters=quality_config.min_characters,
                                max_characters=quality_config.max_characters,
                                require_event_mentions=quality_config.require_event_mentions,
                            )
                            validate_body_interaction_realization(
                                outline_section=target_section,
                                generated_section=generated_section,
                            )
                        except ValueError as exc:
                            metrics = self._section_metrics(generated_section)
                            if self._is_locally_repairable_quality_error(exc):
                                context.trace_logger.log(
                                    {
                                        "run_id": context.run_id,
                                        "step": self.name,
                                        "event": "subsection_supplement_started",
                                        "chapter_no": chapter["chapter_no"],
                                        "section_no": section["section_no"],
                                        "subsection_no": subsection_no,
                                        "current_characters": metrics[
                                            "non_whitespace_characters"
                                        ],
                                        "minimum_characters": quality_config.min_characters,
                                    }
                                )
                                try:
                                    repair_response = generate_json_with_optional_timeout(
                                        context.text_generation_provider,
                                        prompt=self._supplement_prompt(
                                            generation_prompt,
                                            generated_section,
                                            failure_reason=str(exc),
                                            current_characters=metrics[
                                                "non_whitespace_characters"
                                            ],
                                            min_characters=quality_config.min_characters,
                                            target_characters=quality_config.target_characters,
                                            max_characters=quality_config.max_characters,
                                        ),
                                        model=context.config.text_generation.model,
                                        temperature=context.config.temperature_for(
                                            self.name
                                        ),
                                        timeout_seconds=(
                                            context.config.text_generation.timeout_override_for(
                                                self.name
                                            )
                                        ),
                                    )
                                    if len(repair_response.data["scenario_sections"]) != 1:
                                        raise ValueError(
                                            "Subsection supplement must return exactly one section"
                                        )
                                    repaired_section = repair_response.data[
                                        "scenario_sections"
                                    ][0]
                                    self._restore_target_identity(
                                        repaired_section, chapter, section
                                    )
                                    self._preserve_supplement_state_updates(
                                        original_section=generated_section,
                                        supplemented_section=repaired_section,
                                    )
                                    # If later validation still fails, persist the
                                    # latest prose repair rather than the older
                                    # pre-supplement candidate. This keeps diagnostics
                                    # and the next recovery attempt aligned with the
                                    # actual last model response.
                                    generated_section = repaired_section
                                    removed_character_ids = (
                                        self._normalize_character_state_updates(
                                            repaired_section, valid_character_ids
                                        )
                                    )
                                    if removed_character_ids:
                                        context.trace_logger.log(
                                            {
                                                "run_id": context.run_id,
                                                "step": self.name,
                                                "event": "unknown_character_state_updates_removed",
                                                "chapter_no": chapter["chapter_no"],
                                                "section_no": section["section_no"],
                                                "subsection_no": subsection_no,
                                                "character_ids": sorted(
                                                    removed_character_ids
                                                ),
                                            }
                                        )
                                    self._validate_target(
                                        repaired_section, chapter, section
                                    )
                                    if isinstance(
                                        repaired_section.get(
                                            "narrative_blocks"
                                        ),
                                        list,
                                    ):
                                        self._normalize_block_ids(
                                            repaired_section,
                                            chapter_no=chapter["chapter_no"],
                                            section_no=section["section_no"],
                                            subsection_no=subsection_no,
                                        )
                                    self._restore_generated_structure_contract(
                                        repaired_section,
                                        target_section=target_section,
                                        subsection=subsection,
                                    )
                                    schema_validator.validate(
                                        schema_name=self.schema_name,
                                        section="output",
                                        instance=repair_response.data,
                                    )
                                    self._validate_forward_progress(
                                        repaired_section,
                                        previous_state=previous_state,
                                        target_section=target_section,
                                    )
                                    if (
                                        "scenario_outline_traceability"
                                        in context.shared_data
                                    ):
                                        validate_subsection_state_realization(
                                            subsection=subsection,
                                            generated_section=repaired_section,
                                        )
                                    quality_checker.check_section(
                                        generated_section=repaired_section,
                                        outline_section=target_section,
                                        valid_character_ids=valid_character_ids,
                                        min_characters=quality_config.min_characters,
                                        max_characters=quality_config.max_characters,
                                        require_event_mentions=quality_config.require_event_mentions,
                                    )
                                    validate_body_interaction_realization(
                                        outline_section=target_section,
                                        generated_section=repaired_section,
                                    )
                                except ValueError as repair_exc:
                                    exc = repair_exc
                                    context.trace_logger.log(
                                        {
                                            "run_id": context.run_id,
                                            "step": self.name,
                                            "event": "subsection_supplement_failed",
                                            "chapter_no": chapter["chapter_no"],
                                            "section_no": section["section_no"],
                                            "subsection_no": subsection_no,
                                            "failure_reason": str(repair_exc),
                                        }
                                    )
                                else:
                                    generated_section = repaired_section
                                    repair_input_tokens = repair_response.input_tokens or 0
                                    repair_output_tokens = repair_response.output_tokens or 0
                                    context.trace_logger.log(
                                        {
                                            "run_id": context.run_id,
                                            "step": self.name,
                                            "event": "subsection_supplement_succeeded",
                                            "chapter_no": chapter["chapter_no"],
                                            "section_no": section["section_no"],
                                            "subsection_no": subsection_no,
                                            "metrics": self._section_metrics(
                                                generated_section
                                            ),
                                        }
                                    )
                                    exc = None
                            if exc is None:
                                pass
                            else:
                                self._write_rejected(
                                    checkpoint_path,
                                    generated_section,
                                    exc,
                                    quality_config,
                                )
                                context.trace_logger.log(
                                    {
                                        "run_id": context.run_id,
                                        "step": self.name,
                                        "event": "section_validation_failed",
                                        "chapter_no": chapter["chapter_no"],
                                        "section_no": section["section_no"],
                                        "subsection_no": subsection_no,
                                        "failure_reason": str(exc),
                                        "metrics": self._section_metrics(generated_section),
                                        "rejected_path": str(
                                            checkpoint_path.with_name(
                                                f"{checkpoint_path.stem}.rejected.json"
                                            )
                                        ),
                                    }
                                )
                                raise exc
                        state_after = advance_scenario_state(
                            previous_state,
                            chapter_no=chapter["chapter_no"],
                            subsection_no=subsection_no,
                            outline_section=target_section,
                            generated_section=generated_section,
                        )
                        self._write_checkpoint(
                            checkpoint_path,
                            rendered_prompt.rendered_hash,
                            generated_section,
                            state_after,
                        )
                        context.trace_logger.log(
                            {
                                "run_id": context.run_id,
                                "step": self.name,
                                "event": (
                                    "section_generated"
                                    if len(subsections) == 1
                                    else "subsection_generated"
                                ),
                                "chapter_no": chapter["chapter_no"],
                                "section_no": section["section_no"],
                                "subsection_no": subsection_no,
                                "checkpoint_path": str(checkpoint_path),
                            }
                        )
                        input_tokens += response.input_tokens or 0
                        output_tokens += response.output_tokens or 0
                        input_tokens += repair_input_tokens
                        output_tokens += repair_output_tokens
                    interaction_warnings = (
                        validate_body_interaction_realization(
                            outline_section=target_section,
                            generated_section=generated_section,
                        )
                    )
                    for warning in interaction_warnings:
                        context.trace_logger.log(
                            {
                                "run_id": context.run_id,
                                "step": self.name,
                                "event": "body_interaction_warning",
                                "chapter_no": chapter["chapter_no"],
                                "section_no": section["section_no"],
                                "subsection_no": subsection_no,
                                "warning_code": warning.code,
                                "message": warning.message,
                            }
                        )
                    merged_blocks.extend(generated_section["narrative_blocks"])
                    merged_updates = self._merge_state_updates(
                        merged_updates,
                        generated_section["state_updates"],
                    )
                    metrics = generated_section.get("structure_metrics")
                    if metrics is not None:
                        for field in merged_structure_metrics:
                            merged_structure_metrics[field] += metrics[field]
                    previous_state = state_after
                if merged_updates is None:
                    raise ValueError("Section generation produced no subsection updates")
                sections_out.append(
                    {
                        "chapter_no": chapter["chapter_no"],
                        "section_no": section["section_no"],
                        "section_title": section["section_title"],
                        "narrative_blocks": merged_blocks,
                        "structure_metrics": merged_structure_metrics,
                        "state_updates": merged_updates,
                    }
                )

        if "scenario_outline_traceability" in context.shared_data:
            self._validate_traceability_completion(
                context.shared_data["scenario_outline_traceability"],
                sections_out,
            )
            validate_final_beat_first_state(
                outline=outline,
                traceability=context.shared_data[
                    "scenario_outline_traceability"
                ],
                final_state=previous_state,
            )
        prompt = rendered_prompts[0]

        return StepResult(
            output={
                "scenario_sections": sections_out,
                "causal_debt_queue": previous_state["causal_debt_queue"],
            },
            prompt=prompt.text,
            prompt_version=prompt.version,
            prompt_hash=prompt.template_hash,
            model=context.config.model_name,
            temperature=context.config.temperature_for(self.name),
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            metadata={
                "section_prompt_count": len(sections_out),
                "subsection_prompt_count": len(rendered_prompts),
                "section_checkpoint_dir": str(checkpoint_dir),
                "target_characters": quality_config.target_characters,
                "accepted_character_range": [
                    quality_config.min_characters,
                    quality_config.max_characters,
                ],
            },
        )

    @staticmethod
    def _validate_traceability_completion(
        traceability: dict[str, Any],
        sections: list[dict[str, Any]],
    ) -> None:
        expected = [
            mapping["event_id"]
            for chapter in traceability["chapters"]
            for section in chapter["sections"]
            for mapping in section["beat_event_mappings"]
        ]
        completed = [
            event_id
            for section in sections
            for event_id in section["state_updates"]["completed_event_ids"]
        ]
        if completed != expected:
            raise ValueError(
                "Generated prose event completion differs from beat-first "
                "traceability order or coverage"
            )

    @staticmethod
    def _reconcile_unresolved_element_budget(
        subsection: dict[str, Any],
    ) -> None:
        """Derive the unresolved-element budget from this realization's plan.

        This also repairs outlines persisted before multi-scene beat budgets were
        scoped to the first realization.
        """
        budget = subsection.get("structural_budget")
        planned = subsection.get("planned_state_updates")
        if budget is not None and planned is not None:
            budget["unresolved_elements_required"] = len(
                planned.get("opened_thread_ids", [])
            )

    @staticmethod
    def _subsections_for(
        section: dict[str, Any], count: int
    ) -> list[dict[str, Any]]:
        existing = section.get("subsections")
        if existing and len(existing) == count:
            return existing
        events = section["key_events"]
        assigned_events = [
            GenerateOutlineStep._events_for_subsection(events, count, index)[0]
            for index in range(1, count + 1)
        ]
        subsections = []
        for index, event in enumerate(assigned_events, start=1):
            previous_event = assigned_events[index - 2] if index > 1 else None
            next_event = assigned_events[index] if index < count else None
            subsections.append({
                "subsection_no": index,
                "subsection_title": f"Beat {section['section_no']}-{index}",
                "subsection_purpose": (
                    f"{section['section_purpose']} (beat {index} of {count})"
                ),
                "key_events": [event],
                "start_state": (
                    "Begin after the cumulative recent_context."
                    if previous_event is None
                    else (
                        "The previous outcome is already complete: "
                        f"{previous_event['description']}"
                    )
                ),
                "state_change": event,
                "end_state": (
                    f"Complete '{event['description']}' and hand off to "
                    f"'{next_event['description']}'."
                    if next_event is not None
                    else (
                        f"Complete '{event['description']}' and establish the next "
                        "section state."
                    )
                ),
                "psychological_focus": {
                    "source_dynamic_ids": [],
                    "active_character_ids": [],
                    "expression_channel": "none",
                    "conversation_onset": None,
                    "surface_conflict": None,
                    "underlying_conflict": None,
                    "protected_self_images": [],
                    "active_misreadings": [],
                    "unspoken_material": [],
                    "intended_change": None,
                },
                "planned_state_updates": {
                    "character_locations": [],
                    "possessions": [],
                    "known_information": [event["description"]],
                    "relationship_changes": [],
                    "introduced_entities": [],
                    "opened_thread_ids": [],
                    "resolved_thread_ids": [],
                    "planted_clue_ids": [],
                    "paid_off_clue_ids": [],
                    "character_arc_changes": [],
                    "resulting_state_summary": (
                        f"The story has completed {event['description']}"
                    ),
                },
                "must_not_repeat": [
                    "Do not restart prior setup.",
                    (
                        "Do not replay the previous section."
                        if previous_event is None
                        else f"Do not replay '{previous_event['description']}'."
                    ),
                ],
            })
        return subsections

    @staticmethod
    def _normalize_block_ids(
        section: dict[str, Any], *, chapter_no: int, section_no: int, subsection_no: int
    ) -> None:
        for index, block in enumerate(section["narrative_blocks"], start=1):
            block["block_id"] = (
                f"b-{chapter_no}-{section_no}-{subsection_no}-{index:03d}"
            )

    @staticmethod
    def _restore_generated_structure_contract(
        generated: dict[str, Any],
        *,
        target_section: dict[str, Any],
        subsection: dict[str, Any],
    ) -> None:
        """Keep plan-derived identifiers and metrics out of model responsibility."""
        if isinstance(generated.get("state_updates"), dict):
            generated["state_updates"]["completed_event_ids"] = [
                event["event_id"] for event in target_section["key_events"]
            ]
        budget = subsection.get("structural_budget")
        if budget:
            generated["structure_metrics"] = {
                "scene_count": budget["scene_count"],
                "state_change_count": budget["state_changes_required"],
                "major_decision_count": budget[
                    "major_decisions_required"
                ],
            }

    @staticmethod
    def _merge_state_updates(
        accumulated: dict[str, Any] | None,
        updates: dict[str, Any],
    ) -> dict[str, Any]:
        if accumulated is None:
            accumulated = {
                "character_locations": [],
                "possessions": [],
                "known_information": [],
                "explained_concepts": [],
                "demonstrated_claims": [],
                "forbidden_restatements": [],
                "relationship_changes": [],
                "introduced_entities": [],
                "unresolved_plot_threads": [],
                "resolved_plot_threads": [],
                "state_change_evidence": [],
                "completed_event_ids": [],
                "continuity_summary": updates["continuity_summary"],
            }

        for field, identity_key in (
            ("character_locations", "character_id"),
            ("possessions", "character_id"),
            ("introduced_entities", "entity_id"),
            ("state_change_evidence", "state_change_id"),
        ):
            by_identity = {
                item[identity_key]: item for item in accumulated[field]
            }
            for item in updates[field]:
                identity = item[identity_key]
                if (
                    field == "state_change_evidence"
                    and identity in by_identity
                    and by_identity[identity] != item
                ):
                    raise ValueError(
                        f"State change evidence ID {identity!r} was reused "
                        "with different data"
                    )
                by_identity[identity] = item
            accumulated[field] = list(by_identity.values())

        for field in (
            "known_information",
            "explained_concepts",
            "demonstrated_claims",
            "forbidden_restatements",
            "relationship_changes",
            "unresolved_plot_threads",
            "resolved_plot_threads",
            "completed_event_ids",
        ):
            accumulated[field] = list(
                dict.fromkeys([*accumulated[field], *updates.get(field, [])])
            )
        accumulated["continuity_summary"] = updates["continuity_summary"]
        return accumulated

    def _write_rejected(
        self,
        checkpoint_path: Path,
        generated_section: dict[str, Any],
        error: Exception,
        quality_config: Any,
    ) -> None:
        rejected_path = checkpoint_path.with_name(
            f"{checkpoint_path.stem}.rejected.json"
        )
        rejected_path.parent.mkdir(parents=True, exist_ok=True)
        temporary_path = rejected_path.with_suffix(".tmp")
        temporary_path.write_text(
            json.dumps(
                {
                    "failure_reason": str(error),
                    "metrics": self._section_metrics(generated_section),
                    "required": {
                        "target_characters": quality_config.target_characters,
                        "min_characters": quality_config.min_characters,
                        "max_characters": quality_config.max_characters,
                    },
                    "section": generated_section,
                },
                ensure_ascii=False,
                indent=2,
            ),
            encoding="utf-8",
        )
        temporary_path.replace(rejected_path)

    def _load_checkpoint(
        self,
        path: Path,
        prompt_hash: str,
        validator: StepSchemaValidator,
        chapter: dict[str, Any],
        target_section: dict[str, Any],
        quality_checker: ScenarioBodyQualityChecker,
        valid_character_ids: set[str],
        min_characters: int,
        max_characters: int,
        require_event_mentions: bool,
        previous_state: dict[str, Any],
        enforce_planned_state: bool,
    ) -> tuple[dict[str, Any], dict[str, Any]] | None:
        if not path.exists():
            return None
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return None
        if payload.get("prompt_hash") != prompt_hash:
            return None
        section = payload.get("section")
        state_after = payload.get("state_after")
        try:
            self._restore_target_identity(section, chapter, target_section)
            self._normalize_character_state_updates(
                section, valid_character_ids
            )
            self._restore_generated_structure_contract(
                section,
                target_section=target_section,
                subsection=target_section["subsections"][0],
            )
            validator.validate(
                schema_name=self.schema_name,
                section="output",
                instance={"scenario_sections": [section]},
            )
            self._validate_target(section, chapter, target_section)
            self._validate_forward_progress(
                section,
                previous_state=previous_state,
                target_section=target_section,
            )
            quality_checker.check_section(
                generated_section=section,
                outline_section=target_section,
                valid_character_ids=valid_character_ids,
                min_characters=min_characters,
                max_characters=max_characters,
                require_event_mentions=require_event_mentions,
            )
            validate_body_interaction_realization(
                outline_section=target_section,
                generated_section=section,
            )
            if enforce_planned_state:
                subsection = target_section["subsections"][0]
                validate_subsection_state_realization(
                    subsection=subsection,
                    generated_section=section,
                )
            validate_scenario_state(
                state_after,
                expected_character_ids=valid_character_ids,
            )
            if state_after["current_section"] != {
                "chapter_no": chapter["chapter_no"],
                "section_no": target_section["section_no"],
            }:
                raise ValueError("Checkpoint state does not match its generated section")
            expected_subsection = int(
                Path(path).stem.rsplit("-subsection-", 1)[-1]
            ) if "-subsection-" in Path(path).stem else 1
            if state_after["current_subsection"] != expected_subsection:
                raise ValueError("Checkpoint state does not match its generated subsection")
            recomputed_state = advance_scenario_state(
                previous_state,
                chapter_no=chapter["chapter_no"],
                subsection_no=expected_subsection,
                outline_section=target_section,
                generated_section=section,
            )
            if state_after != recomputed_state:
                raise ValueError(
                    "Checkpoint state_after cannot be reproduced from the prior state"
                )
        except (KeyError, TypeError, ValueError):
            return None
        return section, state_after

    @classmethod
    def _validate_forward_progress(
        cls,
        generated_section: dict[str, Any],
        *,
        previous_state: dict[str, Any],
        target_section: dict[str, Any],
    ) -> None:
        completed_event_ids = {
            item["event_id"] for item in previous_state.get("occurred_events", [])
        }
        target_event_ids = {
            event["event_id"] for event in target_section["key_events"]
        }
        repeated_event_ids = target_event_ids & completed_event_ids
        if repeated_event_ids:
            raise ValueError(
                "Subsection target attempts to replay completed events: "
                f"{sorted(repeated_event_ids)}"
            )

        body_text = "".join(
            str(block.get("text", ""))
            for block in generated_section.get("narrative_blocks", [])
        )
        normalized_body = re.sub(r"\s+", "", body_text).casefold()
        leaked_event_ids = {
            event_id
            for event_id in completed_event_ids | target_event_ids
            if re.sub(r"\s+", "", event_id).casefold() in normalized_body
        }
        if leaked_event_ids:
            raise ValueError(
                "Subsection body exposes internal event IDs: "
                f"{sorted(leaked_event_ids)}"
            )

        ledger = previous_state.get("explanation_ledger", {})
        explained_before = {
            cls._normalize_ledger_text(item)
            for item in ledger.get("explained_concepts", [])
        }
        demonstrated_before = {
            cls._normalize_ledger_text(item)
            for item in ledger.get("demonstrated_claims", [])
        }
        forbidden_before = {
            cls._normalize_ledger_text(item)
            for item in ledger.get("forbidden_restatements", [])
        }
        updates = generated_section["state_updates"]
        repeated_explanations = {
            item
            for item in updates.get("explained_concepts", [])
            if cls._normalize_ledger_text(item)
            in explained_before | demonstrated_before | forbidden_before
        }
        if repeated_explanations:
            raise ValueError(
                "Subsection repeats concepts already explained or closed: "
                f"{sorted(repeated_explanations)}"
            )
        repeated_demonstrations = {
            item
            for item in updates.get("demonstrated_claims", [])
            if cls._normalize_ledger_text(item)
            in demonstrated_before | forbidden_before
        }
        if repeated_demonstrations:
            raise ValueError(
                "Subsection repeats claims already demonstrated or closed: "
                f"{sorted(repeated_demonstrations)}"
            )
        restated_forbidden = {
            item
            for item in ledger.get("forbidden_restatements", [])
            if cls._normalize_ledger_text(item)
            and cls._normalize_ledger_text(item) in normalized_body
        }
        if restated_forbidden:
            raise ValueError(
                "Subsection restates forbidden prior conclusions: "
                f"{sorted(restated_forbidden)}"
            )

        previous_summary = previous_state.get("recent_context")
        current_summary = generated_section["state_updates"]["continuity_summary"]
        if previous_summary and cls._text_similarity(
            previous_summary, current_summary
        ) >= 0.92:
            raise ValueError(
                "Continuity summary is too similar to the previous scene; the "
                "subsection must create a new state instead of replaying it"
            )

    @staticmethod
    def _normalize_ledger_text(value: str) -> str:
        return re.sub(r"\s+", "", value).casefold()

    @staticmethod
    def _text_similarity(left: str, right: str) -> float:
        def trigrams(value: str) -> set[str]:
            normalized = re.sub(r"\s+", "", value).casefold()
            if len(normalized) < 3:
                return {normalized} if normalized else set()
            return {normalized[index:index + 3] for index in range(len(normalized) - 2)}

        left_parts = trigrams(left)
        right_parts = trigrams(right)
        union = left_parts | right_parts
        return len(left_parts & right_parts) / len(union) if union else 1.0

    @staticmethod
    def _section_metrics(section: dict[str, Any]) -> dict[str, int]:
        blocks = section.get("narrative_blocks", [])
        return {
            "non_whitespace_characters": sum(
                not character.isspace()
                for block in blocks
                for character in str(block.get("text", ""))
            ),
            "narration_blocks": sum(block.get("type") == "narration" for block in blocks),
            "dialogue_blocks": sum(block.get("type") == "dialogue" for block in blocks),
            "total_blocks": len(blocks),
        }

    @staticmethod
    def _is_locally_repairable_quality_error(error: Exception) -> bool:
        return isinstance(
            error,
            LocallyRepairableScenarioQualityError,
        )

    @staticmethod
    def _preserve_supplement_state_updates(
        *,
        original_section: dict[str, Any],
        supplemented_section: dict[str, Any],
    ) -> None:
        """Keep a prose-only supplement from rewriting story state."""
        supplemented_section["state_updates"] = deepcopy(
            original_section["state_updates"]
        )

    @staticmethod
    def _supplement_prompt(
        original_prompt: str,
        generated_section: dict[str, Any],
        *,
        failure_reason: str,
        current_characters: int,
        min_characters: int,
        target_characters: int,
        max_characters: int,
    ) -> str:
        desired_characters = min(
            max_characters,
            max(target_characters, min_characters + 150),
        )
        minimum_addition = max(0, min_characters - current_characters)
        ratio_guidance = ""
        if "dialogue ratio must be" in failure_reason:
            ratio_guidance += (
                "The defect is dialogue character share, not dialogue block "
                "count. Increase the amount of psychologically motivated speech "
                "by deepening existing negotiation, concealment, concession, "
                "reaction, or relationship tension. Recast suitable explanatory "
                "narration as speech only where the current action naturally "
                "prompts it. Do not force extra conversational turns.\n"
            )
        if "narration ratio must be" in failure_reason:
            ratio_guidance += (
                "Rebalance narration and dialogue by non-whitespace character "
                "count toward the stated target. Preserve enough narration for "
                "action, interior response, nonverbal behavior, and transitions; "
                "do not solve the ratio with greetings, filler, or a long "
                "monologue.\n"
            )
        return (
            f"{original_prompt}\n\n"
            "SUPPLEMENTAL EXPANSION PHASE\n"
            "The previous JSON is structurally valid but failed a local quality check. "
            "Revise that existing section instead of replacing its story with a "
            "different scene. Preserve established facts, event order, speakers, "
            "and the intent of existing dialogue. Add useful reactions, actions, "
            "causal consequences, and transition details; do not pad with repetition "
            "or one long monologue.\n"
            "This is a prose-only expansion. The application preserves state_updates "
            "from the previous JSON, so do not introduce new events or state changes.\n"
            f"Validation failure: {failure_reason}\n"
            f"Current length: {current_characters} non-whitespace characters.\n"
            f"At least {minimum_addition} additional characters are required.\n"
            f"Aim for {desired_characters} total characters and remain within "
            f"{min_characters}-{max_characters}.\n"
            f"{ratio_guidance}"
            "Do not add, remove, split, or merge dialogue merely to target a block "
            "count. Let the local psychological_focus determine whether speech, "
            "nonverbal behavior, or internal perception is appropriate.\n"
            "Correct the stated validation failure while preserving every other "
            "schema, continuity, event-completion, and state-update requirement.\n"
            "Return only the complete revised JSON object using the original output "
            "schema.\n\n"
            "PREVIOUS GENERATED JSON\n"
            f"{json.dumps({'scenario_sections': [generated_section]}, ensure_ascii=False, indent=2)}"
        )

    @staticmethod
    def _prompt_revision(failure_reason: str) -> str:
        reasons = [line.strip() for line in failure_reason.splitlines() if line.strip()]
        bullet_list = "\n".join(f"- {reason}" for reason in reasons)
        return (
            "\n\nPROMPT REVISION\n"
            "前回の生成結果には次の問題がありました:\n"
            f"{bullet_list}\n\n"
            "問題を修正し、他の要件を維持したJSONだけを再出力してください。"
        )

    @staticmethod
    def _write_checkpoint(
        path: Path,
        prompt_hash: str,
        section: dict[str, Any],
        state_after: dict[str, Any],
    ) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        temp_path = path.with_suffix(".tmp")
        temp_path.write_text(
            json.dumps(
                {
                    "prompt_hash": prompt_hash,
                    "section": section,
                    "state_after": state_after,
                },
                ensure_ascii=False,
                indent=2,
            ),
            encoding="utf-8",
        )
        temp_path.replace(path)

    @staticmethod
    def _normalize_character_state_updates(
        generated: dict[str, Any], valid_character_ids: set[str]
    ) -> set[str]:
        """Keep dynamic NPCs as entities, not canonical character-state keys."""
        updates = generated["state_updates"]
        removed = {
            item["character_id"]
            for field in ("character_locations", "possessions")
            for item in updates[field]
            if item["character_id"] not in valid_character_ids
        }
        for field in ("character_locations", "possessions"):
            updates[field] = [
                item
                for item in updates[field]
                if item["character_id"] in valid_character_ids
            ]
        return removed

    @staticmethod
    def _restore_target_identity(
        generated: dict[str, Any],
        chapter: dict[str, Any],
        section: dict[str, Any],
    ) -> None:
        """Keep outline identity authoritative over prose-model paraphrases."""
        generated["chapter_no"] = chapter["chapter_no"]
        generated["section_no"] = section["section_no"]
        generated["section_title"] = section["section_title"]
        for update in generated.get("state_updates", {}).get(
            "character_locations", []
        ):
            if update.get("location") == section["scene_location"]:
                update["location_id"] = section["scene_location_id"]

    @staticmethod
    def _validate_target(
        generated: dict[str, Any],
        chapter: dict[str, Any],
        section: dict[str, Any],
    ) -> None:
        expected = (
            chapter["chapter_no"],
            section["section_no"],
            section["section_title"],
        )
        actual = (
            generated["chapter_no"],
            generated["section_no"],
            generated["section_title"],
        )
        if actual != expected:
            raise ValueError(
                f"Generated section does not match target: expected {expected}, got {actual}"
            )


class GenerateDialogueTagsStep(Step):
    name = "step-05-generate-dialogue-tags"
    schema_name = "step-05-generate-dialogue-tags.schema.json"
    input_keys = ("character_profiles", "scenario_sections")

    _EXPRESSION_MARKERS: dict[str, tuple[str, ...]] = {
        "angry": (
            "怒",
            "許さ",
            "ふざけ",
            "納得でき",
            "責任を取",
            "約束の根拠",
            "angry",
            "damn",
        ),
        "sad": (
            "悲",
            "つら",
            "泣",
            "ごめん",
            "すまない",
            "失った",
            "失う",
            "解雇",
            "内定取り消し",
            "解散",
            "消滅",
            "sad",
        ),
        "worried": (
            "心配",
            "不安",
            "大丈夫",
            "資金",
            "支払い",
            "決済",
            "延期",
            "難航",
            "足りない",
            "間に合",
            "無理",
            "できない",
            "worry",
        ),
        "confused": (
            "どういう",
            "わから",
            "なぜ",
            "どうして",
            "何を",
            "いつ",
            "ですか",
            "でしょうか",
            "なのか",
            "?",
            "？",
        ),
        "surprised": (
            "まさか",
            "本当",
            "えっ",
            "想定外",
            "予想を超",
            "驚",
            "!",
            "！",
        ),
        "smile": (
            "ありがとう",
            "うれし",
            "よかった",
            "笑",
            "成功",
            "大ヒット",
            "支持",
            "glad",
        ),
        "determined": (
            "必ず",
            "絶対",
            "やる",
            "進め",
            "決め",
            "守る",
            "残す",
            "続ける",
            "引き受け",
            "つもり",
        ),
        "serious": (
            "条件",
            "契約",
            "権利",
            "融資",
            "責任",
            "確認",
            "工程",
            "仕様",
            "納期",
            "支払い",
            "数字",
            "説明",
        ),
        "thinking": (
            "検討",
            "考え",
            "見積",
            "判断",
            "選択",
            "可能性",
            "余地",
            "どうすれば",
        ),
        "doubtful": (
            "しかし",
            "ただ",
            "本当に",
            "保証",
            "とは限ら",
            "だろうか",
            "疑",
            "納得",
        ),
        "nervous": (
            "もし",
            "怖",
            "恐",
            "緊張",
            "落ち着",
            "自分たち",
            "どうなる",
        ),
        "shocked": (
            "解雇",
            "内定取り消し",
            "倒産",
            "決済不能",
            "破綻",
            "消滅",
            "そんな",
        ),
        "relieved": (
            "間に合った",
            "完成した",
            "発売でき",
            "助かった",
            "安心",
            "よかった",
        ),
        "confident": (
            "できます",
            "進めます",
            "任せ",
            "成功",
            "広げ",
            "中核",
            "投資",
            "未来",
            "理念",
            "新事業",
            "可能性",
            "変えられ",
        ),
        "embarrassed": (
            "すみません",
            "申し訳",
            "言いにく",
            "恥",
            "面目",
        ),
    }

    def run(self, context: StepContext) -> StepResult:
        profiles = {
            profile["character_id"]: profile
            for profile in context.shared_data["character_profiles"]
        }
        outline_by_location = {
            (chapter["chapter_no"], section["section_no"]): section
            for chapter in context.shared_data.get(
                "scenario_outline", {}
            ).get("chapters", [])
            for section in chapter.get("sections", [])
        }
        tags: list[dict[str, Any]] = []
        for section in context.shared_data["scenario_sections"]:
            outline_section = outline_by_location.get(
                (section["chapter_no"], section["section_no"])
            )
            blocks = section["narrative_blocks"]
            for block_index, block in enumerate(blocks):
                if block["type"] != "dialogue":
                    continue
                speaker_id = block["speaker_id"]
                profile = profiles[speaker_id]
                local_context = self._local_expression_context(
                    blocks=blocks,
                    block_index=block_index,
                    block_id=str(block["block_id"]),
                    speaker_id=speaker_id,
                    outline_section=outline_section,
                )
                expression, reason = self._infer_expression(
                    str(block["text"]),
                    profile["emotion_model"]["available_expressions"],
                    preferred=profile["emotion_model"].get(
                        "preferred_expressions", []
                    ),
                    expression_rules=profile["emotion_model"].get(
                        "expression_rules", []
                    ),
                    local_context=local_context,
                )
                tags.append(
                    {
                        "chapter_no": section["chapter_no"],
                        "section_no": section["section_no"],
                        "block_id": block["block_id"],
                        "speaker_id": speaker_id,
                        "expression": expression,
                        "emotion_reason": reason,
                    }
                )

        self._validate_expression_variation(tags, profiles)
        return StepResult(
            output={"dialogue_expression_tags": tags},
            model="deterministic-rule-based",
            temperature=context.config.temperature_for(self.name),
            metadata={"dialogue_tag_count": len(tags)},
        )

    @staticmethod
    def _subsection_no_from_block_id(block_id: str) -> int | None:
        match = re.match(r"^b-\d+-\d+-(\d+)-", block_id)
        return int(match.group(1)) if match else None

    @classmethod
    def _local_expression_context(
        cls,
        *,
        blocks: list[dict[str, Any]],
        block_index: int,
        block_id: str,
        speaker_id: str,
        outline_section: dict[str, Any] | None,
    ) -> str:
        nearby_narration = " ".join(
            str(blocks[index].get("text", ""))
            for index in range(
                max(0, block_index - 1),
                min(len(blocks), block_index + 2),
            )
            if index != block_index
            and blocks[index].get("type") == "narration"
        )
        if outline_section is None:
            return nearby_narration

        subsection_no = cls._subsection_no_from_block_id(block_id)
        subsection = next(
            (
                item
                for item in outline_section.get("subsections", [])
                if item.get("subsection_no") == subsection_no
            ),
            None,
        )
        if subsection is None and len(
            outline_section.get("subsections", [])
        ) == 1:
            subsection = outline_section["subsections"][0]
        if subsection is None:
            return " ".join(
                (
                    nearby_narration,
                    str(outline_section.get("section_purpose", "")),
                    str(outline_section.get("scene_activity", "")),
                    str(outline_section.get("scene_phase", "")),
                )
            )

        character_state = next(
            (
                state
                for state in subsection.get("character_states", [])
                if state.get("character_id") == speaker_id
            ),
            {},
        )
        focus = subsection.get("psychological_focus", {})
        character_focus = [
            item
            for field in (
                "protected_self_images",
                "active_misreadings",
                "unspoken_material",
            )
            for item in focus.get(field, [])
            if item.get("character_id") == speaker_id
        ]
        return " ".join(
            (
                nearby_narration,
                str(outline_section.get("section_purpose", "")),
                str(outline_section.get("scene_activity", "")),
                str(subsection.get("subsection_purpose", "")),
                str(subsection.get("start_state", "")),
                str(subsection.get("end_state", "")),
                json.dumps(character_state, ensure_ascii=False),
                json.dumps(character_focus, ensure_ascii=False),
                json.dumps(
                    focus.get("intended_change"),
                    ensure_ascii=False,
                ),
            )
        )

    @classmethod
    def _infer_expression(
        cls,
        text: str,
        available: list[str],
        *,
        preferred: list[str] | None = None,
        expression_rules: list[dict[str, Any]] | None = None,
        local_context: str = "",
    ) -> tuple[str, str]:
        normalized = text.casefold()
        available_set = set(available)
        preferred_order = {
            expression: index
            for index, expression in enumerate(preferred or [])
        }
        context_normalized = local_context.casefold()
        scores = {
            expression: 0.0
            for expression in available
            if expression != "neutral"
        }
        direct_hits: dict[str, list[str]] = {
            expression: [] for expression in scores
        }
        context_hits: dict[str, list[str]] = {
            expression: [] for expression in scores
        }
        profile_hits: dict[str, list[str]] = {
            expression: [] for expression in scores
        }

        for expression, markers in cls._EXPRESSION_MARKERS.items():
            if expression not in scores:
                continue
            for marker in markers:
                folded_marker = marker.casefold()
                if folded_marker in normalized:
                    scores[expression] += 3.0
                    direct_hits[expression].append(marker)
                elif folded_marker in context_normalized:
                    scores[expression] += 0.75
                    context_hits[expression].append(marker)

        all_markers = {
            marker.casefold(): marker
            for markers in cls._EXPRESSION_MARKERS.values()
            for marker in markers
            if len(marker) >= 2
        }
        for rule in expression_rules or []:
            expression = str(rule.get("expression", ""))
            if expression not in scores:
                continue
            condition = str(rule.get("condition", "")).casefold()
            condition_markers = [
                original
                for folded, original in all_markers.items()
                if folded in condition
            ]
            direct_matched = [
                marker
                for marker in condition_markers
                if marker.casefold() in normalized
            ]
            context_matched = [
                marker
                for marker in condition_markers
                if marker.casefold() not in normalized
                and marker.casefold() in context_normalized
            ]
            if direct_matched:
                scores[expression] += 7.0 + min(
                    2.0, len(direct_matched) * 0.5
                )
                profile_hits[expression].extend(direct_matched)
            elif context_matched:
                scores[expression] += 1.5 + min(
                    1.0, len(context_matched) * 0.25
                )
                profile_hits[expression].extend(context_matched)

        if not scores or max(scores.values(), default=0.0) <= 0:
            if "neutral" in available_set:
                return "neutral", "台詞・前後描写・人物別ルールに明確な感情根拠がない"
            return available[0], "利用可能な表情から既定値を選択"

        def rank(expression: str) -> tuple[float, int, int, int]:
            return (
                scores[expression],
                len(profile_hits[expression]),
                len(direct_hits[expression]),
                -preferred_order.get(expression, len(available)),
            )

        expression = max(scores, key=rank)
        if profile_hits[expression]:
            evidence = "、".join(
                dict.fromkeys(profile_hits[expression])
            )
            reason = f"人物別表情ルールと局所文脈に対応: {evidence}"
        elif direct_hits[expression]:
            evidence = "、".join(
                dict.fromkeys(direct_hits[expression])
            )
            reason = f"台詞中の感情手掛かり: {evidence}"
        else:
            evidence = "、".join(
                dict.fromkeys(context_hits[expression])
            )
            reason = f"前後描写・局所心理の手掛かり: {evidence}"
        return expression, reason

    @staticmethod
    def _validate_expression_variation(
        tags: list[dict[str, Any]],
        profiles: dict[str, dict[str, Any]],
    ) -> None:
        if len(tags) < 4 or any(
            tag["expression"] != "neutral" for tag in tags
        ):
            return
        speakers = {tag["speaker_id"] for tag in tags}
        if not any(
            any(
                rule.get("expression") != "neutral"
                for rule in profiles[speaker_id]["emotion_model"].get(
                    "expression_rules", []
                )
            )
            for speaker_id in speakers
        ):
            return
        raise ValueError(
            "Dialogue expression inference collapsed to neutral for every "
            f"dialogue block ({len(tags)} blocks); use character expression "
            "rules and local psychological context"
        )


class RenderHtmlStep(Step):
    name = "step-06-render-html"
    schema_name = "step-06-render-html.schema.json"
    input_keys = (
        "scenario_outline",
        "scenario_sections",
        "dialogue_expression_tags",
        "character_image_assets",
    )

    def prepare_context(self, context: StepContext) -> None:
        loaded = PipelineArtifactLoader(Path(context.artifacts_dir)).load_missing(
            context.shared_data,
            required_keys=self.input_keys,
            optional_keys=("character_profiles",),
        )
        if loaded:
            context.trace_logger.log(
                {
                    "run_id": context.run_id,
                    "step": self.name,
                    "event": "artifacts_auto_loaded",
                    "outputs": list(loaded),
                }
            )

    def run(self, context: StepContext) -> StepResult:
        outline = context.shared_data["scenario_outline"]
        sections = context.shared_data["scenario_sections"]
        tags = context.shared_data["dialogue_expression_tags"]
        run_root = Path(context.artifacts_dir).parent
        writer = HtmlOutputWriter(run_root)
        resolver = CharacterAssetResolver.from_pipeline_data(
            context.shared_data,
            run_root=run_root,
            verify_files=True,
        )
        sections_by_location = {
            (section["chapter_no"], section["section_no"]): section
            for section in sections
        }

        index_relative = writer.write("index.html", render_index_page(outline=outline))
        chapter_pages: list[dict[str, Any]] = []
        section_pages: list[dict[str, Any]] = []

        for chapter in outline["chapters"]:
            chapter_no = int(chapter["chapter_no"])
            chapter_dir = f"chapter-{chapter_no}"
            chapter_relative = writer.write(
                f"{chapter_dir}/index.html",
                render_chapter_page(
                    work_title=outline["title"],
                    chapter=chapter,
                    outline=outline,
                ),
            )
            chapter_pages.append(
                {"chapter_no": chapter_no, "path": chapter_relative}
            )

            for outline_section in chapter["sections"]:
                section_no = int(outline_section["section_no"])
                section = sections_by_location[(chapter_no, section_no)]
                section_relative = writer.write(
                    f"{chapter_dir}/section-{section_no}.html",
                    render_section_page(
                        work_title=outline["title"],
                        chapter=chapter,
                        section=section,
                        dialogue_tags=tags,
                        asset_resolver=resolver,
                        outline=outline,
                    ),
                )
                section_pages.append(
                    {
                        "chapter_no": chapter_no,
                        "section_no": section_no,
                        "path": section_relative,
                    }
                )

        rendering = []
        for tag in tags:
            resolved = resolver.resolve(
                tag["speaker_id"],
                tag["expression"],
                relative_to=f"chapter-{tag['chapter_no']}",
            )
            rendering.append(
                {
                    "chapter_no": tag["chapter_no"],
                    "section_no": tag["section_no"],
                    "block_id": tag["block_id"],
                    "speaker_id": tag["speaker_id"],
                    "speaker_name": resolved.speaker_name,
                    "expression": tag["expression"],
                    "image_path": resolved.image_path,
                    "alt": resolved.alt,
                    "is_fallback": resolved.is_fallback,
                }
            )

        validation = HtmlOutputValidator(run_root).validate(
            [
                index_relative,
                *(page["path"] for page in chapter_pages),
                *(page["path"] for page in section_pages),
            ]
        )

        return StepResult(
            output={
                "rendered_html_pages": {
                    "index_path": index_relative,
                    "chapter_pages": chapter_pages,
                    "section_pages": section_pages,
                },
                "dialogue_speaker_image_rendering": rendering,
            },
            model="deterministic-template-renderer",
            temperature=context.config.temperature_for(self.name),
            metadata={
                "html_page_count": 1 + len(chapter_pages) + len(section_pages),
                "validated_link_count": validation.link_count,
                "validated_image_count": validation.image_count,
                "dialogue_rendering_count": len(rendering),
            },
        )


def build_minimal_steps(
    *,
    include_planning_input_generation: bool = False,
    include_scenario_review: bool = False,
    include_beat_first_outline: bool = False,
) -> list[Step]:
    if include_beat_first_outline:
        from .beat_first_steps import build_beat_first_steps

        steps = [
            GenerateCharacterProfilesStep(),
            *build_beat_first_steps(),
            GenerateCharacterImagesStep(),
            GenerateSectionsStep(),
            GenerateDialogueTagsStep(),
            RenderHtmlStep(),
        ]
        if include_scenario_review:
            from .scenario_review import ReviewSectionsStep

            sections_index = next(
                index
                for index, step in enumerate(steps)
                if step.name == "step-04-generate-sections"
            )
            steps.insert(sections_index + 1, ReviewSectionsStep())
        from .causal_debt_ending_review import ReviewCausalDebtEndingsStep
        from .final_polish import FinalPolishStep, ValidateFinalPolishStateStep
        from .story_state_snapshot import SnapshotStoryStateStep

        content_anchor_name = (
            "step-04-review-sections"
            if any(step.name == "step-04-review-sections" for step in steps)
            else "step-04-generate-sections"
        )
        content_anchor_index = next(
            index
            for index, step in enumerate(steps)
            if step.name == content_anchor_name
        )
        steps.insert(content_anchor_index + 1, SnapshotStoryStateStep())
        steps.insert(content_anchor_index + 2, ReviewCausalDebtEndingsStep())
        steps.insert(content_anchor_index + 3, FinalPolishStep())
        steps.insert(content_anchor_index + 4, ValidateFinalPolishStateStep())
        if include_planning_input_generation:
            steps.insert(0, GeneratePlanningInputStep())
        return steps

    steps: list[Step] = [
        GenerateCharacterProfilesStep(),
        GenerateOutlineStep(),
        GenerateCharacterImagesStep(),
        GenerateSectionsStep(),
        GenerateDialogueTagsStep(),
        RenderHtmlStep(),
    ]
    if include_scenario_review:
        from .scenario_review import ReviewOutlineStep, ReviewSectionsStep

        steps.insert(2, ReviewOutlineStep())
        sections_index = next(
            index
            for index, step in enumerate(steps)
            if step.name == "step-04-generate-sections"
        )
        steps.insert(sections_index + 1, ReviewSectionsStep())
    if include_planning_input_generation:
        steps.insert(0, GeneratePlanningInputStep())
    return steps
