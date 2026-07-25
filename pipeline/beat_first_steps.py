from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

from .beat_first_validation import validate_beat_first_artifacts
from .text_generation import ScenarioBodyMockTextGenerationProvider
from .types import Step, StepContext, StepResult


_ROOT = Path(__file__).resolve().parent.parent
_SCHEMAS = _ROOT / "schemas"
_GOLDEN = _ROOT / "examples" / "beat-first"


class _BeatFirstGenerationStep(Step):
    artifact_key: str
    artifact_schema_name: str
    canonical_filename: str
    mock_filename: str
    response_name: str
    prompt_version = "v1"

    def artifact_filename(self) -> str:
        return self.canonical_filename

    def artifact_payload(self, output: dict[str, Any]) -> Any:
        return output[self.artifact_key]

    def restore_artifact(self, payload: Any) -> dict[str, Any]:
        if not isinstance(payload, dict):
            raise ValueError(f"{self.canonical_filename} must contain a JSON object")
        return {self.artifact_key: payload}

    def run(self, context: StepContext) -> StepResult:
        prompt = self._build_prompt(context)
        temperature = context.config.temperature_for(self.name)
        if isinstance(
            context.text_generation_provider,
            ScenarioBodyMockTextGenerationProvider,
        ):
            artifact = json.loads(
                (_GOLDEN / self.mock_filename).read_text(encoding="utf-8")
            )
            model = "beat-first-golden-mock"
            input_tokens = max(1, len(prompt) // 4)
            output_tokens = max(
                1, len(json.dumps(artifact, ensure_ascii=False)) // 4
            )
        else:
            response_schema = _load_dereferenced_schema(self.artifact_schema_name)
            api_schema = _strict_api_schema(response_schema)
            response = context.text_generation_provider.generate_json(
                prompt=prompt,
                model=context.config.text_generation.model,
                temperature=temperature,
                response_schema=api_schema,
                response_name=self.response_name,
            )
            artifact = _strip_optional_nulls(response.data, response_schema)
            model = response.model
            input_tokens = response.input_tokens
            output_tokens = response.output_tokens

        self._validate_semantics(context, artifact)
        return StepResult(
            output={self.artifact_key: artifact},
            prompt=prompt,
            prompt_version=self.prompt_version,
            prompt_hash=hashlib.sha256(prompt.encode("utf-8")).hexdigest(),
            model=model,
            temperature=temperature,
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            metadata={"canonical_artifact": self.canonical_filename},
        )

    def _build_prompt(self, context: StepContext) -> str:
        raise NotImplementedError

    def _validate_semantics(
        self,
        context: StepContext,
        artifact: dict[str, Any],
    ) -> None:
        del context, artifact

    @staticmethod
    def _json(value: Any) -> str:
        return json.dumps(value, ensure_ascii=False, indent=2)


class OrganizeStoryRequirementsStep(_BeatFirstGenerationStep):
    name = "step-02a-organize-story-requirements"
    schema_name = "step-02a-organize-story-requirements.schema.json"
    input_keys = ("input", "character_profiles")
    artifact_key = "story_requirements"
    artifact_schema_name = "story-requirements.schema.json"
    canonical_filename = "story-requirements.json"
    mock_filename = "story-requirements.json"
    response_name = "story_requirements"

    def _build_prompt(self, context: StepContext) -> str:
        return (
            "Organize explicit story requirements without inventing a plot.\n\n"
            "PIPELINE INPUT\n"
            f"{self._json(context.shared_data['input'])}\n\n"
            "CHARACTER PROFILES\n"
            f"{self._json(context.shared_data['character_profiles'])}\n\n"
            "Rules:\n"
            "- Preserve only requirements supported by input, user clarification, or "
            "system defaults.\n"
            "- Separate hard requirements from preferences.\n"
            "- Record ambiguity and conflicts in open_issues.\n"
            "- Do not decide chapters, scenes, a climax, or an unrequested ending.\n"
            "- Return only one JSON object matching story-requirements.schema.json."
        )


class GenerateStoryBeatsStep(_BeatFirstGenerationStep):
    name = "step-02b-generate-story-beats"
    schema_name = "step-02b-generate-story-beats.schema.json"
    input_keys = ("story_requirements", "character_profiles")
    artifact_key = "story_beats"
    artifact_schema_name = "story-beats.schema.json"
    canonical_filename = "story-beats.reviewed.json"
    mock_filename = "story-beats.reviewed.json"
    response_name = "reviewed_story_beats"

    def _build_prompt(self, context: StepContext) -> str:
        return (
            "Generate and internally review a causal list of story beats.\n\n"
            "STORY REQUIREMENTS\n"
            f"{self._json(context.shared_data['story_requirements'])}\n\n"
            "CHARACTER PROFILES\n"
            f"{self._json(context.shared_data['character_profiles'])}\n\n"
            "Rules:\n"
            "- A beat is one meaningful state change, not a chapter or scene.\n"
            "- Every beat needs a concrete goal, conflict, before state, turning "
            "action, after state, and causal handoff.\n"
            "- Do not add beats to satisfy a target count.\n"
            "- Remove repeated warnings, explanations, decisions, and conclusions.\n"
            "- Do not assign chapter, section, or scene numbers.\n"
            "- Use only defined character IDs and requirement IDs.\n"
            "- Return only one JSON object matching story-beats.schema.json."
        )


class BuildStoryPlotStep(_BeatFirstGenerationStep):
    name = "step-02c-build-story-plot"
    schema_name = "step-02c-build-story-plot.schema.json"
    input_keys = ("story_requirements", "story_beats", "character_profiles")
    artifact_key = "story_plot"
    artifact_schema_name = "story-plot.schema.json"
    canonical_filename = "story-plot.reviewed.json"
    mock_filename = "story-plot.reviewed.json"
    response_name = "reviewed_story_plot"

    def _build_prompt(self, context: StepContext) -> str:
        return (
            "Build and internally review a plot from reviewed story beats.\n\n"
            "STORY REQUIREMENTS\n"
            f"{self._json(context.shared_data['story_requirements'])}\n\n"
            "REVIEWED STORY BEATS\n"
            f"{self._json(context.shared_data['story_beats'])}\n\n"
            "Rules:\n"
            "- Connect beats by therefore or but, not mere chronology.\n"
            "- Every reviewed beat must occur exactly once in main_beat_ids.\n"
            "- Make the climax a result of prior choices and consequences.\n"
            "- Track every plot thread from opening through resolution or an explicit "
            "intentional non-resolution.\n"
            "- Give every hard requirement one coverage decision.\n"
            "- Do not create chapters or scenes.\n"
            "- Return only one JSON object matching story-plot.schema.json."
        )


class FinalizeStoryDesignStep(_BeatFirstGenerationStep):
    name = "step-02d-finalize-story-design"
    schema_name = "step-02d-finalize-story-design.schema.json"
    input_keys = (
        "story_requirements",
        "story_beats",
        "story_plot",
        "character_profiles",
    )
    artifact_key = "story_design"
    artifact_schema_name = "story-design.schema.json"
    canonical_filename = "story-design.json"
    mock_filename = "story-design.json"
    response_name = "story_design"

    def _build_prompt(self, context: StepContext) -> str:
        return (
            "Finalize the whole-story design from an already reviewed plot.\n\n"
            "STORY REQUIREMENTS\n"
            f"{self._json(context.shared_data['story_requirements'])}\n\n"
            "REVIEWED STORY BEATS\n"
            f"{self._json(context.shared_data['story_beats'])}\n\n"
            "REVIEWED STORY PLOT\n"
            f"{self._json(context.shared_data['story_plot'])}\n\n"
            "CHARACTER PROFILES\n"
            f"{self._json(context.shared_data['character_profiles'])}\n\n"
            "Rules:\n"
            "- Preserve plot_id, central_question, initial_state, and final_state.\n"
            "- Derive theme progression, character and relationship arcs, "
            "foreshadowing, information reveals, and continuity constraints from "
            "existing beats.\n"
            "- Add scene assembly requirements, but do not create scenes or chapters.\n"
            "- Reference only existing beat and character IDs.\n"
            "- Return only one JSON object matching story-design.schema.json."
        )

    def _validate_semantics(
        self,
        context: StepContext,
        artifact: dict[str, Any],
    ) -> None:
        validate_beat_first_artifacts(
            requirements=context.shared_data["story_requirements"],
            beats=context.shared_data["story_beats"],
            plot=context.shared_data["story_plot"],
            design=artifact,
        )

    def requires_review_after_success(self, context: StepContext) -> bool:
        return context.config.beat_first_outline.require_human_review


def build_beat_first_steps() -> list[Step]:
    return [
        OrganizeStoryRequirementsStep(),
        GenerateStoryBeatsStep(),
        BuildStoryPlotStep(),
        FinalizeStoryDesignStep(),
    ]


def _load_dereferenced_schema(schema_name: str) -> dict[str, Any]:
    document = json.loads((_SCHEMAS / schema_name).read_text(encoding="utf-8"))
    return _dereference_schema(document, document)


def _dereference_schema(value: Any, document: dict[str, Any]) -> Any:
    if isinstance(value, list):
        return [_dereference_schema(item, document) for item in value]
    if not isinstance(value, dict):
        return value
    reference = value.get("$ref")
    if reference:
        if reference.startswith("#"):
            target_document = document
            pointer = reference[1:]
        else:
            filename, _, pointer = reference.partition("#")
            target_document = json.loads(
                (_SCHEMAS / filename).read_text(encoding="utf-8")
            )
        target: Any = target_document
        for part in pointer.strip("/").split("/") if pointer else ():
            target = target[part.replace("~1", "/").replace("~0", "~")]
        siblings = {key: item for key, item in value.items() if key != "$ref"}
        resolved = _dereference_schema(target, target_document)
        if siblings:
            resolved = {**resolved, **_dereference_schema(siblings, document)}
        return resolved
    return {
        key: _dereference_schema(item, document)
        for key, item in value.items()
        if key not in {"$schema", "$id", "$defs"}
    }


def _strict_api_schema(value: Any) -> Any:
    if isinstance(value, list):
        return [_strict_api_schema(item) for item in value]
    if not isinstance(value, dict):
        return value
    result = {
        key: _strict_api_schema(item)
        for key, item in value.items()
        if key not in {"allOf", "if", "then", "else"}
    }
    properties = result.get("properties")
    if isinstance(properties, dict):
        originally_required = set(value.get("required", ()))
        strict_properties: dict[str, Any] = {}
        for key, schema in properties.items():
            strict_schema = schema
            if key not in originally_required:
                strict_schema = {"anyOf": [schema, {"type": "null"}]}
            strict_properties[key] = strict_schema
        result["properties"] = strict_properties
        result["required"] = list(properties)
        result["additionalProperties"] = False
    return result


def _strip_optional_nulls(value: Any, schema: dict[str, Any]) -> Any:
    if isinstance(value, list):
        item_schema = schema.get("items", {})
        return [_strip_optional_nulls(item, item_schema) for item in value]
    if not isinstance(value, dict):
        return value
    properties = schema.get("properties", {})
    required = set(schema.get("required", ()))
    normalized: dict[str, Any] = {}
    for key, item in value.items():
        property_schema = properties.get(key, {})
        if item is None and key not in required:
            continue
        normalized[key] = _strip_optional_nulls(item, property_schema)
    return normalized
