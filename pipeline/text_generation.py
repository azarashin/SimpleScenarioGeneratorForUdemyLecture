from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import Iterable
from copy import deepcopy
from dataclasses import dataclass, field
import os
import json
import re
from typing import Any


class LLMResponseFormatError(ValueError):
    """Raised when an LLM response is not exactly one JSON object."""


def extract_llm_json_text(raw_response: str) -> str:
    """Extract a bare JSON object text while rejecting any surrounding content."""
    if not isinstance(raw_response, str) or not raw_response.strip():
        raise LLMResponseFormatError("LLM response is empty")

    stripped = raw_response.strip()
    if stripped.startswith("```") or stripped.endswith("```"):
        raise LLMResponseFormatError(
            "LLM response must be bare JSON without Markdown code fences"
        )
    if not stripped.startswith("{") or not stripped.endswith("}"):
        raise LLMResponseFormatError(
            "LLM response must contain only one JSON object without explanatory text"
        )
    return stripped


def parse_llm_json_object(raw_response: str) -> dict[str, Any]:
    """Extract and parse one JSON object, rejecting wrappers and duplicate keys."""
    json_text = extract_llm_json_text(raw_response)

    def reject_duplicate_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
        result: dict[str, Any] = {}
        for key, value in pairs:
            if key in result:
                raise LLMResponseFormatError(
                    f"LLM JSON response contains duplicate key: {key!r}"
                )
            result[key] = value
        return result

    try:
        data = json.loads(json_text, object_pairs_hook=reject_duplicate_keys)
    except LLMResponseFormatError:
        raise
    except json.JSONDecodeError as exc:
        raise LLMResponseFormatError(
            "LLM response must contain only one valid JSON object; "
            "prose and trailing content are not allowed"
        ) from exc
    if not isinstance(data, dict):
        raise LLMResponseFormatError("LLM JSON response must be an object")
    return data


@dataclass(frozen=True, slots=True)
class GenerationResponse:
    data: dict[str, Any]
    model: str
    input_tokens: int | None = None
    output_tokens: int | None = None
    provider_metadata: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class GenerationRequest:
    prompt: str
    model: str
    temperature: float
    timeout_seconds: float | None = None


class TextGenerationProvider(ABC):
    @abstractmethod
    def generate_json(
        self,
        *,
        prompt: str,
        model: str,
        temperature: float,
        response_schema: dict[str, Any] | None = None,
        response_name: str = "generated_response",
        timeout_seconds: float | None = None,
    ) -> GenerationResponse:
        """Generate and return a parsed JSON object."""
        raise NotImplementedError


def generate_json_with_optional_timeout(
    provider: TextGenerationProvider,
    *,
    timeout_seconds: float | None = None,
    **request: Any,
) -> GenerationResponse:
    """Apply a per-step timeout only when the configuration defines one."""
    if timeout_seconds is not None:
        request["timeout_seconds"] = timeout_seconds
    return provider.generate_json(**request)


class MockTextGenerationProvider(TextGenerationProvider):
    """Deterministic queued-response provider for local runs and tests."""

    def __init__(
        self,
        responses: Iterable[dict[str, Any] | GenerationResponse | Exception] = (),
    ) -> None:
        self._responses = list(responses)
        self.requests: list[GenerationRequest] = []

    def generate_json(
        self,
        *,
        prompt: str,
        model: str,
        temperature: float,
        response_schema: dict[str, Any] | None = None,
        response_name: str = "generated_response",
        timeout_seconds: float | None = None,
    ) -> GenerationResponse:
        self.requests.append(
            GenerationRequest(prompt, model, temperature, timeout_seconds)
        )
        if not self._responses:
            raise RuntimeError("Mock text generation response queue is empty")

        response = self._responses.pop(0)
        if isinstance(response, Exception):
            raise response
        if isinstance(response, GenerationResponse):
            return GenerationResponse(
                data=deepcopy(response.data),
                model=response.model,
                input_tokens=response.input_tokens,
                output_tokens=response.output_tokens,
                provider_metadata=deepcopy(response.provider_metadata),
            )
        return GenerationResponse(data=deepcopy(response), model=model)


class ScenarioBodyMockTextGenerationProvider(TextGenerationProvider):
    """Deterministic local provider that derives a section from the rendered prompt."""

    target_marker = "TARGET SECTION\n"
    previous_state_marker = "PREVIOUS SECTION STATE OR SUMMARY\n"

    def __init__(self) -> None:
        self.requests: list[GenerationRequest] = []

    def generate_json(
        self,
        *,
        prompt: str,
        model: str,
        temperature: float,
        response_schema: dict[str, Any] | None = None,
        response_name: str = "generated_response",
        timeout_seconds: float | None = None,
    ) -> GenerationResponse:
        self.requests.append(
            GenerationRequest(prompt, model, temperature, timeout_seconds)
        )
        if response_name.startswith("scenario_section_audit_"):
            payload = {
                "review_report": {
                    "passed": True,
                    "score": 100,
                    "repair_scope": "none",
                    "findings": [],
                }
            }
            return GenerationResponse(
                data=payload,
                model=model,
                input_tokens=max(1, len(prompt) // 4),
                output_tokens=max(1, len(json.dumps(payload)) // 4),
                provider_metadata={"provider": "scenario-body-mock"},
            )
        marker_index = prompt.find(self.target_marker)
        if marker_index < 0:
            raise ValueError("Scenario mock prompt does not contain TARGET SECTION")
        json_start = marker_index + len(self.target_marker)
        section, _ = json.JSONDecoder().raw_decode(prompt[json_start:])
        subsection_marker = "TARGET SUBSECTION\n"
        subsection_start = prompt.index(subsection_marker) + len(subsection_marker)
        subsection, _ = json.JSONDecoder().raw_decode(prompt[subsection_start:])
        chapter_no = section.get("chapter_no")
        if chapter_no is None:
            # The chapter number is supplied in the separate chapter object.
            chapter_marker = "TARGET CHAPTER\n"
            chapter_start = prompt.index(chapter_marker) + len(chapter_marker)
            chapter, _ = json.JSONDecoder().raw_decode(prompt[chapter_start:])
            chapter_no = chapter["chapter_no"]
        section_no = section["section_no"]
        events = " / ".join(
            event["description"] for event in subsection["key_events"]
        )
        completed_event_ids = [
            event["event_id"] for event in subsection["key_events"]
        ]
        purpose = subsection["subsection_purpose"]
        planned_updates = subsection["planned_state_updates"]
        subsection_no = subsection["subsection_no"]
        previous_start = prompt.index(self.previous_state_marker) + len(
            self.previous_state_marker
        )
        _previous_state, _ = json.JSONDecoder().raw_decode(prompt[previous_start:])
        narration = (
            "Beginning after the established state without replaying it, chapter "
            f"{chapter_no} section {section_no} advances this distinct purpose: {purpose}. "
            f"The scene develops only the new required events: {events}. "
            "Characters observe the consequences, react according to their established "
            "roles, and move the situation forward without replaying completed actions. "
        )
        dialogue = (
            f"We carry the previous situation forward and confront these events now: {events}."
        )
        dialogue_match = re.search(
            r"Include narration and (\d+) to (\d+) dialogue blocks", prompt
        )
        expression_channel = subsection.get(
            "psychological_focus", {}
        ).get("expression_channel")
        dialogue_count = (
            0
            if expression_channel == "nonverbal"
            else int(dialogue_match.group(1)) if dialogue_match else 1
        )
        dialogue_blocks = [
            {
                "block_id": f"b-{chapter_no}-{section_no}-{subsection_no}-{index + 2}",
                "type": "dialogue",
                "text": dialogue if index == 0 else f"Turn {index + 1} advances.",
                "speaker_id": section["participating_characters"][
                    index % len(section["participating_characters"])
                ],
            }
            for index in range(dialogue_count)
        ]
        character_match = re.search(
            r"Accepted length is (\d+) to (\d+) non-whitespace characters", prompt
        )
        target_match = re.search(
            r"Aim for approximately (\d+) non-whitespace characters", prompt
        )
        min_characters = int(character_match.group(1)) if character_match else 850
        max_characters = int(character_match.group(2)) if character_match else 1600
        requested_target = int(target_match.group(1)) if target_match else 1200
        dialogue_characters = sum(
            sum(not character.isspace() for character in block["text"])
            for block in dialogue_blocks
        )
        narration_characters = sum(not character.isspace() for character in narration)
        target_characters = min(max_characters, max(min_characters, requested_target))
        structural_budget = subsection.get("structural_budget", {})
        dialogue_ratio = float(structural_budget.get("dialogue_ratio", 0.45))
        desired_dialogue_characters = round(target_characters * dialogue_ratio)
        dialogue_padding = max(0, desired_dialogue_characters - dialogue_characters)
        if dialogue_padding and dialogue_blocks:
            dialogue_blocks[-1]["text"] += " " + ("x" * dialogue_padding)
            dialogue_characters += dialogue_padding
        narration_padding = max(
            0, target_characters - dialogue_characters - narration_characters
        )
        if narration_padding:
            narration += " " + ("x" * narration_padding)
        character_locations = [
            {
                "character_id": item["character_id"],
                "location": section["scene_location"],
                "location_id": section["scene_location_id"],
            }
            for item in section["participant_presence"]
            if item["presence_mode"] == "in_person"
        ]
        payload = {
            "scenario_sections": [
                {
                    "chapter_no": chapter_no,
                    "section_no": section_no,
                    "section_title": section["section_title"],
                    "narrative_blocks": [
                        {
                            "block_id": f"b-{chapter_no}-{section_no}-{subsection_no}-1",
                            "type": "narration",
                            "text": narration,
                            "speaker_id": None,
                        },
                        *dialogue_blocks,
                    ],
                    "structure_metrics": {
                        "scene_count": subsection.get(
                            "structural_budget", {}
                        ).get("scene_count", 1),
                        "state_change_count": subsection.get(
                            "structural_budget", {}
                        ).get("state_changes_required", 1),
                        "major_decision_count": subsection.get(
                            "structural_budget", {}
                        ).get("major_decisions_required", 0),
                    },
                    "state_updates": {
                        "character_locations": character_locations,
                        "possessions": [],
                        "known_information": list(
                            planned_updates["known_information"]
                        ),
                        "explained_concepts": [],
                        "demonstrated_claims": [],
                        "forbidden_restatements": [],
                        "relationship_changes": list(
                            planned_updates["relationship_changes"]
                        ),
                        "introduced_entities": [],
                        "unresolved_plot_threads": list(
                            planned_updates["opened_thread_ids"]
                        ),
                        "resolved_plot_threads": list(
                            planned_updates["resolved_thread_ids"]
                        ),
                        "state_change_evidence": [
                            {
                                "state_change_id": (
                                    f"change-{chapter_no}-{section_no}-{subsection_no}"
                                ),
                                "affected_state_fields": (
                                    [
                                        field
                                        for field, values in (
                                            (
                                                "known_information",
                                                planned_updates[
                                                    "known_information"
                                                ],
                                            ),
                                            (
                                                "relationship_changes",
                                                planned_updates[
                                                    "relationship_changes"
                                                ],
                                            ),
                                            (
                                                "unresolved_plot_threads",
                                                planned_updates[
                                                    "opened_thread_ids"
                                                ],
                                            ),
                                            (
                                                "resolved_plot_threads",
                                                planned_updates[
                                                    "resolved_thread_ids"
                                                ],
                                            ),
                                        )
                                        if values
                                    ]
                                    or ["character_state"]
                                ),
                                "description": (
                                    f"The target beat changes the story state: {events}."
                                ),
                                "evidence_event_ids": completed_event_ids,
                                "effective_event_id": completed_event_ids[-1],
                            }
                        ],
                        "completed_event_ids": completed_event_ids,
                        "continuity_summary": (
                            f"Chapter {chapter_no} section {section_no} beat "
                            f"{subsection_no} completed: {events}."
                            + (
                                f" {planned_updates['resulting_state_summary']}"
                                if "BEAT_FIRST_STATE_CONTRACT" in prompt
                                else ""
                            )
                        ),
                    },
                }
            ]
        }
        return GenerationResponse(
            data=payload,
            model=model,
            input_tokens=max(1, len(prompt) // 4),
            output_tokens=max(1, len(json.dumps(payload)) // 4),
            provider_metadata={"provider": "scenario-body-mock"},
        )


class OpenAITextGenerationProvider(TextGenerationProvider):
    """OpenAI Responses API implementation for real JSON generation."""

    def __init__(
        self,
        *,
        api_key: str,
        timeout_seconds: float,
        client: Any | None = None,
    ) -> None:
        if client is None:
            try:
                from openai import OpenAI
            except ImportError as exc:
                raise RuntimeError(
                    "The openai package is required for provider 'openai'"
                ) from exc
            client = OpenAI(
                api_key=api_key,
                timeout=timeout_seconds,
                max_retries=0,
            )
        self.client = client

    def generate_json(
        self,
        *,
        prompt: str,
        model: str,
        temperature: float,
        response_schema: dict[str, Any] | None = None,
        response_name: str = "scenario_section_response",
        timeout_seconds: float | None = None,
    ) -> GenerationResponse:
        request: dict[str, Any] = {
            "model": model,
            "input": prompt,
            "text": {
                "format": {
                    "type": "json_schema",
                    "name": response_name,
                    "strict": True,
                    "schema": response_schema or _scenario_section_response_schema(),
                }
            },
        }
        if _supports_temperature(model):
            request["temperature"] = temperature
        client = (
            self.client.with_options(timeout=timeout_seconds)
            if timeout_seconds is not None
            else self.client
        )
        response = client.responses.create(**request)
        data = parse_llm_json_object(response.output_text)
        usage = getattr(response, "usage", None)
        return GenerationResponse(
            data=data,
            model=model,
            input_tokens=getattr(usage, "input_tokens", None),
            output_tokens=getattr(usage, "output_tokens", None),
            provider_metadata={
                "provider": "openai",
                "response_id": getattr(response, "id", None),
            },
        )


def _supports_temperature(model: str) -> bool:
    """Return whether the Responses API model accepts sampling temperature."""
    return not model.casefold().startswith("gpt-5.6")


def _scenario_section_response_schema() -> dict[str, Any]:
    non_empty_string = {"type": "string", "minLength": 1}
    block_schema = {
        "type": "object",
        "required": ["block_id", "type", "text", "speaker_id"],
        "additionalProperties": False,
        "properties": {
            "block_id": {"type": "string", "minLength": 1},
            "type": {"type": "string", "enum": ["narration", "dialogue"]},
            "text": {"type": "string", "minLength": 1},
            "speaker_id": {
                "anyOf": [{"type": "string"}, {"type": "null"}],
            },
        },
    }
    character_location_schema = {
        "type": "object",
        "required": ["character_id", "location", "location_id"],
        "additionalProperties": False,
        "properties": {
            "character_id": non_empty_string,
            "location": {
                "anyOf": [non_empty_string, {"type": "null"}],
            },
            "location_id": {
                "anyOf": [
                    {
                        "type": "string",
                        "pattern": "^loc-[a-z0-9][a-z0-9-]*$",
                    },
                    {"type": "null"},
                ],
            },
        },
    }
    possession_schema = {
        "type": "object",
        "required": ["character_id", "items"],
        "additionalProperties": False,
        "properties": {
            "character_id": non_empty_string,
            "items": {"type": "array", "items": non_empty_string},
        },
    }
    entity_schema = {
        "type": "object",
        "required": ["entity_id", "type", "name", "description"],
        "additionalProperties": False,
        "properties": {
            "entity_id": non_empty_string,
            "type": {
                "type": "string",
                "enum": [
                    "character",
                    "location",
                    "organization",
                    "object",
                    "concept",
                ],
            },
            "name": non_empty_string,
            "description": non_empty_string,
        },
    }
    state_change_evidence_schema = {
        "type": "object",
        "required": [
            "state_change_id",
            "affected_state_fields",
            "description",
            "evidence_event_ids",
            "effective_event_id",
        ],
        "additionalProperties": False,
        "properties": {
            "state_change_id": {
                "type": "string",
                "pattern": r"^change-[a-z0-9][a-z0-9-]*$",
            },
            "affected_state_fields": {
                "type": "array",
                "minItems": 1,
                "items": {
                    "type": "string",
                    "enum": [
                        "possessions",
                        "known_information",
                        "relationship_changes",
                        "introduced_entities",
                        "unresolved_plot_threads",
                        "resolved_plot_threads",
                        "character_state",
                    ],
                },
            },
            "description": non_empty_string,
            "evidence_event_ids": {
                "type": "array",
                "minItems": 1,
                "items": {
                    "type": "string",
                    "pattern": r"^phase-[0-9]+-beat-[0-9]+$",
                },
            },
            "effective_event_id": {
                "type": "string",
                "pattern": r"^phase-[0-9]+-beat-[0-9]+$",
            },
        },
    }
    state_updates_schema = {
        "type": "object",
        "required": [
            "character_locations",
            "possessions",
            "known_information",
            "explained_concepts",
            "demonstrated_claims",
            "forbidden_restatements",
            "relationship_changes",
            "introduced_entities",
            "unresolved_plot_threads",
            "resolved_plot_threads",
            "state_change_evidence",
            "completed_event_ids",
            "continuity_summary",
        ],
        "additionalProperties": False,
        "properties": {
            "character_locations": {
                "type": "array",
                "items": character_location_schema,
            },
            "possessions": {
                "type": "array",
                "items": possession_schema,
            },
            "known_information": {
                "type": "array",
                "items": non_empty_string,
            },
            "explained_concepts": {
                "type": "array",
                "items": non_empty_string,
            },
            "demonstrated_claims": {
                "type": "array",
                "items": non_empty_string,
            },
            "forbidden_restatements": {
                "type": "array",
                "items": non_empty_string,
            },
            "relationship_changes": {
                "type": "array",
                "items": non_empty_string,
            },
            "introduced_entities": {
                "type": "array",
                "items": entity_schema,
            },
            "unresolved_plot_threads": {
                "type": "array",
                "items": non_empty_string,
            },
            "resolved_plot_threads": {
                "type": "array",
                "items": non_empty_string,
            },
            "state_change_evidence": {
                "type": "array",
                "minItems": 1,
                "items": state_change_evidence_schema,
            },
            "completed_event_ids": {
                "type": "array",
                "items": {
                    "type": "string",
                    "pattern": r"^phase-[0-9]+-beat-[0-9]+$",
                },
            },
            "continuity_summary": non_empty_string,
        },
    }
    section_schema = {
        "type": "object",
        "required": [
            "chapter_no",
            "section_no",
            "section_title",
            "narrative_blocks",
            "structure_metrics",
            "state_updates",
        ],
        "additionalProperties": False,
        "properties": {
            "chapter_no": {"type": "integer", "minimum": 1},
            "section_no": {"type": "integer", "minimum": 1},
            "section_title": {"type": "string", "minLength": 1},
            "narrative_blocks": {
                "type": "array",
                "minItems": 2,
                "items": block_schema,
            },
            "structure_metrics": {
                "type": "object",
                "required": [
                    "scene_count",
                    "state_change_count",
                    "major_decision_count",
                ],
                "additionalProperties": False,
                "properties": {
                    "scene_count": {"type": "integer", "minimum": 1},
                    "state_change_count": {"type": "integer", "minimum": 0},
                    "major_decision_count": {"type": "integer", "minimum": 0},
                },
            },
            "state_updates": state_updates_schema,
        },
    }
    return {
        "type": "object",
        "required": ["scenario_sections"],
        "additionalProperties": False,
        "properties": {
            "scenario_sections": {
                "type": "array",
                "minItems": 1,
                "maxItems": 1,
                "items": section_schema,
            }
        },
    }


def resolve_api_key(environment_variable: str) -> str:
    value = os.environ.get(environment_variable, "").strip()
    if not value:
        raise RuntimeError(
            f"Text generation API key environment variable is not set: "
            f"{environment_variable}"
        )
    return value


def create_text_generation_provider(
    provider_name: str,
    *,
    timeout_seconds: float = 60.0,
    api_key_env: str = "TEXT_GENERATION_API_KEY",
) -> TextGenerationProvider:
    if timeout_seconds <= 0:
        raise ValueError("Text generation timeout must be greater than zero")
    if provider_name == "mock":
        return ScenarioBodyMockTextGenerationProvider()
    if provider_name == "openai":
        return OpenAITextGenerationProvider(
            api_key=resolve_api_key(api_key_env),
            timeout_seconds=timeout_seconds,
        )
    raise ValueError(f"Unsupported text generation provider: {provider_name}")
