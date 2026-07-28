from __future__ import annotations

import hashlib
import json
from copy import deepcopy
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from jsonschema import Draft202012Validator

from .beat_first_validation import (
    BEAT_COVERAGE_REQUIRED_CATEGORIES,
    validate_beat_first_artifacts,
    validate_interpolated_story_beats,
    validate_major_beat_spine,
    validate_story_causal_gaps,
)
from .beat_first_outline_conversion import convert_beat_first_outline
from .causal_debt_validation import (
    normalize_terminal_causal_debts,
    restore_causal_debt_source_decisions,
    validate_story_causal_debts,
)
from .character_interaction_validation import (
    CharacterInteractionValidationError,
    validate_character_interaction_dynamics,
)
from .input_normalization import (
    normalize_story_rules,
    validate_structure_settings,
)
from .story_scene_validation import (
    collect_story_scene_validation_issues,
)
from .scene_interaction_validation import (
    collect_scene_interaction_validation_issues,
    normalize_none_interaction_guidance,
)
from .outline_interaction_validation import (
    validate_outline_psychological_focus,
)
from .story_chapter_validation import validate_story_chapters
from .text_generation import (
    ScenarioBodyMockTextGenerationProvider,
    generate_json_with_optional_timeout,
)
from .types import Step, StepContext, StepResult


_ROOT = Path(__file__).resolve().parent.parent
_SCHEMAS = _ROOT / "schemas"
_GOLDEN = _ROOT / "examples" / "beat-first"


@dataclass(frozen=True, slots=True)
class GeneratedArtifactSchemaIssue:
    code: str
    path: str
    message: str
    entity_id: str | None = None
    severity: str = "error"


class SceneAssemblyValidationError(ValueError):
    def __init__(self, issues: list[Any]) -> None:
        if not issues:
            raise ValueError(
                "SceneAssemblyValidationError requires at least one issue"
            )
        self.issues = tuple(issues)
        details = "; ".join(
            _format_scene_assembly_issue(issue) for issue in issues
        )
        super().__init__(
            f"Scene assembly validation failed ({len(issues)} issue(s)): "
            f"{details}"
        )


def _format_scene_assembly_issue(issue: Any) -> str:
    context: list[str] = []
    scene_id = getattr(issue, "scene_id", None)
    dynamic_id = getattr(issue, "dynamic_id", None)
    related_scene_ids = getattr(issue, "related_scene_ids", ())
    if scene_id:
        context.append(f"scene_id={scene_id}")
    if dynamic_id:
        context.append(f"dynamic_id={dynamic_id}")
    if related_scene_ids:
        context.append(f"scene_ids={','.join(related_scene_ids)}")
    rendered_context = f" [{'; '.join(context)}]" if context else ""
    return (
        f"{issue.code}{rendered_context} at {issue.path}: "
        f"{issue.message}"
    )


def _collect_generated_artifact_schema_issues(
    *,
    schema: dict[str, Any],
    instance: Any,
    code: str = "schema_violation",
) -> list[GeneratedArtifactSchemaIssue]:
    errors = sorted(
        Draft202012Validator(schema).iter_errors(instance),
        key=lambda error: list(error.absolute_path),
    )
    return [
        GeneratedArtifactSchemaIssue(
            code=code,
            path=(
                ".".join(str(part) for part in error.absolute_path)
                or "<root>"
            ),
            message=error.message,
        )
        for error in errors
    ]


def _raise_generated_artifact_schema_error(
    *,
    artifact_name: str,
    issues: list[GeneratedArtifactSchemaIssue],
) -> None:
    if not issues:
        return
    details = "; ".join(
        f"{issue.path}: {issue.message}" for issue in issues
    )
    raise ValueError(
        f"{artifact_name} schema validation failed "
        f"({len(issues)} issue(s)): {details}"
    )


def _validate_complete_scene_artifact(
    *,
    beats: dict[str, Any],
    plot: dict[str, Any],
    design: dict[str, Any],
    dynamics: dict[str, Any],
    scenes: dict[str, Any],
) -> None:
    story_issues = collect_story_scene_validation_issues(
        beats=beats,
        plot=plot,
        design=design,
        scenes=scenes,
    )
    interaction_issues = collect_scene_interaction_validation_issues(
        dynamics=dynamics,
        scenes=scenes,
        beats=beats,
        plot=plot,
    )
    errors = [
        issue
        for issue in (*story_issues, *interaction_issues)
        if issue.severity == "error"
    ]
    if errors:
        raise SceneAssemblyValidationError(errors)


def _normalize_scene_contract_drift(
    *,
    beats: dict[str, Any],
    dynamics: dict[str, Any],
    scenes: dict[str, Any],
) -> None:
    """Repair only scene metadata that is uniquely determined upstream."""
    beat_items = beats.get("beats")
    dynamic_items = dynamics.get("dynamics")
    scene_items = scenes.get("scenes")
    if not all(
        isinstance(items, list)
        for items in (beat_items, dynamic_items, scene_items)
    ):
        return
    beat_by_id = {
        beat.get("beat_id"): beat
        for beat in beat_items
        if isinstance(beat, dict) and isinstance(beat.get("beat_id"), str)
    }
    dynamic_by_id = {
        dynamic.get("interaction_dynamic_id"): dynamic
        for dynamic in dynamic_items
        if isinstance(dynamic, dict)
        and isinstance(dynamic.get("interaction_dynamic_id"), str)
    }

    for scene in scene_items:
        if not isinstance(scene, dict):
            continue
        realizations = scene.get("beat_realizations")
        if isinstance(realizations, list):
            for realization in realizations:
                if not isinstance(realization, dict):
                    continue
                beat = beat_by_id.get(realization.get("beat_id"))
                scene_functions = realization.get("scene_functions")
                declared_functions = (
                    beat.get("scene_functions")
                    if isinstance(beat, dict)
                    else None
                )
                if not isinstance(scene_functions, list) or not isinstance(
                    declared_functions,
                    list,
                ):
                    continue
                declared = {
                    function
                    for function in declared_functions
                    if isinstance(function, str)
                }
                realization["scene_functions"] = list(
                    dict.fromkeys(
                        function
                        for function in scene_functions
                        if isinstance(function, str)
                        and function in declared
                    )
                )

        participating_character_ids = scene.get(
            "participating_character_ids"
        )
        included_beat_ids = scene.get("included_beat_ids")
        guidance = scene.get("interaction_guidance")
        if (
            not isinstance(participating_character_ids, list)
            or not isinstance(included_beat_ids, list)
            or not isinstance(guidance, dict)
            or not isinstance(guidance.get("source_dynamic_ids"), list)
        ):
            continue
        present = {
            character_id
            for character_id in participating_character_ids
            if isinstance(character_id, str)
        }
        included = {
            beat_id
            for beat_id in included_beat_ids
            if isinstance(beat_id, str)
        }
        for dynamic_id in guidance["source_dynamic_ids"]:
            dynamic = dynamic_by_id.get(dynamic_id)
            if not isinstance(dynamic, dict):
                continue
            source_beat_ids = dynamic.get("source_beat_ids")
            dynamic_participants = dynamic.get(
                "participant_character_ids"
            )
            if not isinstance(source_beat_ids, list) or not isinstance(
                dynamic_participants,
                list,
            ):
                continue
            realized_source_beat_ids = [
                beat_id
                for beat_id in source_beat_ids
                if beat_id in included and beat_id in beat_by_id
            ]
            if not realized_source_beat_ids:
                continue
            source_beat_participants = {
                character_id
                for beat_id in realized_source_beat_ids
                for character_id in beat_by_id[beat_id].get(
                    "participating_character_ids",
                    [],
                )
                if isinstance(character_id, str)
            }
            for character_id in dynamic_participants:
                if (
                    isinstance(character_id, str)
                    and character_id in source_beat_participants
                    and character_id not in present
                ):
                    participating_character_ids.append(character_id)
                    present.add(character_id)

    function_occurrences: dict[
        tuple[str, str],
        list[tuple[int, dict[str, Any]]],
    ] = {}
    for scene_index, scene in enumerate(scene_items):
        if not isinstance(scene, dict):
            continue
        for realization in scene.get("beat_realizations", []):
            if not isinstance(realization, dict):
                continue
            beat_id = realization.get("beat_id")
            scene_functions = realization.get("scene_functions")
            if not isinstance(beat_id, str) or not isinstance(
                scene_functions,
                list,
            ):
                continue
            for scene_function in scene_functions:
                if isinstance(scene_function, str):
                    function_occurrences.setdefault(
                        (beat_id, scene_function),
                        [],
                    ).append((scene_index, realization))
    for occurrences in function_occurrences.values():
        if len(occurrences) != 2:
            continue
        (earlier_index, earlier), (later_index, later) = occurrences
        earlier_functions = earlier["scene_functions"]
        later_functions = later["scene_functions"]
        if (
            later_index != earlier_index + 1
            or len(earlier_functions) <= 1
            or len(later_functions) != 1
        ):
            continue
        duplicated_function = later_functions[0]
        earlier["scene_functions"] = [
            scene_function
            for scene_function in earlier_functions
            if scene_function != duplicated_function
        ]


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
        return self._run_with_prompt(context, prompt)

    def run_with_prompt_revision(
        self, context: StepContext, failure_reason: str
    ) -> StepResult:
        return self._run_with_validation_feedback(context, failure_reason)

    def run_fallback(
        self, context: StepContext, failure_reason: str
    ) -> StepResult:
        return self._run_with_validation_feedback(context, failure_reason)

    def retry_phase_for_error(self, error: Exception) -> str | None:
        if isinstance(error, ValueError):
            return "prompt_revision"
        return None

    def _run_with_validation_feedback(
        self,
        context: StepContext,
        failure_reason: str,
    ) -> StepResult:
        prompt = (
            f"{self._build_prompt(context)}\n\n"
            "PREVIOUS ATTEMPT VALIDATION FAILURES\n"
            f"{failure_reason}\n\n"
            "Correct every listed issue while preserving all valid upstream facts "
            "and constraints. Return a complete corrected artifact."
        )
        return self._run_with_prompt(context, prompt)

    def _run_with_prompt(
        self,
        context: StepContext,
        prompt: str,
    ) -> StepResult:
        temperature = context.config.temperature_for(self.name)
        response_schema = _load_dereferenced_schema(
            self.artifact_schema_name
        )
        if isinstance(
            context.text_generation_provider,
            ScenarioBodyMockTextGenerationProvider,
        ):
            artifact = self._load_mock_artifact()
            model = "beat-first-golden-mock"
            input_tokens = max(1, len(prompt) // 4)
            output_tokens = max(
                1, len(json.dumps(artifact, ensure_ascii=False)) // 4
            )
        else:
            api_schema = _strict_api_schema(response_schema)
            response = generate_json_with_optional_timeout(
                context.text_generation_provider,
                prompt=prompt,
                model=context.config.text_generation.model,
                temperature=temperature,
                response_schema=api_schema,
                response_name=self.response_name,
                timeout_seconds=(
                    context.config.text_generation.timeout_override_for(self.name)
                ),
            )
            artifact = _strip_optional_nulls(response.data, response_schema)
            model = response.model
            input_tokens = response.input_tokens
            output_tokens = response.output_tokens

        self._normalize_artifact(context, artifact)
        self._validate_artifact_schema(
            context,
            artifact,
            response_schema,
        )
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

    def _load_mock_artifact(self) -> dict[str, Any]:
        return json.loads(
            (_GOLDEN / self.mock_filename).read_text(encoding="utf-8")
        )

    def _validate_semantics(
        self,
        context: StepContext,
        artifact: dict[str, Any],
    ) -> None:
        del context, artifact

    def _normalize_artifact(
        self,
        context: StepContext,
        artifact: dict[str, Any],
    ) -> None:
        del context, artifact

    def _validate_artifact_schema(
        self,
        context: StepContext,
        artifact: dict[str, Any],
        response_schema: dict[str, Any],
    ) -> None:
        del context
        issues = _collect_generated_artifact_schema_issues(
            schema=response_schema,
            instance=artifact,
        )
        _raise_generated_artifact_schema_error(
            artifact_name=self.canonical_filename,
            issues=issues,
        )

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

    def prepare_context(self, context: StepContext) -> None:
        scenario_idea = context.shared_data["input"]["scenario_idea"]
        normalize_story_rules(scenario_idea)
        validate_structure_settings(
            scenario_idea,
            beat_first_enabled=True,
        )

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
            "- Treat preferred_chapter_count as a preference, max_chapter_count and "
            "max_scenes_per_chapter as upper bounds, and target_total_length as a "
            "length preference. Fixed legacy counts are not fill quotas.\n"
            "- Do not decide chapters, scenes, a climax, or an unrequested ending.\n"
            "- Return only one JSON object matching story-requirements.schema.json."
        )


class GenerateStoryBeatsStep(_BeatFirstGenerationStep):
    name = "step-02b-generate-story-beats"
    schema_name = "step-02b-generate-story-beats.schema.json"
    input_keys = ("story_requirements", "character_profiles")
    artifact_key = "story_major_beats"
    artifact_schema_name = "story-beats.schema.json"
    canonical_filename = "story-beats.major.json"
    mock_filename = "story-beats.reviewed.json"
    response_name = "story_major_beats"

    def _validate_semantics(
        self,
        context: StepContext,
        artifact: dict[str, Any],
    ) -> None:
        del context
        validate_major_beat_spine(artifact)

    def _load_mock_artifact(self) -> dict[str, Any]:
        artifact = super()._load_mock_artifact()
        artifact["beats"] = [
            beat
            for beat in artifact["beats"]
            if beat["beat_level"] == "major"
        ]
        return artifact

    def _build_prompt(self, context: StepContext) -> str:
        return (
            "Generate the major-beat spine of the story.\n\n"
            "STORY REQUIREMENTS\n"
            f"{self._json(context.shared_data['story_requirements'])}\n\n"
            "CHARACTER PROFILES\n"
            f"{self._json(context.shared_data['character_profiles'])}\n\n"
            "Rules:\n"
            "- A beat is one meaningful state change, not a chapter or scene.\n"
            "- Output only direction-changing beats with beat_level=major, "
            "parent_major_beat_id=null, and source_gap_ids=[].\n"
            "- Do not add causal bridges, explanatory beats, chapters, or scenes in "
            "this step. A later step detects and fills causal gaps.\n"
            "- Every beat needs a concrete goal, conflict, before state, turning "
            "action, after state, and causal handoff.\n"
            "- Declare the ordered scene_functions needed to make the beat observable: "
            "signal, recognition, conflict, choice, execution, and/or immediate_result. "
            "Use only functions the beat genuinely needs.\n"
            "- Give every participating character exactly one character_states entry "
            "for this beat. Define goal, fear, current belief, blind spot, known "
            "information, possible misunderstanding, preferred choice, personal cost, "
            "and the rational basis for that preference.\n"
            "- Do not designate one character as always correct and another as merely "
            "wrong. Every preference needs partial rationality and a meaningful flaw.\n"
            "- Do not add beats to satisfy a target count.\n"
            "- Remove repeated warnings, explanations, decisions, and conclusions.\n"
            "- Do not assign chapter, section, or scene numbers.\n"
            "- Use only defined character IDs and requirement IDs.\n"
            "- Return only one JSON object matching story-beats.schema.json."
        )


class RealizeStoryRequirementsStep(_BeatFirstGenerationStep):
    name = "step-02b0-realize-story-requirements"
    schema_name = "step-02b0-realize-story-requirements.schema.json"
    input_keys = (
        "story_requirements",
        "story_major_beats",
        "character_profiles",
    )
    artifact_key = "story_major_beats"
    artifact_schema_name = "story-beats.schema.json"
    canonical_filename = "story-beats.major.realized.json"
    mock_filename = "story-beats.reviewed.json"
    response_name = "story_requirement_realizations"

    def run(self, context: StepContext) -> StepResult:
        return self._run_requirement_realizations(
            context,
            retry_feedback=None,
        )

    def run_with_prompt_revision(
        self, context: StepContext, failure_reason: str
    ) -> StepResult:
        return self._run_requirement_realizations(
            context,
            retry_feedback=failure_reason,
        )

    def run_fallback(
        self, context: StepContext, failure_reason: str
    ) -> StepResult:
        return self._run_requirement_realizations(
            context,
            retry_feedback=failure_reason,
        )

    def _run_requirement_realizations(
        self,
        context: StepContext,
        *,
        retry_feedback: str | None,
    ) -> StepResult:
        prompt = self._build_prompt(context)
        if retry_feedback:
            prompt += (
                "\n\nPREVIOUS ATTEMPT VALIDATION FAILURE\n"
                f"{retry_feedback}\n\n"
                "Correct this exact failure in requirement_realizations. "
                "Return only the partial requirement assessment response; the "
                "application will assemble and validate the complete major-beat "
                "artifact."
            )
        temperature = context.config.temperature_for(self.name)
        requirements = _hard_beat_requirements(
            context.shared_data["story_requirements"]
        )
        response_schema = _requirement_realization_response_schema(
            requirements
        )
        if not requirements or isinstance(
            context.text_generation_provider,
            ScenarioBodyMockTextGenerationProvider,
        ):
            source_artifact = context.shared_data["story_major_beats"]
            assessments = {
                requirement["requirement_id"]: {
                    "status": "already_realized",
                    "evidence_beat_ids": [
                        beat["beat_id"]
                        for beat in source_artifact["beats"]
                        if requirement["requirement_id"]
                        in beat["requirement_ids"]
                    ][:1]
                    or [source_artifact["beats"][0]["beat_id"]],
                    "explanation": (
                        "Deterministic mock preserves the validated major spine."
                    ),
                    "insertion_after_major_beat_id": None,
                    "repair_major_beat": None,
                }
                for requirement in requirements
            }
            model = "deterministic-requirement-realization"
            input_tokens = max(1, len(prompt) // 4)
            output_tokens = max(
                1, len(json.dumps(assessments, ensure_ascii=False)) // 4
            )
            partial_response = {
                "requirement_realizations": assessments,
            }
        else:
            response = generate_json_with_optional_timeout(
                context.text_generation_provider,
                prompt=prompt,
                model=context.config.text_generation.model,
                temperature=temperature,
                response_schema=_strict_api_schema(response_schema),
                response_name=self.response_name,
                timeout_seconds=(
                    context.config.text_generation.timeout_override_for(
                        self.name
                    )
                ),
            )
            partial_response = _strip_optional_nulls(
                response.data,
                response_schema,
            )
            model = response.model
            input_tokens = response.input_tokens
            output_tokens = response.output_tokens

        partial_issues = _collect_generated_artifact_schema_issues(
            schema=response_schema,
            instance=partial_response,
        )
        _raise_generated_artifact_schema_error(
            artifact_name=self.response_name,
            issues=partial_issues,
        )
        assessments = partial_response["requirement_realizations"]
        artifact = apply_requirement_realizations(
            major_beats=context.shared_data["story_major_beats"],
            requirements=requirements,
            realizations=assessments,
        )
        self._validate_artifact_schema(
            context,
            artifact,
            _load_dereferenced_schema(self.artifact_schema_name),
        )
        self._validate_semantics(context, artifact)
        return StepResult(
            output={"story_major_beats": artifact},
            prompt=prompt,
            prompt_version="v1",
            prompt_hash=hashlib.sha256(prompt.encode("utf-8")).hexdigest(),
            model=model,
            temperature=temperature,
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            metadata={
                "hard_requirement_count": len(requirements),
                "inserted_major_beat_count": (
                    len(artifact["beats"])
                    - len(context.shared_data["story_major_beats"]["beats"])
                ),
            },
        )

    def _validate_semantics(
        self,
        context: StepContext,
        artifact: dict[str, Any],
    ) -> None:
        del context
        validate_major_beat_spine(artifact)

    def _build_prompt(self, context: StepContext) -> str:
        requirements = _hard_beat_requirements(
            context.shared_data["story_requirements"]
        )
        return (
            "Audit whether every hard narrative requirement is concretely realized "
            "by the major-beat spine. Requirement IDs alone are not evidence; the "
            "complete statement must be observable in beat content.\n\n"
            "HARD NARRATIVE REQUIREMENTS\n"
            f"{self._json(requirements)}\n\n"
            "MAJOR BEAT SPINE\n"
            f"{self._json(context.shared_data['story_major_beats'])}\n\n"
            "CHARACTER PROFILES\n"
            f"{self._json(context.shared_data['character_profiles'])}\n\n"
            "Rules:\n"
            "- Return one required key for every supplied requirement_id.\n"
            "- Use already_realized only when the full requirement statement, "
            "including every stage of a compound transition, appears in the cited "
            "major beats.\n"
            "- When any required stage is missing, use repaired and provide exactly "
            "one minimal direction-changing major beat plus the existing major beat "
            "after which it belongs.\n"
            "- The repair beat must realize only the missing requirement content, "
            "preserve chronology, and hand off causally to the following beat.\n"
            "- Do not return beat_id, beat_level, parent_major_beat_id, or "
            "source_gap_ids; the application assigns them.\n"
            "- Do not mark a requirement realized merely because its ID is attached "
            "to a beat."
        )


def _hard_beat_requirements(
    requirements: dict[str, Any],
) -> list[dict[str, Any]]:
    return [
        requirement
        for requirement in requirements["requirements"]
        if requirement["obligation"] == "must"
        and requirement["category"] in BEAT_COVERAGE_REQUIRED_CATEGORIES
    ]


def _requirement_realization_response_schema(
    requirements: list[dict[str, Any]],
) -> dict[str, Any]:
    beat_schema = deepcopy(
        _dereference_schema(
            {"$ref": "story-beats.schema.json#/$defs/beat"},
            {},
        )
    )
    for field in (
        "beat_id",
        "beat_level",
        "parent_major_beat_id",
        "source_gap_ids",
    ):
        beat_schema["properties"].pop(field)
        beat_schema["required"].remove(field)
    requirement_ids = [
        requirement["requirement_id"] for requirement in requirements
    ]
    assessment = {
        "type": "object",
        "required": [
            "status",
            "evidence_beat_ids",
            "explanation",
            "insertion_after_major_beat_id",
            "repair_major_beat",
        ],
        "additionalProperties": False,
        "properties": {
            "status": {"enum": ["already_realized", "repaired"]},
            "evidence_beat_ids": {
                "type": "array",
                "items": {
                    "type": "string",
                    "pattern": "^beat-[a-z0-9][a-z0-9-]*$",
                },
            },
            "explanation": {"type": "string", "minLength": 1},
            "insertion_after_major_beat_id": {
                "anyOf": [
                    {
                        "type": "string",
                        "pattern": "^beat-[a-z0-9][a-z0-9-]*$",
                    },
                    {"type": "null"},
                ]
            },
            "repair_major_beat": {
                "anyOf": [beat_schema, {"type": "null"}]
            },
        },
    }
    return {
        "type": "object",
        "required": ["requirement_realizations"],
        "additionalProperties": False,
        "properties": {
            "requirement_realizations": {
                "type": "object",
                "required": requirement_ids,
                "additionalProperties": False,
                "properties": {
                    requirement_id: assessment
                    for requirement_id in requirement_ids
                },
            }
        },
    }


def apply_requirement_realizations(
    *,
    major_beats: dict[str, Any],
    requirements: list[dict[str, Any]],
    realizations: dict[str, dict[str, Any]],
) -> dict[str, Any]:
    requirement_ids = {
        requirement["requirement_id"] for requirement in requirements
    }
    if set(realizations) != requirement_ids:
        raise ValueError(
            "requirement realizations must cover every hard narrative requirement"
        )
    existing_ids = {
        beat["beat_id"] for beat in major_beats["beats"]
    }
    insertions: dict[str, list[dict[str, Any]]] = {}
    for requirement in requirements:
        requirement_id = requirement["requirement_id"]
        assessment = realizations[requirement_id]
        evidence_ids = set(assessment["evidence_beat_ids"])
        if not evidence_ids <= existing_ids:
            raise ValueError(
                f"{requirement_id} cites unknown evidence beats: "
                f"{sorted(evidence_ids - existing_ids)}"
            )
        if assessment["status"] == "already_realized":
            if not evidence_ids:
                raise ValueError(
                    f"{requirement_id} requires evidence when already realized"
                )
            if (
                assessment["insertion_after_major_beat_id"] is not None
                or assessment["repair_major_beat"] is not None
            ):
                raise ValueError(
                    f"{requirement_id} already realized assessment cannot repair"
                )
            continue
        after_id = assessment["insertion_after_major_beat_id"]
        content = assessment["repair_major_beat"]
        if after_id not in existing_ids or content is None:
            raise ValueError(
                f"{requirement_id} repair requires a valid insertion point and beat"
            )
        beat_id = f"beat-requirement-{requirement_id}"
        suffix = 1
        while beat_id in existing_ids:
            suffix += 1
            beat_id = f"beat-requirement-{requirement_id}-{suffix:03d}"
        existing_ids.add(beat_id)
        requirement_refs = list(
            dict.fromkeys(
                [*content.get("requirement_ids", []), requirement_id]
            )
        )
        insertions.setdefault(after_id, []).append(
            {
                **deepcopy(content),
                "beat_id": beat_id,
                "beat_level": "major",
                "parent_major_beat_id": None,
                "source_gap_ids": [],
                "requirement_ids": requirement_refs,
            }
        )
    combined: list[dict[str, Any]] = []
    for beat in major_beats["beats"]:
        combined.append(deepcopy(beat))
        combined.extend(insertions.get(beat["beat_id"], []))
    return {
        "requirements_title": major_beats["requirements_title"],
        "beats": combined,
    }


class DetectCausalGapsStep(_BeatFirstGenerationStep):
    name = "step-02b1-detect-causal-gaps"
    schema_name = "step-02b1-detect-causal-gaps.schema.json"
    input_keys = (
        "story_requirements",
        "story_major_beats",
        "character_profiles",
    )
    artifact_key = "story_causal_gaps"
    artifact_schema_name = "story-causal-gaps.schema.json"
    canonical_filename = "story-causal-gaps.json"
    mock_filename = "story-causal-gaps.json"
    response_name = "story_causal_gaps"

    def _build_prompt(self, context: StepContext) -> str:
        return (
            "Audit every adjacent transition in the major-beat spine for missing "
            "causal preconditions. Do not add or rewrite beats.\n\n"
            "STORY REQUIREMENTS\n"
            f"{self._json(context.shared_data['story_requirements'])}\n\n"
            "MAJOR BEAT SPINE\n"
            f"{self._json(context.shared_data['story_major_beats'])}\n\n"
            "CHARACTER PROFILES\n"
            f"{self._json(context.shared_data['character_profiles'])}\n\n"
            "Rules:\n"
            "- Copy every major beat ID into major_beat_ids in exact order.\n"
            "- Produce exactly one transition assessment for each adjacent pair.\n"
            "- Mark status=sufficient only when motivation, required information, "
            "relationship state, available options, and prior consequences already "
            "make the next major beat credible.\n"
            "- For status=gap, assign one unique gap_id, identify concrete missing "
            "preconditions, and propose the minimum supporting state changes.\n"
            "- A proposal describes a needed state change, not prose, atmosphere, "
            "a repeated explanation, or a chapter/scene.\n"
            "- For status=sufficient, use gap_id=null and empty gap repair arrays.\n"
            "- Return only one JSON object matching "
            "story-causal-gaps.schema.json."
        )

    def _validate_semantics(
        self,
        context: StepContext,
        artifact: dict[str, Any],
    ) -> None:
        validate_story_causal_gaps(
            major_beats=context.shared_data["story_major_beats"],
            causal_gaps=artifact,
        )


class InterpolateStoryBeatsStep(_BeatFirstGenerationStep):
    name = "step-02b2-interpolate-story-beats"
    schema_name = "step-02b2-interpolate-story-beats.schema.json"
    input_keys = (
        "story_requirements",
        "story_major_beats",
        "story_causal_gaps",
        "character_profiles",
    )
    artifact_key = "story_beats_draft"
    artifact_schema_name = "story-beats.schema.json"
    canonical_filename = "story-beats.draft.json"
    mock_filename = "story-beats.reviewed.json"
    response_name = "supporting_beats_by_gap"

    def run(self, context: StepContext) -> StepResult:
        return self._run_supporting_only(context, retry_feedback=None)

    def run_with_prompt_revision(
        self, context: StepContext, failure_reason: str
    ) -> StepResult:
        return self._run_supporting_only(
            context,
            retry_feedback=failure_reason,
        )

    def run_fallback(
        self, context: StepContext, failure_reason: str
    ) -> StepResult:
        return self._run_supporting_only(
            context,
            retry_feedback=failure_reason,
        )

    def _run_supporting_only(
        self,
        context: StepContext,
        *,
        retry_feedback: str | None,
    ) -> StepResult:
        prompt = self._build_prompt(context)
        if retry_feedback:
            prompt += (
                "\n\nPREVIOUS ATTEMPT VALIDATION FAILURE\n"
                f"{retry_feedback}\n\n"
                "Correct this exact failure in the supporting beats only. "
                "Do not return any major beat."
            )
        temperature = context.config.temperature_for(self.name)
        response_schema = _supporting_beats_response_schema(
            context.shared_data["story_causal_gaps"]
        )
        if not _gap_assessments(context.shared_data["story_causal_gaps"]):
            groups: dict[str, list[dict[str, Any]]] = {}
            partial_response = {
                "supporting_beats_by_gap": groups,
            }
            model = "deterministic-no-causal-gaps"
            input_tokens = 0
            output_tokens = 0
        elif isinstance(
            context.text_generation_provider,
            ScenarioBodyMockTextGenerationProvider,
        ):
            groups = _mock_supporting_beats_by_gap(
                self._load_mock_artifact(),
                context.shared_data["story_causal_gaps"],
            )
            partial_response = {
                "supporting_beats_by_gap": groups,
            }
            model = "beat-first-golden-mock"
            input_tokens = max(1, len(prompt) // 4)
            output_tokens = max(
                1, len(json.dumps(groups, ensure_ascii=False)) // 4
            )
        else:
            response = generate_json_with_optional_timeout(
                context.text_generation_provider,
                prompt=prompt,
                model=context.config.text_generation.model,
                temperature=temperature,
                response_schema=_strict_api_schema(response_schema),
                response_name=self.response_name,
                timeout_seconds=(
                    context.config.text_generation.timeout_override_for(
                        self.name
                    )
                ),
            )
            partial_response = _strip_optional_nulls(
                response.data,
                response_schema,
            )
            model = response.model
            input_tokens = response.input_tokens
            output_tokens = response.output_tokens

        partial_issues = _collect_generated_artifact_schema_issues(
            schema=response_schema,
            instance=partial_response,
        )
        _raise_generated_artifact_schema_error(
            artifact_name=self.response_name,
            issues=partial_issues,
        )
        groups = partial_response["supporting_beats_by_gap"]
        artifact = assemble_interpolated_story_beats(
            major_beats=context.shared_data["story_major_beats"],
            causal_gaps=context.shared_data["story_causal_gaps"],
            supporting_beats_by_gap=groups,
        )
        self._validate_artifact_schema(
            context,
            artifact,
            _load_dereferenced_schema(self.artifact_schema_name),
        )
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
            metadata={
                "canonical_artifact": self.canonical_filename,
                "major_beat_count": len(
                    context.shared_data["story_major_beats"]["beats"]
                ),
                "supporting_beat_count": sum(
                    len(items) for items in groups.values()
                ),
            },
        )

    def _build_prompt(self, context: StepContext) -> str:
        gap_contexts = _causal_gap_contexts(
            major_beats=context.shared_data["story_major_beats"],
            causal_gaps=context.shared_data["story_causal_gaps"],
        )
        return (
            "Generate only the minimum supporting beat content required by each "
            "causal gap. The application preserves and inserts the major beats; "
            "never return a major beat.\n\n"
            "READ-ONLY GAP CONTEXTS\n"
            f"{self._json(gap_contexts)}\n\n"
            "CHARACTER PROFILES\n"
            f"{self._json(context.shared_data['character_profiles'])}\n\n"
            "Rules:\n"
            "- Return one required object key for every supplied gap_id and no "
            "other keys.\n"
            "- Return only supporting beat content. The application assigns beat_id, "
            "beat_level, parent_major_beat_id, and source_gap_ids.\n"
            "- Each gap must contain at least one supporting beat.\n"
            "- Declare the minimal scene_functions required to show each supporting "
            "state change rather than explain it.\n"
            "- Add one character_states entry for every participating character. Base "
            "their knowledge and misunderstanding on what is available at this point, "
            "not on later outcomes.\n"
            "- Every gap_id must be covered by at least one supporting beat. Do not "
            "invent gap IDs.\n"
            "- Do not turn proposals into one beat each when one state-changing beat "
            "can satisfy several preconditions.\n"
            "- Do not add description-only, repeated-warning, or recap beats.\n"
            "- Do not copy the read-only from_major_beat or to_major_beat into the "
            "response."
        )

    def _validate_semantics(
        self,
        context: StepContext,
        artifact: dict[str, Any],
    ) -> None:
        validate_interpolated_story_beats(
            major_beats=context.shared_data["story_major_beats"],
            causal_gaps=context.shared_data["story_causal_gaps"],
            interpolated_beats=artifact,
        )


def _gap_assessments(
    causal_gaps: dict[str, Any],
) -> list[dict[str, Any]]:
    return [
        assessment
        for assessment in causal_gaps["transition_assessments"]
        if assessment["status"] == "gap"
    ]


def _causal_gap_contexts(
    *,
    major_beats: dict[str, Any],
    causal_gaps: dict[str, Any],
) -> list[dict[str, Any]]:
    major_by_id = {
        beat["beat_id"]: beat for beat in major_beats["beats"]
    }
    return [
        {
            "gap_id": assessment["gap_id"],
            "assessment": assessment,
            "from_major_beat": major_by_id[
                assessment["from_major_beat_id"]
            ],
            "to_major_beat": major_by_id[
                assessment["to_major_beat_id"]
            ],
        }
        for assessment in _gap_assessments(causal_gaps)
    ]


def _supporting_beats_response_schema(
    causal_gaps: dict[str, Any],
) -> dict[str, Any]:
    beat_schema = deepcopy(
        _dereference_schema(
            {"$ref": "story-beats.schema.json#/$defs/beat"},
            {},
        )
    )
    application_owned = {
        "beat_id",
        "beat_level",
        "parent_major_beat_id",
        "source_gap_ids",
    }
    beat_schema["required"] = [
        field
        for field in beat_schema["required"]
        if field not in application_owned
    ]
    for field in application_owned:
        beat_schema["properties"].pop(field)
    gap_ids = [
        assessment["gap_id"]
        for assessment in _gap_assessments(causal_gaps)
    ]
    return {
        "type": "object",
        "required": ["supporting_beats_by_gap"],
        "additionalProperties": False,
        "properties": {
            "supporting_beats_by_gap": {
                "type": "object",
                "required": gap_ids,
                "additionalProperties": False,
                "properties": {
                    gap_id: {
                        "type": "array",
                        "minItems": 1,
                        "items": beat_schema,
                    }
                    for gap_id in gap_ids
                },
            }
        },
    }


def _mock_supporting_beats_by_gap(
    artifact: dict[str, Any],
    causal_gaps: dict[str, Any],
) -> dict[str, list[dict[str, Any]]]:
    groups = {
        assessment["gap_id"]: []
        for assessment in _gap_assessments(causal_gaps)
    }
    application_owned = {
        "beat_id",
        "beat_level",
        "parent_major_beat_id",
        "source_gap_ids",
    }
    for beat in artifact["beats"]:
        if beat["beat_level"] != "supporting":
            continue
        for gap_id in beat["source_gap_ids"]:
            if gap_id in groups:
                groups[gap_id].append(
                    {
                        key: deepcopy(value)
                        for key, value in beat.items()
                        if key not in application_owned
                    }
                )
    return groups


def assemble_interpolated_story_beats(
    *,
    major_beats: dict[str, Any],
    causal_gaps: dict[str, Any],
    supporting_beats_by_gap: dict[str, list[dict[str, Any]]],
) -> dict[str, Any]:
    assessments_by_from = {
        assessment["from_major_beat_id"]: assessment
        for assessment in _gap_assessments(causal_gaps)
    }
    expected_gap_ids = {
        assessment["gap_id"]
        for assessment in _gap_assessments(causal_gaps)
    }
    if set(supporting_beats_by_gap) != expected_gap_ids:
        raise ValueError(
            "supporting beats must cover exactly the audited causal gap IDs"
        )

    combined: list[dict[str, Any]] = []
    used_ids = {
        beat["beat_id"] for beat in major_beats["beats"]
    }
    for major in major_beats["beats"]:
        combined.append(deepcopy(major))
        assessment = assessments_by_from.get(major["beat_id"])
        if assessment is None:
            continue
        gap_id = assessment["gap_id"]
        supporting = supporting_beats_by_gap[gap_id]
        if not supporting:
            raise ValueError(
                f"causal gap {gap_id} has no supporting beat content"
            )
        for index, content in enumerate(supporting, start=1):
            beat_id = f"beat-{gap_id}-support-{index:03d}"
            suffix = index
            while beat_id in used_ids:
                suffix += 1
                beat_id = f"beat-{gap_id}-support-{suffix:03d}"
            used_ids.add(beat_id)
            combined.append(
                {
                    **deepcopy(content),
                    "beat_id": beat_id,
                    "beat_level": "supporting",
                    "parent_major_beat_id": assessment[
                        "to_major_beat_id"
                    ],
                    "source_gap_ids": [gap_id],
                }
            )
    return {
        "requirements_title": major_beats["requirements_title"],
        "beats": combined,
    }


class BuildStoryPlotStep(_BeatFirstGenerationStep):
    name = "step-02d-build-story-plot"
    schema_name = "step-02d-build-story-plot.schema.json"
    input_keys = ("story_requirements", "story_beats", "character_profiles")
    artifact_key = "story_plot_draft"
    artifact_schema_name = "story-plot.schema.json"
    canonical_filename = "story-plot.draft.json"
    mock_filename = "story-plot.reviewed.json"
    response_name = "story_plot_draft"

    def _normalize_artifact(
        self,
        context: StepContext,
        artifact: dict[str, Any],
    ) -> None:
        try:
            restore_plot_beat_memberships(
                plot=artifact,
                beats=context.shared_data["story_beats"],
            )
        except (KeyError, TypeError, ValueError):
            # Leave malformed or semantically incomplete candidates intact so
            # full-schema and semantic validation can report the actual defect.
            return

    def _validate_semantics(
        self,
        context: StepContext,
        artifact: dict[str, Any],
    ) -> None:
        restore_plot_beat_memberships(
            plot=artifact,
            beats=context.shared_data["story_beats"],
        )

    def _build_prompt(self, context: StepContext) -> str:
        return (
            "Build a draft plot from reviewed story beats.\n\n"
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
            "- Plot-thread membership must exactly match each beat's "
            "affected_plot_thread_ids: include a beat in a thread if and only if "
            "that beat declares the thread. Do not infer additional memberships.\n"
            "- Give every hard requirement one coverage decision.\n"
            "- Do not create chapters or scenes.\n"
            "- Return only one JSON object matching story-plot.schema.json."
        )


class _BeatFirstReviewStep(Step):
    primary_key: str
    primary_filename: str
    report_key: str
    report_filename: str
    response_name: str
    mock_primary_filename: str
    mock_report_extra: dict[str, Any] = {}

    def __init__(self) -> None:
        self._failed_review_candidate: dict[str, Any] | None = None
        self._failed_review_context: StepContext | None = None
        self._review_failure_history: list[str] = []

    def artifact_filename(self) -> str:
        return self.primary_filename

    def artifact_payload(self, output: dict[str, Any]) -> Any:
        return output[self.primary_key]

    def restore_artifact(self, payload: Any) -> dict[str, Any]:
        return {self.primary_key: payload}

    def supplementary_artifacts(self, output: dict[str, Any]) -> dict[str, Any]:
        return {self.report_filename: output[self.report_key]}

    def run(self, context: StepContext) -> StepResult:
        self._clear_failed_review()
        prompt = self._build_prompt(context)
        return self._run_review_with_prompt(context, prompt)

    def run_with_prompt_revision(
        self, context: StepContext, failure_reason: str
    ) -> StepResult:
        return self._run_review_with_feedback(context, failure_reason)

    def run_fallback(
        self, context: StepContext, failure_reason: str
    ) -> StepResult:
        return self._run_review_with_feedback(context, failure_reason)

    def retry_phase_for_error(self, error: Exception) -> str | None:
        if isinstance(error, ValueError):
            return "prompt_revision"
        return None

    def _run_review_with_feedback(
        self,
        context: StepContext,
        failure_reason: str,
    ) -> StepResult:
        if failure_reason not in self._review_failure_history:
            self._review_failure_history.append(failure_reason)
        candidate = self._failed_review_candidate_for(context)
        candidate_feedback = ""
        if candidate is not None:
            candidate_feedback = (
                "\n\nPREVIOUS REVIEW CANDIDATE\n"
                f"{json.dumps(candidate, ensure_ascii=False, indent=2)}\n\n"
                "Use this as the repair baseline. Preserve all valid content and "
                "make only corrections required by the validation failures."
            )
        history = "\n".join(
            f"- {item}" for item in self._review_failure_history
        )
        prompt = (
            f"{self._build_prompt(context)}"
            f"{candidate_feedback}\n\n"
            "VALIDATION FAILURES FROM THIS RUN\n"
            f"{history}\n\n"
            "Correct every currently listed problem without reintroducing a "
            "previously corrected problem. Apply the corrections to both the "
            "reviewed artifact and its report."
        )
        return self._run_review_with_prompt(context, prompt)

    def _run_review_with_prompt(
        self,
        context: StepContext,
        prompt: str,
    ) -> StepResult:
        temperature = context.config.temperature_for(self.name)
        step_schema = _load_dereferenced_schema(self.schema_name)
        response_schema = step_schema["properties"]["output"]
        if isinstance(
            context.text_generation_provider,
            ScenarioBodyMockTextGenerationProvider,
        ):
            primary = json.loads(
                (_GOLDEN / self.mock_primary_filename).read_text(encoding="utf-8")
            )
            report = {
                "passed": True,
                "summary": "Deterministic golden artifact passed semantic review.",
                "findings": [],
                **self.mock_report_extra,
            }
            model = "beat-first-golden-mock"
            input_tokens = max(1, len(prompt) // 4)
            output_tokens = max(1, len(json.dumps(primary)) // 4)
        else:
            response = generate_json_with_optional_timeout(
                context.text_generation_provider,
                prompt=prompt,
                model=context.config.text_generation.model,
                temperature=temperature,
                response_schema=_strict_api_schema(response_schema),
                response_name=self.response_name,
                timeout_seconds=(
                    context.config.text_generation.timeout_override_for(
                        self.name
                    )
                ),
            )
            normalized = _strip_optional_nulls(response.data, response_schema)
            primary = normalized[self.primary_key]
            report = normalized[self.report_key]
            model = response.model
            input_tokens = response.input_tokens
            output_tokens = response.output_tokens
        self._normalize_review_candidate(context, primary, report)
        output = {self.primary_key: primary, self.report_key: report}
        try:
            schema_issues = _collect_generated_artifact_schema_issues(
                schema=response_schema,
                instance=output,
            )
            _raise_generated_artifact_schema_error(
                artifact_name=self.response_name,
                issues=schema_issues,
            )
            if not report["passed"]:
                raise self._unresolved_review_error(
                    report=report,
                    detail=_review_report_detail(report),
                )
            self._validate_review(context, primary, report)
        except ValueError:
            self._failed_review_candidate = deepcopy(output)
            self._failed_review_context = context
            raise
        else:
            self._clear_failed_review()
        return StepResult(
            output=output,
            prompt=prompt,
            prompt_version="v1",
            prompt_hash=hashlib.sha256(prompt.encode("utf-8")).hexdigest(),
            model=model,
            temperature=temperature,
            input_tokens=input_tokens,
            output_tokens=output_tokens,
        )

    def _failed_review_candidate_for(
        self,
        context: StepContext,
    ) -> dict[str, Any] | None:
        if self._failed_review_context is not context:
            return None
        return deepcopy(self._failed_review_candidate)

    def _clear_failed_review(self) -> None:
        self._failed_review_candidate = None
        self._failed_review_context = None
        self._review_failure_history = []

    def _build_prompt(self, context: StepContext) -> str:
        raise NotImplementedError

    def _normalize_review_candidate(
        self,
        context: StepContext,
        primary: dict[str, Any],
        report: dict[str, Any],
    ) -> None:
        del context, primary, report

    def _unresolved_review_error(
        self,
        *,
        report: dict[str, Any],
        detail: str,
    ) -> Exception:
        del report
        return ValueError(
            f"{self.report_filename} reports unresolved semantic findings: "
            f"{detail}"
        )

    def _validate_review(
        self,
        context: StepContext,
        primary: dict[str, Any],
        report: dict[str, Any],
    ) -> None:
        del context, primary, report


class ReviewStoryBeatsStep(_BeatFirstReviewStep):
    name = "step-02c-review-story-beats"
    schema_name = "step-02c-review-story-beats.schema.json"
    input_keys = (
        "story_requirements",
        "story_major_beats",
        "story_causal_gaps",
        "story_beats_draft",
        "character_profiles",
    )
    primary_key = "story_beats"
    primary_filename = "story-beats.reviewed.json"
    report_key = "story_beat_review"
    report_filename = "story-beat-review.json"
    response_name = "story_beat_review"
    mock_primary_filename = "story-beats.reviewed.json"

    def run(self, context: StepContext) -> StepResult:
        return self._run_supporting_review(context, retry_feedback=None)

    def run_with_prompt_revision(
        self, context: StepContext, failure_reason: str
    ) -> StepResult:
        return self._run_supporting_review(
            context,
            retry_feedback=failure_reason,
        )

    def run_fallback(
        self, context: StepContext, failure_reason: str
    ) -> StepResult:
        return self._run_supporting_review(
            context,
            retry_feedback=failure_reason,
        )

    def _run_supporting_review(
        self,
        context: StepContext,
        *,
        retry_feedback: str | None,
    ) -> StepResult:
        prompt = self._build_prompt(context)
        if retry_feedback:
            prompt += (
                "\n\nPREVIOUS ATTEMPT VALIDATION FAILURE\n"
                f"{retry_feedback}\n\n"
                "Correct this exact failure in the reviewed supporting beats and "
                "report. Do not return or revise any major beat."
            )
        temperature = context.config.temperature_for(self.name)
        response_schema = _review_supporting_beats_response_schema(
            context.shared_data["story_causal_gaps"]
        )
        if isinstance(
            context.text_generation_provider,
            ScenarioBodyMockTextGenerationProvider,
        ):
            primary = json.loads(
                (_GOLDEN / self.mock_primary_filename).read_text(
                    encoding="utf-8"
                )
            )
            report = {
                "passed": True,
                "summary": "Deterministic golden artifact passed semantic review.",
                "findings": [],
            }
            partial_response = {
                "story_beat_review": report,
                "supporting_beats_by_gap": _mock_supporting_beats_by_gap(
                    primary,
                    context.shared_data["story_causal_gaps"],
                ),
            }
            model = "beat-first-golden-mock"
            input_tokens = max(1, len(prompt) // 4)
            output_tokens = max(
                1, len(json.dumps(primary, ensure_ascii=False)) // 4
            )
        elif not _gap_assessments(
            context.shared_data["story_causal_gaps"]
        ):
            primary = deepcopy(context.shared_data["story_beats_draft"])
            report = {
                "passed": True,
                "summary": "No causal gaps required supporting-beat review.",
                "findings": [],
            }
            partial_response = {
                "story_beat_review": report,
                "supporting_beats_by_gap": {},
            }
            model = "deterministic-no-supporting-beats"
            input_tokens = 0
            output_tokens = 0
        else:
            response = generate_json_with_optional_timeout(
                context.text_generation_provider,
                prompt=prompt,
                model=context.config.text_generation.model,
                temperature=temperature,
                response_schema=_strict_api_schema(response_schema),
                response_name="supporting_beat_review",
                timeout_seconds=(
                    context.config.text_generation.timeout_override_for(
                        self.name
                    )
                ),
            )
            partial_response = _strip_optional_nulls(
                response.data,
                response_schema,
            )
            model = response.model
            input_tokens = response.input_tokens
            output_tokens = response.output_tokens

        partial_issues = _collect_generated_artifact_schema_issues(
            schema=response_schema,
            instance=partial_response,
        )
        _raise_generated_artifact_schema_error(
            artifact_name="supporting_beat_review",
            issues=partial_issues,
        )
        report = partial_response["story_beat_review"]
        if not isinstance(
            context.text_generation_provider,
            ScenarioBodyMockTextGenerationProvider,
        ) and _gap_assessments(context.shared_data["story_causal_gaps"]):
            primary = assemble_interpolated_story_beats(
                major_beats=context.shared_data["story_major_beats"],
                causal_gaps=context.shared_data["story_causal_gaps"],
                supporting_beats_by_gap=partial_response[
                    "supporting_beats_by_gap"
                ],
            )
        output = {
            self.primary_key: primary,
            self.report_key: report,
        }
        complete_response_schema = _load_dereferenced_schema(
            self.schema_name
        )["properties"]["output"]
        complete_issues = _collect_generated_artifact_schema_issues(
            schema=complete_response_schema,
            instance=output,
        )
        _raise_generated_artifact_schema_error(
            artifact_name=self.response_name,
            issues=complete_issues,
        )
        if not report["passed"]:
            raise ValueError(
                _review_failure_message(
                    report_filename=self.report_filename,
                    report=report,
                )
            )
        self._validate_review(context, primary, report)
        return StepResult(
            output=output,
            prompt=prompt,
            prompt_version="v2",
            prompt_hash=hashlib.sha256(prompt.encode("utf-8")).hexdigest(),
            model=model,
            temperature=temperature,
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            metadata={
                "major_beat_count": len(
                    context.shared_data["story_major_beats"]["beats"]
                ),
                "supporting_beat_count": sum(
                    beat["beat_level"] == "supporting"
                    for beat in primary["beats"]
                ),
            },
        )

    def _build_prompt(self, context: StepContext) -> str:
        draft_supporting = [
            beat
            for beat in context.shared_data["story_beats_draft"]["beats"]
            if beat["beat_level"] == "supporting"
        ]
        return (
            "Audit and revise only the draft supporting beats. Return a review "
            "report and gap-keyed reviewed supporting beat content. The application "
            "preserves and reinserts every major beat; never return or revise a "
            "major beat.\n\nSTORY REQUIREMENTS\n"
            f"{json.dumps(context.shared_data['story_requirements'], ensure_ascii=False, indent=2)}"
            "\n\nREAD-ONLY GAP CONTEXTS\n"
            f"{json.dumps(_causal_gap_contexts(major_beats=context.shared_data['story_major_beats'], causal_gaps=context.shared_data['story_causal_gaps']), ensure_ascii=False, indent=2)}"
            "\n\nDRAFT SUPPORTING BEATS\n"
            f"{json.dumps(draft_supporting, ensure_ascii=False, indent=2)}"
            "\n\nCHARACTER PROFILES\n"
            f"{json.dumps(context.shared_data['character_profiles'], ensure_ascii=False, indent=2)}"
            "\n\nDetect missing state changes, repeated facts or warnings, weak turning "
            "actions, unexplained causes, offscreen key events, and removable beats. "
            "Apply every necessary merge, removal, addition, or revision in "
            "supporting_beats_by_gap. "
            "Preserve hard requirements and do not create chapters or scenes. Ensure "
            "each supporting beat provides a necessary causal bridge rather than a "
            "restatement or extra description. Return one required key for every "
            "gap_id and at least one supporting beat under each key. The application "
            "assigns beat_id, beat_level, parent_major_beat_id, and source_gap_ids. "
            "Check that every participant has one distinct, locally rational "
            "character_states entry and that no character knows later information. "
            "Apply all blocking corrections before returning. Set passed=true when "
            "the returned supporting beats have no unresolved blocking issue, even "
            "when the draft required corrections. Findings describe corrections "
            "already applied. Set passed=false only when a blocking issue cannot be "
            "corrected in the returned supporting beats."
        )

    def _validate_review(
        self,
        context: StepContext,
        primary: dict[str, Any],
        report: dict[str, Any],
    ) -> None:
        validate_interpolated_story_beats(
            major_beats=context.shared_data["story_major_beats"],
            causal_gaps=context.shared_data["story_causal_gaps"],
            interpolated_beats=primary,
        )
        draft_ids = {
            beat["beat_id"] for beat in context.shared_data["story_beats_draft"]["beats"]
        }
        reviewed_ids = {beat["beat_id"] for beat in primary["beats"]}
        known_ids = draft_ids | reviewed_ids
        requirement_ids = {
            item["requirement_id"]
            for item in context.shared_data["story_requirements"]["requirements"]
        }
        for finding in report["findings"]:
            unknown_beats = set(finding["target_beat_ids"]) - known_ids
            if unknown_beats:
                raise ValueError(
                    f"Beat review finding references unknown beats: {sorted(unknown_beats)}"
                )
            unknown_requirements = (
                set(finding["requirement_ids_to_preserve"]) - requirement_ids
            )
            if unknown_requirements:
                raise ValueError(
                    "Beat review finding references unknown requirements: "
                    f"{sorted(unknown_requirements)}"
                )


def _review_supporting_beats_response_schema(
    causal_gaps: dict[str, Any],
) -> dict[str, Any]:
    supporting_schema = _supporting_beats_response_schema(causal_gaps)
    report_schema = _load_dereferenced_schema(
        "story-beat-review.schema.json"
    )
    return {
        "type": "object",
        "required": [
            "story_beat_review",
            "supporting_beats_by_gap",
        ],
        "additionalProperties": False,
        "properties": {
            "story_beat_review": report_schema,
            "supporting_beats_by_gap": supporting_schema["properties"][
                "supporting_beats_by_gap"
            ],
        },
    }


def _review_failure_message(
    *,
    report_filename: str,
    report: dict[str, Any],
) -> str:
    return (
        f"{report_filename} reports unresolved semantic findings: "
        f"{_review_report_detail(report)}"
    )


def _review_report_detail(report: dict[str, Any]) -> str:
    details = [report["summary"]]
    findings = report.get("findings", [])
    for index, finding in enumerate(findings, start=1):
        reason = finding.get("reason") or finding.get("message")
        instruction = finding.get("instruction")
        finding_parts: list[str] = []
        if reason:
            finding_parts.append(str(reason))
        if instruction:
            finding_parts.append(f"required correction: {instruction}")
        if finding_parts:
            details.append(
                f"finding {index}: " + "; ".join(finding_parts)
            )
    return "; ".join(details)


class ReviewStoryPlotStep(_BeatFirstReviewStep):
    name = "step-02e-review-story-plot"
    schema_name = "step-02e-review-story-plot.schema.json"
    input_keys = (
        "story_requirements",
        "story_beats",
        "story_plot_draft",
        "character_profiles",
    )
    primary_key = "story_plot"
    primary_filename = "story-plot.reviewed.json"
    report_key = "story_plot_review"
    report_filename = "story-plot-review.json"
    response_name = "story_plot_review"
    mock_primary_filename = "story-plot.reviewed.json"

    def retry_phase_for_error(self, error: Exception) -> str | None:
        if isinstance(error, UpstreamStoryRequirementError):
            return "none"
        return super().retry_phase_for_error(error)

    def _unresolved_review_error(
        self,
        *,
        report: dict[str, Any],
        detail: str,
    ) -> Exception:
        if any(
            finding["code"] == "upstream_requirement_gap"
            for finding in report["findings"]
        ):
            return UpstreamStoryRequirementError(
                "Plot review found a hard requirement that is not realized by "
                "story beats; rerun from "
                "step-02b0-realize-story-requirements. "
                f"Review detail: {detail}"
            )
        return super()._unresolved_review_error(
            report=report,
            detail=detail,
        )

    def _build_prompt(self, context: StepContext) -> str:
        return (
            "Audit and revise the draft plot. Return both a review report and the "
            "complete reviewed plot artifact.\n\nSTORY REQUIREMENTS\n"
            f"{json.dumps(context.shared_data['story_requirements'], ensure_ascii=False, indent=2)}"
            "\n\nREVIEWED STORY BEATS\n"
            f"{json.dumps(context.shared_data['story_beats'], ensure_ascii=False, indent=2)}"
            "\n\nDRAFT STORY PLOT\n"
            f"{json.dumps(context.shared_data['story_plot_draft'], ensure_ascii=False, indent=2)}"
            "\n\nDetect causal gaps, passive protagonist structure, weak consequences, "
            "stalled or unrelated threads, an unearned climax, resolution mismatch, "
            "and coincidental rescue. Ensure plot_threads[].beat_ids exactly match "
            "the reviewed beats' affected_plot_thread_ids in both directions; remove "
            "any inferred membership that the beat does not declare. Apply every "
            "correction in story_plot without creating chapters or scenes. "
            "The application reconstructs main_beat_ids and every plot thread's "
            "beat_ids from reviewed beats; do not use those lists to infer new "
            "memberships. Apply all correctable findings before returning. Findings "
            "describe corrections already applied, and passed must be true when the "
            "returned plot has no unresolved blocking issue. Set passed=false only "
            "when a blocking issue cannot be corrected in the plot. If a hard "
            "requirement needs a beat that does not exist, use finding code "
            "upstream_requirement_gap and do not invent that fact in the plot."
        )

    def _normalize_review_candidate(
        self,
        context: StepContext,
        primary: dict[str, Any],
        report: dict[str, Any],
    ) -> None:
        del report
        try:
            restore_plot_beat_memberships(
                plot=primary,
                beats=context.shared_data["story_beats"],
            )
        except (KeyError, TypeError, ValueError):
            # Preserve invalid candidates for full-schema and semantic feedback.
            return

    def _validate_review(
        self,
        context: StepContext,
        primary: dict[str, Any],
        report: dict[str, Any],
    ) -> None:
        del report
        restore_plot_beat_memberships(
            plot=primary,
            beats=context.shared_data["story_beats"],
        )
        beat_memberships = {
            (beat["beat_id"], thread_id)
            for beat in context.shared_data["story_beats"]["beats"]
            for thread_id in beat["affected_plot_thread_ids"]
        }
        thread_memberships = {
            (beat_id, thread["thread_id"])
            for thread in primary["plot_threads"]
            for beat_id in thread["beat_ids"]
        }
        missing_from_plot = sorted(beat_memberships - thread_memberships)
        undeclared_by_beats = sorted(thread_memberships - beat_memberships)
        if missing_from_plot or undeclared_by_beats:
            details: list[str] = []
            if missing_from_plot:
                details.append(
                    "missing from plot threads: "
                    + ", ".join(
                        f"{beat_id}/{thread_id}"
                        for beat_id, thread_id in missing_from_plot[:8]
                    )
                )
            if undeclared_by_beats:
                details.append(
                    "not declared by beats: "
                    + ", ".join(
                        f"{beat_id}/{thread_id}"
                        for beat_id, thread_id in undeclared_by_beats[:8]
                    )
                )
            raise ValueError(
                "Reviewed plot thread membership does not match reviewed beats ("
                + "; ".join(details)
                + ")."
            )
        requirements_by_id = {
            requirement["requirement_id"]: requirement
            for requirement in context.shared_data["story_requirements"]["requirements"]
        }
        invalid_coverage: list[str] = []
        for coverage in primary["requirement_coverage"]:
            requirement = requirements_by_id.get(coverage["requirement_id"])
            if requirement is None or requirement["obligation"] != "must":
                continue
            deferred = requirement["category"] in {"length", "structure"}
            if coverage["status"] == "satisfied":
                continue
            if deferred and coverage["status"] == "not_applicable":
                continue
            invalid_coverage.append(coverage["requirement_id"])
        if invalid_coverage:
            raise ValueError(
                "Reviewed plot leaves hard narrative requirements unsatisfied: "
                f"{sorted(invalid_coverage)}"
            )


class UpstreamStoryRequirementError(ValueError):
    pass


def restore_plot_beat_memberships(
    *,
    plot: dict[str, Any],
    beats: dict[str, Any],
) -> None:
    ordered_beats = beats["beats"]
    declared_thread_ids = {
        thread_id
        for beat in ordered_beats
        for thread_id in beat["affected_plot_thread_ids"]
    }
    retained_threads = [
        thread
        for thread in plot["plot_threads"]
        if thread["thread_id"] in declared_thread_ids
    ]
    present_thread_ids = {
        thread["thread_id"] for thread in retained_threads
    }
    missing_thread_ids = declared_thread_ids - present_thread_ids
    if missing_thread_ids:
        raise ValueError(
            "Plot is missing declared thread definitions: "
            f"{sorted(missing_thread_ids)}"
        )
    # Commit the deterministic projection only after all prerequisites pass.
    # A failed normalization must leave the candidate intact for semantic
    # validation and retry feedback.
    plot["plot_threads"] = retained_threads
    plot["main_beat_ids"] = [
        beat["beat_id"] for beat in ordered_beats
    ]
    for thread in plot["plot_threads"]:
        thread_id = thread["thread_id"]
        thread["beat_ids"] = [
            beat["beat_id"]
            for beat in ordered_beats
            if thread_id in beat["affected_plot_thread_ids"]
        ]


class PlanCausalDebtsStep(_BeatFirstGenerationStep):
    name = "step-02e1-plan-causal-debts"
    schema_name = "step-02e1-plan-causal-debts.schema.json"
    input_keys = ("story_beats", "story_plot")
    artifact_key = "story_causal_debts"
    artifact_schema_name = "story-causal-debts.schema.json"
    canonical_filename = "story-causal-debts.json"
    mock_filename = "story-causal-debts.json"
    response_name = "story_causal_debts"

    def __init__(self) -> None:
        self._failure_history: list[str] = []

    def run(self, context: StepContext) -> StepResult:
        self._failure_history = []
        return super().run(context)

    def run_with_prompt_revision(
        self, context: StepContext, failure_reason: str
    ) -> StepResult:
        return self._run_with_feedback(context, failure_reason)

    def run_fallback(
        self, context: StepContext, failure_reason: str
    ) -> StepResult:
        return self._run_with_feedback(context, failure_reason)

    def _run_with_feedback(
        self,
        context: StepContext,
        failure_reason: str,
    ) -> StepResult:
        if failure_reason not in self._failure_history:
            self._failure_history.append(failure_reason)
        history = "\n".join(
            f"- {reason}" for reason in self._failure_history
        )
        prompt = (
            f"{self._build_prompt(context)}\n\n"
            "ALL VALIDATION FAILURES FROM THIS RUN\n"
            f"{history}\n\n"
            "Correct every listed scheduling failure. Preserve valid debts and "
            "do not move a source beat or invent a new beat. Do not reintroduce "
            "an issue reported by an earlier attempt."
        )
        return self._run_with_prompt(context, prompt)

    def _build_prompt(self, context: StepContext) -> str:
        return (
            "Plan delayed consequences as explicit causal debts.\n\n"
            "REVIEWED STORY BEATS\n"
            f"{self._json(context.shared_data['story_beats'])}\n\n"
            "REVIEWED STORY PLOT\n"
            f"{self._json(context.shared_data['story_plot'])}\n\n"
            "Rules:\n"
            "- Create at least one causal debt for every beat with a decision or "
            "irreversible_consequence.\n"
            "- Select source_beat_id carefully. The application copies "
            "source_decision from that reviewed beat, so do not use the field to "
            "paraphrase or alter the source decision.\n"
            "- Separate the immediate result from the delayed consequence.\n"
            "- Reference only reviewed beat IDs for the source, earliest "
            "manifestation, deadline, payoff, and beat-completed conditions.\n"
            "- A payoff must not precede its earliest manifestation or exceed its "
            "deadline.\n"
            "- Every non-null earliest manifestation, deadline, and payoff must be "
            "strictly later than its source beat.\n"
            "- When the source is the final reviewed beat, use "
            "planned_ending_status=intentionally_open and set earliest manifestation, "
            "deadline, and payoff to null; never point backward to an earlier beat.\n"
            "- Use planned_ending_status=intentionally_open with no payoff when the "
            "story deliberately ends before collection. Unpaid debt is not an error.\n"
            "- Explain the intended ending effect for every debt.\n"
            "- Do not create scenes, chapters, or prose.\n"
            "- Return only one JSON object matching story-causal-debts.schema.json."
        )

    def _normalize_artifact(
        self,
        context: StepContext,
        artifact: dict[str, Any],
    ) -> None:
        try:
            restore_causal_debt_source_decisions(
                beats=context.shared_data["story_beats"],
                causal_debts=artifact,
            )
            normalize_terminal_causal_debts(
                plot=context.shared_data["story_plot"],
                causal_debts=artifact,
            )
        except (KeyError, TypeError):
            # Structural failures belong to the complete local schema check.
            return

    def _validate_semantics(
        self,
        context: StepContext,
        artifact: dict[str, Any],
    ) -> None:
        validate_story_causal_debts(
            beats=context.shared_data["story_beats"],
            plot=context.shared_data["story_plot"],
            causal_debts=artifact,
        )


class FinalizeStoryDesignStep(_BeatFirstGenerationStep):
    name = "step-02f-finalize-story-design"
    schema_name = "step-02f-finalize-story-design.schema.json"
    input_keys = (
        "story_requirements",
        "story_beats",
        "story_plot",
        "story_causal_debts",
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
            "CAUSAL DEBT PLAN\n"
            f"{self._json(context.shared_data['story_causal_debts'])}\n\n"
            "CHARACTER PROFILES\n"
            f"{self._json(context.shared_data['character_profiles'])}\n\n"
            "Rules:\n"
            "- Preserve plot_id, central_question, initial_state, and final_state.\n"
            "- Derive theme progression, character and relationship arcs, "
            "foreshadowing, information reveals, and continuity constraints from "
            "existing beats.\n"
            "- Preserve causal-debt manifestation and payoff timing in the design.\n"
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


class PlanCharacterInteractionDynamicsStep(_BeatFirstGenerationStep):
    name = "step-02f1-plan-character-interaction-dynamics"
    schema_name = (
        "step-02f1-plan-character-interaction-dynamics.schema.json"
    )
    input_keys = (
        "story_requirements",
        "story_beats",
        "story_plot",
        "story_causal_debts",
        "story_design",
        "character_profiles",
    )
    artifact_key = "character_interaction_dynamics"
    artifact_schema_name = "character-interaction-dynamics.schema.json"
    canonical_filename = "character-interaction-dynamics.json"
    mock_filename = "character-interaction-dynamics.json"
    response_name = "character_interaction_dynamics"

    def run_with_prompt_revision(
        self, context: StepContext, failure_reason: str
    ) -> StepResult:
        return self._run_with_feedback(context, failure_reason)

    def run_fallback(
        self, context: StepContext, failure_reason: str
    ) -> StepResult:
        return self._run_with_feedback(context, failure_reason)

    def retry_phase_for_error(self, error: Exception) -> str | None:
        if isinstance(error, CharacterInteractionValidationError):
            return "prompt_revision"
        return None

    def _run_with_feedback(
        self,
        context: StepContext,
        failure_reason: str,
    ) -> StepResult:
        prompt = (
            f"{self._build_prompt(context)}\n\n"
            "PREVIOUS ATTEMPT VALIDATION FAILURES\n"
            f"{failure_reason}\n\n"
            "Correct every listed issue while preserving valid dynamics and all "
            "upstream story facts. Do not suppress an issue by inventing beats, "
            "participants, knowledge, leverage, or relationship changes."
        )
        return self._run_with_prompt(context, prompt)

    def _build_prompt(self, context: StepContext) -> str:
        return (
            "Plan character interaction dynamics from the finalized story "
            "structure. This artifact describes psychological pressure and "
            "interpersonal leverage before scenes are assembled.\n\n"
            "STORY REQUIREMENTS\n"
            f"{self._json(context.shared_data['story_requirements'])}\n\n"
            "REVIEWED STORY BEATS\n"
            f"{self._json(context.shared_data['story_beats'])}\n\n"
            "REVIEWED STORY PLOT\n"
            f"{self._json(context.shared_data['story_plot'])}\n\n"
            "CAUSAL DEBT PLAN\n"
            f"{self._json(context.shared_data['story_causal_debts'])}\n\n"
            "FINAL STORY DESIGN\n"
            f"{self._json(context.shared_data['story_design'])}\n\n"
            "CHARACTER PROFILES\n"
            f"{self._json(context.shared_data['character_profiles'])}\n\n"
            "Rules:\n"
            "- Create dynamics only where two or more participating characters "
            "genuinely affect one another's choices, perceptions, or relationship. "
            "Do not force interpersonal conflict into every beat.\n"
            "- Preserve every reviewed beat, plot fact, causal-debt schedule, "
            "relationship arc, information reveal, and character profile. Reference "
            "only existing IDs and keep source_beat_ids in plot order.\n"
            "- Give every participant exactly one participant_psychologies entry. "
            "Separate surface_goal, private_goal, unacknowledged desire, fear, "
            "protected self-image, relationship need, impulse, inhibition, and "
            "chosen behavior.\n"
            "- Make every interpretation and possible misreading target another "
            "participant. Do not designate one character as always correct or "
            "another as irrational.\n"
            "- For negotiation, establish mutual dependency and at least one real "
            "asymmetry in information, authority, resources, status, relationship, "
            "emotion, or alternative options. Every advantage needs a use or "
            "disclosure cost. A mutual dependency must affect at least two "
            "interaction participants; it need not affect every participant in a "
            "multi-party interaction.\n"
            "- Include a source beat only when at least two participants from this "
            "interaction actually participate in that beat.\n"
            "- Set available_from_beat_id to the earliest reviewed beat at which an "
            "asymmetry may influence behavior, or null only when it is an initial "
            "condition. In a multi-beat dynamic, availability may begin at any source "
            "beat, but not after the final source beat. Never make later information "
            "available early.\n"
            "- Choose emotional_exchange, practical_exchange, or nonverbal when "
            "negotiation would be artificial. Provide observable nonverbal options "
            "for nonverbal dynamics.\n"
            "- Define an intended psychological and relationship change through "
            "observable evidence while preserving remaining tension when natural.\n"
            "- Add scene_assembly_requirements that make the pressure observable, "
            "including an activity, discovery, prior unresolved question, ongoing "
            "exchange, or urgent event that could motivate speech when speech is "
            "appropriate.\n"
            "- Do not write scenes, prose, dialogue, individual utterances, or an "
            "ordered exchange. Do not pad the story with greetings, small talk, "
            "repeated objections, or delayed conclusions.\n"
            "- Return only one JSON object matching "
            "character-interaction-dynamics.schema.json."
        )

    def _validate_semantics(
        self,
        context: StepContext,
        artifact: dict[str, Any],
    ) -> None:
        validate_character_interaction_dynamics(
            dynamics=artifact,
            beats=context.shared_data["story_beats"],
            plot=context.shared_data["story_plot"],
            design=context.shared_data["story_design"],
            character_profiles=context.shared_data["character_profiles"],
        )


class AssembleStoryScenesStep(_BeatFirstGenerationStep):
    name = "step-02g-assemble-story-scenes"
    schema_name = "step-02g-assemble-story-scenes.schema.json"
    input_keys = (
        "story_beats",
        "story_plot",
        "story_causal_debts",
        "story_design",
        "character_interaction_dynamics",
        "character_profiles",
    )
    artifact_key = "story_scenes_draft"
    artifact_schema_name = "story-scenes.schema.json"
    canonical_filename = "story-scenes.draft.json"
    mock_filename = "story-scenes.reviewed.json"
    response_name = "story_scenes_draft"
    _rejected_contract_version = 3
    _full_regeneration_issue_codes = frozenset(
        {
            "plot_id_mismatch",
            "duplicate_scene_id",
        }
    )

    def __init__(self) -> None:
        self._failed_candidate: dict[str, Any] | None = None
        self._failed_candidate_context: StepContext | None = None
        self._failed_candidate_reason = ""
        self._failed_issue_payloads: list[dict[str, Any]] = []
        self._failure_history: list[str] = []
        self._current_issue_count: int | None = None

    def run(self, context: StepContext) -> StepResult:
        self._clear_failed_candidate()
        if self._load_rejected_candidate(context):
            return self._run_with_feedback(
                context,
                self._failed_candidate_reason,
            )
        return super().run(context)

    def run_with_prompt_revision(
        self, context: StepContext, failure_reason: str
    ) -> StepResult:
        return self._run_with_feedback(context, failure_reason)

    def run_fallback(
        self, context: StepContext, failure_reason: str
    ) -> StepResult:
        return self._run_with_feedback(context, failure_reason)

    def retry_phase_for_error(self, error: Exception) -> str | None:
        if isinstance(error, SceneAssemblyValidationError):
            return "prompt_revision"
        return super().retry_phase_for_error(error)

    def _run_with_feedback(
        self,
        context: StepContext,
        failure_reason: str,
    ) -> StepResult:
        if (
            failure_reason
            and failure_reason not in self._failure_history
        ):
            self._failure_history.append(failure_reason)
        candidate = self._failed_candidate_for(context)
        if candidate is not None:
            if self._candidate_requires_full_regeneration(context):
                return self._run_full_candidate_regeneration(
                    context,
                    failure_reason,
                )
            return self._run_candidate_patch(
                context,
                failure_reason,
            )
        prompt = (
            f"{self._build_prompt(context)}\n\n"
            "VALIDATION FAILURES FROM THIS RUN\n"
            f"{self._format_failure_history()}\n\n"
            "Correct every listed issue while preserving valid scene assembly and "
            "all upstream beats, dynamics, causal schedules, and story facts. Do "
            "not hide an issue by dropping a required dynamic, source beat, "
            "participant, completed_dynamic_id, or intended change."
        )
        return self._run_with_prompt(context, prompt)

    def _run_full_candidate_regeneration(
        self,
        context: StepContext,
        failure_reason: str,
    ) -> StepResult:
        candidate = self._failed_candidate_for(context)
        if candidate is None:
            return self._run_with_feedback(context, failure_reason)
        prompt = (
            f"{self._build_prompt(context)}\n\n"
            "PREVIOUS COMPLETE BUT STRUCTURALLY UNREPAIRABLE CANDIDATE\n"
            f"{self._json(candidate)}\n\n"
            "STRUCTURED CURRENT VALIDATION ISSUES\n"
            f"{self._json(self._failed_issue_payloads)}\n\n"
            "CURRENT COVERAGE LEDGER FOR THE REJECTED CANDIDATE\n"
            f"{self._json(_scene_interaction_coverage_ledger(context, candidate))}"
            "\n\n"
            "VALIDATION FAILURES AND NON-REGRESSION CONDITIONS\n"
            f"{self._format_failure_history()}\n\n"
            "These issues cannot be repaired by replacing an existing scene "
            "while preserving its scene_id. Return a complete corrected story "
            "scene artifact. You may correct plot_id, scene IDs, scene count, "
            "or scene order when required. Preserve every valid beat, dynamic, "
            "participant, and causal constraint. When completion_slot_conflicts "
            "lists multiple dynamics that must complete at the same final source "
            "beat, split that beat across enough consecutive scenes to give each "
            "dynamic its own completion scene. Partition the beat's declared "
            "scene_functions across those scenes so every function is realized "
            "exactly once and every split scene realizes at least one function. "
            "Keep state_before/state_after continuity across the split scenes."
        )
        return self._run_with_prompt(context, prompt)

    def _candidate_requires_full_regeneration(
        self,
        context: StepContext,
    ) -> bool:
        candidate = self._failed_candidate
        if (
            not isinstance(candidate, dict)
            or not _scene_candidate_supports_local_patch(candidate)
        ):
            return True
        for issue in self._failed_issue_payloads:
            if issue.get("code") in self._full_regeneration_issue_codes:
                return True
            if issue.get("code") == "interaction_change_not_realized":
                dynamic_id = (
                    issue.get("dynamic_id") or issue.get("entity_id")
                )
                ledger = _scene_interaction_coverage_ledger(
                    context,
                    candidate,
                )
                matching_entry = next(
                    (
                        entry
                        for entry in ledger["dynamics"]
                        if entry["dynamic_id"] == dynamic_id
                    ),
                    None,
                )
                if (
                    matching_entry is not None
                    and matching_entry["completion_target"][
                        "requires_scene_split"
                    ]
                ):
                    return True
            if issue.get("code") != "scene_schema_violation":
                continue
            path = str(issue.get("path", ""))
            if (
                path in {"<root>", "plot_id", "scenes"}
                or path.endswith(".scene_id")
                or (
                    path.startswith("scenes.")
                    and path.count(".") == 1
                )
            ):
                return True
        return False

    def _build_prompt(self, context: StepContext) -> str:
        return (
            "Aggregate reviewed beats into draft dramatic scenes.\n\nREVIEWED BEATS\n"
            f"{self._json(context.shared_data['story_beats'])}\n\nPLOT\n"
            f"{self._json(context.shared_data['story_plot'])}\n\nSTORY DESIGN\n"
            f"{self._json(context.shared_data['story_design'])}\n\n"
            "CAUSAL DEBT PLAN\n"
            f"{self._json(context.shared_data['story_causal_debts'])}\n\n"
            "CHARACTER INTERACTION DYNAMICS\n"
            f"{self._json(context.shared_data['character_interaction_dynamics'])}"
            "\n\nMANDATORY DYNAMIC COVERAGE LEDGER\n"
            f"{self._json(_scene_interaction_coverage_ledger(context))}"
            "\n\n"
            "Combine beat functions when time, place, goal, and conflict remain "
            "continuous. Split a beat across scenes when its signal, recognition, "
            "conflict, choice, execution, or immediate result needs a distinct "
            "dramatic setting. Populate beat_realizations so included_beat_ids match "
            "their beat IDs in order. Realize every declared beat scene function "
            "exactly once across all scenes; a beat may appear in multiple consecutive "
            "scenes. Preserve plot order and keep every causal-debt manifestation and "
            "payoff within its planned schedule.\n"
            "Give every scene exactly one interaction_guidance. Assign every "
            "interaction dynamic to scenes that realize its source beats. Use "
            "interaction_mode=none with no interaction content when a scene does "
            "not realize planned interpersonal dynamics. For negotiation, "
            "emotional_exchange, or practical_exchange, create a conversation_onset "
            "from a concrete current observation, preceding action, unresolved "
            "question, ongoing exchange, or urgent event. Establish why the "
            "initiator speaks now, the entry topic, the underlying issue, and their "
            "causal bridge without writing dialogue. Use nonverbal when behavior, "
            "distance, silence, or handling an object can realize the change more "
            "naturally. Preserve exposure boundaries and never reveal later "
            "information early. Every (dynamic_id, source_beat_id) row in the "
            "coverage ledger must be covered by at least one scene that both "
            "includes the beat and references the dynamic. A dynamic may span "
            "consecutive scenes. Keep all active dynamics in source_dynamic_ids, "
            "but list only the one dynamic completed in that scene in "
            "completed_dynamic_ids; use an empty list when none completes. "
            "completed_dynamic_ids must be a subset of "
            "source_dynamic_ids, and every dynamic must be completed exactly once "
            "across the story. Complete it only in that dynamic's final assigned "
            "scene, which must realize completion_target.final_source_beat_id. "
            "After assembling scenes, use the ledger's candidate scenes and final "
            "assigned scene to check this placement. intended_change is non-null "
            "exactly when one dynamic "
            "completes in that scene. This permits one dynamic to "
            "continue while another completes in the same scene. "
            "If multiple dynamics must complete at the same final source beat, "
            "split that beat across consecutive scenes as needed: give each "
            "dynamic its own completion scene and partition the beat's declared "
            "scene_functions so each function is realized exactly once. "
            "Do not prescribe utterances, an exchange order, greetings, small talk, "
            "or repeated objections. Do not create chapters."
        )

    def _normalize_artifact(
        self,
        context: StepContext,
        artifact: dict[str, Any],
    ) -> None:
        normalize_none_interaction_guidance(artifact)
        _normalize_scene_contract_drift(
            beats=context.shared_data["story_beats"],
            dynamics=context.shared_data[
                "character_interaction_dynamics"
            ],
            scenes=artifact,
        )

    def _validate_artifact_schema(
        self,
        context: StepContext,
        artifact: dict[str, Any],
        response_schema: dict[str, Any],
    ) -> None:
        issues = _collect_generated_artifact_schema_issues(
            schema=response_schema,
            instance=artifact,
            code="scene_schema_violation",
        )
        if not issues:
            return
        error = SceneAssemblyValidationError(issues)
        self._remember_failed_candidate(
            context=context,
            artifact=artifact,
            error=error,
        )
        raise error

    def _validate_semantics(
        self,
        context: StepContext,
        artifact: dict[str, Any],
    ) -> None:
        try:
            _validate_complete_scene_artifact(
                beats=context.shared_data["story_beats"],
                plot=context.shared_data["story_plot"],
                design=context.shared_data["story_design"],
                dynamics=context.shared_data["character_interaction_dynamics"],
                scenes=artifact,
            )
        except SceneAssemblyValidationError as exc:
            self._remember_failed_candidate(
                context=context,
                artifact=artifact,
                error=exc,
            )
            raise
        else:
            self._clear_failed_candidate()
            self._delete_rejected_candidate(context)

    def _run_candidate_patch(
        self,
        context: StepContext,
        failure_reason: str,
    ) -> StepResult:
        candidate = self._failed_candidate_for(context)
        if candidate is None:
            return self._run_with_feedback(context, failure_reason)
        allowed_patch_scene_ids = _allowed_scene_patch_ids(
            context,
            candidate,
            self._failed_issue_payloads,
        )
        if not allowed_patch_scene_ids:
            return self._run_full_candidate_regeneration(
                context,
                failure_reason,
            )
        if failure_reason and failure_reason not in self._failure_history:
            self._failure_history.append(failure_reason)
        prompt = (
            "Repair only the invalid scenes in the previous complete scene "
            "candidate. Return scene_patches, not a regenerated story.\n\n"
            "PREVIOUS COMPLETE SCENE CANDIDATE\n"
            f"{self._json(candidate)}\n\n"
            "CURRENT COVERAGE LEDGER\n"
            f"{self._json(_scene_interaction_coverage_ledger(context, candidate))}"
            "\n\nAUTHORITATIVE CONTEXT FOR AFFECTED DYNAMICS AND BEATS\n"
            f"{self._json(_scene_patch_authoritative_context(context, candidate, self._failed_issue_payloads))}"
            "\n\nALLOWED SCENE IDS FOR THIS PATCH\n"
            f"{self._json(sorted(allowed_patch_scene_ids))}"
            "\n\nSTRUCTURED CURRENT VALIDATION ISSUES\n"
            f"{self._json(self._failed_issue_payloads)}"
            "\n\nDETERMINISTIC REPAIR TARGETS\n"
            f"{self._json(_scene_patch_repair_plan(context, candidate, self._failed_issue_payloads))}"
            "\n\nVALIDATION FAILURES AND NON-REGRESSION CONDITIONS\n"
            f"{self._format_failure_history()}\n\n"
            "Each scene_patch must identify an existing scene_id and provide its "
            "complete corrected replacement scene. Do not patch unrelated scenes. "
            "Preserve every already-covered source beat and every valid dynamic "
            "assignment. For a missing source beat, add the dynamic reference to "
            "an eligible scene containing that beat, or also add every listed "
            "missing participant when using a participant-repair candidate. For "
            "duplicate completion, "
            "keep the dynamic reference and correct completed_dynamic_ids rather "
            "than dropping source_dynamic_ids. Move an early completion to the "
            "completion_target.final_assigned_scene_id, or assign the dynamic to "
            "an appropriate candidate scene that realizes final_source_beat_id. "
            "When a listed completion candidate currently has "
            "interaction_mode=none, changing IDs alone is ineffective: switch it "
            "to an active interaction mode and populate the complete active "
            "guidance contract, because none-mode interaction content is "
            "deterministically cleared. For every duplicate scene function listed "
            "in the repair targets, retain it in exactly one realization and "
            "remove it from the other listed scenes; every split realization must "
            "still retain at least one declared scene function. "
            "Preserve source-beat-local participants and all valid beat "
            "realizations. Do not return an unchanged replacement."
        )
        temperature = context.config.temperature_for(self.name)
        if isinstance(
            context.text_generation_provider,
            ScenarioBodyMockTextGenerationProvider,
        ):
            repaired = self._load_mock_artifact()
            model = "beat-first-golden-mock"
            input_tokens = max(1, len(prompt) // 4)
            output_tokens = max(
                1, len(json.dumps(repaired, ensure_ascii=False)) // 4
            )
        else:
            try:
                response_schema = _scene_patch_response_schema()
                response = generate_json_with_optional_timeout(
                    context.text_generation_provider,
                    prompt=prompt,
                    model=context.config.text_generation.model,
                    temperature=temperature,
                    response_schema=_strict_api_schema(response_schema),
                    response_name="story_scene_repairs",
                    timeout_seconds=(
                        context.config.text_generation.timeout_override_for(
                            self.name
                        )
                    ),
                )
                response_data = _strip_optional_nulls(
                    response.data,
                    response_schema,
                )
                if "scene_patches" in response_data:
                    repaired = _apply_scene_replacement_patches(
                        candidate,
                        response_data["scene_patches"],
                        allowed_scene_ids=allowed_patch_scene_ids,
                    )
                elif {
                    "plot_id",
                    "scenes",
                }.issubset(response.data):
                    # Test doubles and manually supplied repair providers may return a
                    # complete replacement. Real API calls are constrained to patches.
                    repaired = deepcopy(response.data)
                else:
                    raise ValueError(
                        "Scene repair response must contain scene_patches"
                    )
            except ValueError as exc:
                self._remember_candidate_repair_failure(
                    context,
                    str(exc),
                )
                raise
            model = response.model
            input_tokens = response.input_tokens
            output_tokens = response.output_tokens

        self._normalize_artifact(context, repaired)
        self._validate_artifact_schema(
            context,
            repaired,
            _load_dereferenced_schema(self.artifact_schema_name),
        )
        self._validate_semantics(context, repaired)
        return StepResult(
            output={self.artifact_key: repaired},
            prompt=prompt,
            prompt_version=self.prompt_version,
            prompt_hash=hashlib.sha256(prompt.encode("utf-8")).hexdigest(),
            model=model,
            temperature=temperature,
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            metadata={
                "canonical_artifact": self.canonical_filename,
                "repair_mode": "scene_patch",
            },
        )

    def _remember_candidate_repair_failure(
        self,
        context: StepContext,
        failure_reason: str,
    ) -> None:
        if failure_reason not in self._failure_history:
            self._failure_history.append(failure_reason)
        self._persist_rejected_candidate(context)

    def _failed_candidate_for(
        self,
        context: StepContext,
    ) -> dict[str, Any] | None:
        if self._failed_candidate_context is not context:
            return None
        return deepcopy(self._failed_candidate)

    def _clear_failed_candidate(self) -> None:
        self._failed_candidate = None
        self._failed_candidate_context = None
        self._failed_candidate_reason = ""
        self._failed_issue_payloads = []
        self._failure_history = []
        self._current_issue_count = None

    def _remember_failed_candidate(
        self,
        *,
        context: StepContext,
        artifact: dict[str, Any],
        error: SceneAssemblyValidationError,
    ) -> None:
        reason = str(error)
        if reason not in self._failure_history:
            self._failure_history.append(reason)
        issue_count = len(error.issues)
        # Every repair response is based on the immediately preceding candidate.
        # Keep that latest state and its current issues together even when the
        # number of issues is unchanged or increases. Retaining an older
        # lower-count candidate makes later prompts target already-corrected
        # scenes while merely mentioning the new failures in history.
        self._failed_candidate = deepcopy(artifact)
        self._failed_candidate_context = context
        self._failed_candidate_reason = reason
        self._failed_issue_payloads = [
            _validation_issue_payload(issue)
            for issue in error.issues
        ]
        self._current_issue_count = issue_count
        self._persist_rejected_candidate(context)

    def _format_failure_history(self) -> str:
        return "\n".join(
            f"- {failure}" for failure in self._failure_history
        )

    def _rejected_paths(self, context: StepContext) -> tuple[Path, Path]:
        root = Path(context.artifacts_dir)
        return (
            root / "story-scenes.draft.rejected.json",
            root / "story-scenes.draft.rejected.validation.json",
        )

    def _persist_rejected_candidate(self, context: StepContext) -> None:
        if self._failed_candidate is None:
            return
        candidate_path, validation_path = self._rejected_paths(context)
        _write_json_atomic(candidate_path, self._failed_candidate)
        _write_json_atomic(
            validation_path,
            {
                "contract_version": self._rejected_contract_version,
                "input_fingerprint": self._input_fingerprint(context),
                "candidate_fingerprint": self._candidate_fingerprint(
                    self._failed_candidate
                ),
                "failure_reason": self._failed_candidate_reason,
                "issues": self._failed_issue_payloads,
                "failure_history": self._failure_history,
                "issue_count": self._current_issue_count,
            },
        )

    def _load_rejected_candidate(self, context: StepContext) -> bool:
        candidate_path, validation_path = self._rejected_paths(context)
        if not candidate_path.exists() or not validation_path.exists():
            return False
        try:
            candidate = json.loads(candidate_path.read_text(encoding="utf-8"))
            metadata = json.loads(
                validation_path.read_text(encoding="utf-8")
            )
        except (OSError, json.JSONDecodeError):
            return False
        if (
            metadata.get("contract_version")
            != self._rejected_contract_version
            or metadata.get("input_fingerprint")
            != self._input_fingerprint(context)
            or not isinstance(candidate, dict)
            or metadata.get("candidate_fingerprint")
            != self._candidate_fingerprint(candidate)
        ):
            return False
        if not _scene_candidate_supports_local_patch(candidate):
            return False
        self._normalize_artifact(context, candidate)
        schema_issues = _collect_generated_artifact_schema_issues(
            schema=_load_dereferenced_schema(self.artifact_schema_name),
            instance=candidate,
            code="scene_schema_violation",
        )
        if schema_issues:
            current_error = SceneAssemblyValidationError(schema_issues)
        else:
            try:
                _validate_complete_scene_artifact(
                    beats=context.shared_data["story_beats"],
                    plot=context.shared_data["story_plot"],
                    design=context.shared_data["story_design"],
                    dynamics=context.shared_data[
                        "character_interaction_dynamics"
                    ],
                    scenes=candidate,
                )
            except SceneAssemblyValidationError as exc:
                current_error = exc
            else:
                self._delete_rejected_candidate(context)
                return False
        self._failed_candidate = candidate
        self._failed_candidate_context = context
        self._failed_candidate_reason = str(current_error)
        self._failed_issue_payloads = [
            _validation_issue_payload(issue)
            for issue in current_error.issues
        ]
        self._failure_history = [
            str(item)
            for item in metadata.get("failure_history", [])
            if item
        ]
        if self._failed_candidate_reason not in self._failure_history:
            self._failure_history.append(self._failed_candidate_reason)
        self._current_issue_count = len(current_error.issues)
        return True

    def _delete_rejected_candidate(self, context: StepContext) -> None:
        for path in self._rejected_paths(context):
            try:
                path.unlink()
            except FileNotFoundError:
                pass

    def _input_fingerprint(self, context: StepContext) -> str:
        payload = {
            "contract_version": self._rejected_contract_version,
            "inputs": {
                key: context.shared_data[key] for key in self.input_keys
            },
        }
        encoded = json.dumps(
            payload,
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        ).encode("utf-8")
        return hashlib.sha256(encoded).hexdigest()

    @staticmethod
    def _candidate_fingerprint(candidate: dict[str, Any]) -> str:
        encoded = json.dumps(
            candidate,
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        ).encode("utf-8")
        return hashlib.sha256(encoded).hexdigest()


class ReviewStoryScenesStep(_BeatFirstReviewStep):
    name = "step-02h-review-story-scenes"
    schema_name = "step-02h-review-story-scenes.schema.json"
    input_keys = (
        "story_beats", "story_plot", "story_causal_debts", "story_design",
        "character_interaction_dynamics", "story_scenes_draft",
        "character_profiles",
    )
    primary_key = "story_scenes"
    primary_filename = "story-scenes.reviewed.json"
    report_key = "story_scene_review"
    report_filename = "story-scene-review.json"
    response_name = "story_scene_review"
    mock_primary_filename = "story-scenes.reviewed.json"
    mock_report_extra = {"warnings": []}

    def _normalize_review_candidate(
        self,
        context: StepContext,
        primary: dict[str, Any],
        report: dict[str, Any],
    ) -> None:
        del context, report
        normalize_none_interaction_guidance(primary)

    def _build_prompt(self, context: StepContext) -> str:
        beat_contract = [
            {
                "beat_id": beat["beat_id"],
                "scene_functions": beat["scene_functions"],
                "participating_character_ids": beat[
                    "participating_character_ids"
                ],
            }
            for beat in context.shared_data["story_beats"]["beats"]
        ]
        return (
            "Audit and revise draft scenes. Return a review report and complete "
            "reviewed scenes.\n\nDRAFT SCENES\n"
            f"{json.dumps(context.shared_data['story_scenes_draft'], ensure_ascii=False, indent=2)}"
            "\n\nBEAT VALIDATION CONTRACT\n"
            f"{json.dumps(beat_contract, ensure_ascii=False, indent=2)}"
            "\n\nPLOT BEAT ORDER\n"
            f"{json.dumps(context.shared_data['story_plot']['main_beat_ids'], ensure_ascii=False, indent=2)}"
            "\n\nSCENE ASSEMBLY REQUIREMENTS\n"
            f"{json.dumps(context.shared_data['story_design']['scene_assembly_requirements'], ensure_ascii=False, indent=2)}"
            "\n\nCAUSAL DEBT PLAN\n"
            f"{json.dumps(context.shared_data['story_causal_debts'], ensure_ascii=False, indent=2)}"
            "\n\nCHARACTER INTERACTION DYNAMICS\n"
            f"{json.dumps(context.shared_data['character_interaction_dynamics'], ensure_ascii=False, indent=2)}"
            "\n\nDetect missing state change, repeated conclusions or warnings, "
            "offscreen key events, unjustified participants, missing consequences, "
            "deletable scenes, unnecessary splits, and overloaded conflicts.\n\n"
            "Rules:\n"
            "- Apply every blocking correction to the returned story_scenes; do not "
            "only describe corrections in findings.\n"
            "- Findings document changes already applied to the returned scenes. "
            "Warnings are non-blocking diversity observations.\n"
            "- Set passed=true when the returned revised scenes have no unresolved "
            "blocking issue, even when the original draft required corrections.\n"
            "- Set passed=false only when a blocking issue cannot be corrected in "
            "story_scenes, and explain that remaining issue in the first finding.\n"
            "- Realize every declared beat scene function exactly once. A beat may "
            "span multiple consecutive scenes, but the same function must not be "
            "repeated. Keep included_beat_ids and beat_realizations aligned, preserve "
            "plot order, and reference only existing beat and character IDs.\n"
            "- Preserve and correct interaction_guidance. Every planned dynamic must "
            "be assigned to scenes that collectively realize all of its source "
            "beats. Each scene needs only the dynamic participants who belong to "
            "the source beats realized in that scene; do not force participants "
            "from other source beats into it. Complete every dynamic exactly once "
            "through completed_dynamic_ids, with an empty list or exactly one ID "
            "per scene. Completion belongs only in that dynamic's final assigned "
            "scene, and that scene must realize its last source beat. "
            "Conversation modes require a "
            "motivated onset grounded in "
            "the current scene or established history; do not insert generic small "
            "talk. Preserve exposure boundaries and future information timing. "
            "Use warnings, not blocking findings, for a weak onset, abrupt topic "
            "bridge, premature emotional disclosure that can be locally repaired "
            "later, or a scene that may work better nonverbally."
        )

    def _validate_review(
        self, context: StepContext, primary: dict[str, Any], report: dict[str, Any]
    ) -> None:
        scene_ids = {
            scene["scene_id"] for scene in primary["scenes"]
        } | {
            scene["scene_id"]
            for scene in context.shared_data["story_scenes_draft"]["scenes"]
        }
        unknown_targets: list[str] = []
        for finding_index, finding in enumerate(report["findings"]):
            unknown = set(finding["target_scene_ids"]) - scene_ids
            if unknown:
                unknown_targets.append(
                    f"findings[{finding_index}]: {sorted(unknown)}"
                )
        for warning_index, warning in enumerate(report["warnings"]):
            unknown = set(warning["scene_ids"]) - scene_ids
            if unknown:
                unknown_targets.append(
                    f"warnings[{warning_index}]: {sorted(unknown)}"
                )
        if unknown_targets:
            raise ValueError(
                "Scene review references unknown scenes: "
                + "; ".join(unknown_targets)
            )
        _validate_complete_scene_artifact(
            beats=context.shared_data["story_beats"],
            plot=context.shared_data["story_plot"],
            design=context.shared_data["story_design"],
            dynamics=context.shared_data["character_interaction_dynamics"],
            scenes=primary,
        )


class AssembleStoryChaptersStep(_BeatFirstGenerationStep):
    name = "step-02i-assemble-story-chapters"
    schema_name = "step-02i-assemble-story-chapters.schema.json"
    input_keys = ("story_requirements", "story_plot", "story_design", "story_scenes", "character_profiles")
    artifact_key = "story_chapters_draft"
    artifact_schema_name = "story-chapters.schema.json"
    canonical_filename = "story-chapters.draft.json"
    mock_filename = "story-chapters.reviewed.json"
    response_name = "story_chapters_draft"

    def _build_prompt(self, context: StepContext) -> str:
        structure_settings = context.shared_data["input"]["scenario_idea"].get(
            "target_length", {}
        )
        return (
            "Assemble reviewed scenes into draft chapters based on dramatic stages "
            "and turning points, never equal scene counts.\n\nREVIEWED SCENES\n"
            f"{self._json(context.shared_data['story_scenes'])}\n\nPLOT\n"
            f"{self._json(context.shared_data['story_plot'])}\n\n"
            "STRUCTURE PREFERENCES AND UPPER BOUNDS\n"
            f"{self._json(structure_settings)}\n\n"
            "Every scene must appear exactly once and in order. Each chapter needs "
            "a question, goal, state change, turning point, and a cause for the next "
            "chapter except the final chapter."
        )

    def _validate_semantics(
        self,
        context: StepContext,
        artifact: dict[str, Any],
    ) -> None:
        validate_story_chapters(
            plot=context.shared_data["story_plot"],
            scenes=context.shared_data["story_scenes"],
            chapters=artifact,
            structure_settings=context.shared_data["input"][
                "scenario_idea"
            ].get("target_length"),
        )


class ReviewStoryChaptersStep(_BeatFirstReviewStep):
    name = "step-02j-review-story-chapters"
    schema_name = "step-02j-review-story-chapters.schema.json"
    input_keys = ("story_plot", "story_design", "story_scenes", "story_chapters_draft")
    primary_key = "story_chapters"
    primary_filename = "story-chapters.reviewed.json"
    report_key = "story_chapter_review"
    report_filename = "story-chapter-review.json"
    response_name = "story_chapter_review"
    mock_primary_filename = "story-chapters.reviewed.json"

    def _build_prompt(self, context: StepContext) -> str:
        structure_settings = context.shared_data["input"]["scenario_idea"].get(
            "target_length", {}
        )
        scene_index = [
            {
                "scene_id": scene["scene_id"],
                "included_beat_ids": scene["included_beat_ids"],
                "scene_type": scene["scene_type"],
            }
            for scene in context.shared_data["story_scenes"]["scenes"]
        ]
        return (
            "Audit and revise draft chapter boundaries. Return a review report and "
            "complete reviewed chapters.\n\nDRAFT CHAPTERS\n"
            f"{json.dumps(context.shared_data['story_chapters_draft'], ensure_ascii=False, indent=2)}"
            "\n\nORDERED REVIEWED SCENE INDEX\n"
            f"{json.dumps(scene_index, ensure_ascii=False, indent=2)}"
            "\n\nPLOT STAGES AND TURNING POINTS\n"
            f"{json.dumps(context.shared_data['story_plot'], ensure_ascii=False, indent=2)}"
            "\n\nSTRUCTURE PREFERENCES AND UPPER BOUNDS\n"
            f"{json.dumps(structure_settings, ensure_ascii=False, indent=2)}"
            "\n\nReject chapters without a distinct question or turning point, page-"
            "count-only splits, overloaded stages, repeated problems, weak handoffs, "
            "and a final chapter that does not answer prior choices. Preserve every "
            "reviewed scene exactly once and in order, and obey the configured "
            "chapter and scenes-per-chapter upper bounds."
        )

    def _validate_review(
        self, context: StepContext, primary: dict[str, Any], report: dict[str, Any]
    ) -> None:
        chapter_ids = {
            chapter["chapter_id"] for chapter in primary["chapters"]
        } | {
            chapter["chapter_id"]
            for chapter in context.shared_data["story_chapters_draft"][
                "chapters"
            ]
        }
        unknown_targets: list[str] = []
        for finding_index, finding in enumerate(report["findings"]):
            unknown = set(finding["target_chapter_ids"]) - chapter_ids
            if unknown:
                unknown_targets.append(
                    f"findings[{finding_index}]: {sorted(unknown)}"
                )
        if unknown_targets:
            raise ValueError(
                "Chapter review references unknown chapters: "
                + "; ".join(unknown_targets)
            )
        validate_story_chapters(
            plot=context.shared_data["story_plot"],
            scenes=context.shared_data["story_scenes"],
            chapters=primary,
            structure_settings=context.shared_data["input"]["scenario_idea"].get(
                "target_length"
            ),
        )

    def requires_review_after_success(self, context: StepContext) -> bool:
        return context.config.beat_first_outline.require_human_review


class ConvertToScenarioOutlineStep(Step):
    name = "step-02k-convert-to-scenario-outline"
    schema_name = "step-02k-convert-to-scenario-outline.schema.json"
    input_keys = (
        "story_requirements",
        "story_beats",
        "story_plot",
        "story_design",
        "character_interaction_dynamics",
        "story_scenes",
        "story_chapters",
    )

    def artifact_filename(self) -> str:
        return "scenario-outline.json"

    def artifact_payload(self, output: dict[str, Any]) -> Any:
        return output["scenario_outline"]

    def restore_artifact(self, payload: Any) -> dict[str, Any]:
        if not isinstance(payload, dict):
            raise ValueError("scenario-outline.json must contain a JSON object")
        return {"scenario_outline": payload}

    def supplementary_artifacts(self, output: dict[str, Any]) -> dict[str, Any]:
        return {
            "scenario-outline-traceability.json": output[
                "scenario_outline_traceability"
            ]
        }

    def retry_phase_for_error(self, error: Exception) -> str | None:
        del error
        # Conversion and its validators are deterministic. Repeating the same
        # inputs cannot repair an upstream contract violation.
        return "none"

    def run(self, context: StepContext) -> StepResult:
        outline, traceability = convert_beat_first_outline(
            requirements=context.shared_data["story_requirements"],
            beats=context.shared_data["story_beats"],
            plot=context.shared_data["story_plot"],
            design=context.shared_data["story_design"],
            dynamics=context.shared_data["character_interaction_dynamics"],
            scenes=context.shared_data["story_scenes"],
            chapters=context.shared_data["story_chapters"],
            target_characters=(
                context.config.scenario_body_generation.target_characters
            ),
        )
        validate_outline_psychological_focus(
            dynamics=context.shared_data["character_interaction_dynamics"],
            scenes=context.shared_data["story_scenes"],
            outline=outline,
            traceability=traceability,
        )
        return StepResult(
            output={
                "scenario_outline": outline,
                "scenario_outline_traceability": traceability,
            },
            model="deterministic-beat-first-outline-converter",
            temperature=context.config.temperature_for(self.name),
            metadata={
                "chapter_count": len(outline["chapters"]),
                "section_count": sum(
                    len(chapter["sections"]) for chapter in outline["chapters"]
                ),
                "event_count": sum(
                    len(section["key_events"])
                    for chapter in outline["chapters"]
                    for section in chapter["sections"]
                ),
            },
        )


def _scene_interaction_coverage_ledger(
    context: StepContext,
    scenes: dict[str, Any] | None = None,
) -> dict[str, Any]:
    beats = context.shared_data["story_beats"]["beats"]
    dynamics = context.shared_data["character_interaction_dynamics"][
        "dynamics"
    ]
    beat_by_id = {beat["beat_id"]: beat for beat in beats}
    candidate_scenes = (
        scenes.get("scenes", []) if isinstance(scenes, dict) else []
    )
    dynamic_ids_by_beat: dict[str, list[str]] = {
        beat["beat_id"]: [] for beat in beats
    }
    for dynamic in dynamics:
        for beat_id in dynamic["source_beat_ids"]:
            dynamic_ids_by_beat.setdefault(beat_id, []).append(
                dynamic["interaction_dynamic_id"]
            )

    entries: list[dict[str, Any]] = []
    completion_slot_conflicts: list[dict[str, Any]] = []
    for dynamic in dynamics:
        dynamic_id = dynamic["interaction_dynamic_id"]
        dynamic_participants = set(
            dynamic["participant_character_ids"]
        )
        final_source_beat_id = dynamic["source_beat_ids"][-1]
        final_source_beat = beat_by_id[final_source_beat_id]
        final_source_realization_scenes = [
            scene
            for scene in candidate_scenes
            if final_source_beat_id in scene["included_beat_ids"]
        ]
        assigned_final_source_scenes = [
            scene
            for scene in final_source_realization_scenes
            if dynamic_id
            in scene["interaction_guidance"]["source_dynamic_ids"]
        ]
        completion_scene = (
            assigned_final_source_scenes[-1]
            if assigned_final_source_scenes
            else None
        )
        completion_scene_index = (
            candidate_scenes.index(completion_scene)
            if completion_scene is not None
            else None
        )
        occupied_by_dynamic_ids = (
            list(
                completion_scene["interaction_guidance"].get(
                    "completed_dynamic_ids",
                    [],
                )
            )
            if completion_scene is not None
            else []
        )
        later_available_completion_scene_ids = [
            scene["scene_id"]
            for scene_index, scene in enumerate(candidate_scenes)
            if (
                completion_scene_index is not None
                and scene_index > completion_scene_index
                and final_source_beat_id in scene["included_beat_ids"]
                and not scene["interaction_guidance"].get(
                    "completed_dynamic_ids",
                    [],
                )
            )
        ]
        requires_scene_split = bool(
            completion_scene is not None
            and dynamic_id not in occupied_by_dynamic_ids
            and occupied_by_dynamic_ids
            and not later_available_completion_scene_ids
        )
        if requires_scene_split:
            completion_slot_conflicts.append(
                {
                    "dynamic_id": dynamic_id,
                    "final_source_beat_id": final_source_beat_id,
                    "occupied_scene_id": completion_scene["scene_id"],
                    "occupied_by_dynamic_ids": occupied_by_dynamic_ids,
                    "required_repair": "split_final_source_beat_scene",
                }
            )
        completion_required_character_ids = sorted(
            dynamic_participants
            & set(final_source_beat["participating_character_ids"])
        )
        assigned_scene_ids = [
            scene["scene_id"]
            for scene in candidate_scenes
            if dynamic_id
            in scene["interaction_guidance"]["source_dynamic_ids"]
        ]
        completed_scene_ids = [
            scene["scene_id"]
            for scene in candidate_scenes
            if dynamic_id
            in scene["interaction_guidance"].get(
                "completed_dynamic_ids", []
            )
        ]
        coverage_rows: list[dict[str, Any]] = []
        for beat_id in dynamic["source_beat_ids"]:
            beat = beat_by_id[beat_id]
            required_character_ids = sorted(
                dynamic_participants
                & set(beat["participating_character_ids"])
            )
            eligible_scene_ids = [
                scene["scene_id"]
                for scene in candidate_scenes
                if beat_id in scene["included_beat_ids"]
                and set(required_character_ids).issubset(
                    scene["participating_character_ids"]
                )
            ]
            participant_repair_candidates = [
                {
                    "scene_id": scene["scene_id"],
                    "missing_character_ids": sorted(
                        set(required_character_ids)
                        - set(scene["participating_character_ids"])
                    ),
                }
                for scene in candidate_scenes
                if beat_id in scene["included_beat_ids"]
                and not set(required_character_ids).issubset(
                    scene["participating_character_ids"]
                )
            ]
            covering_scene_ids = [
                scene["scene_id"]
                for scene in candidate_scenes
                if beat_id in scene["included_beat_ids"]
                and dynamic_id
                in scene["interaction_guidance"]["source_dynamic_ids"]
            ]
            coverage_rows.append(
                {
                    "source_beat_id": beat_id,
                    "required_character_ids": required_character_ids,
                    "overlapping_dynamic_ids": sorted(
                        item
                        for item in dynamic_ids_by_beat.get(beat_id, [])
                        if item != dynamic_id
                    ),
                    "eligible_scene_ids": eligible_scene_ids,
                    "scene_candidates_requiring_participants": (
                        participant_repair_candidates
                    ),
                    "currently_covering_scene_ids": covering_scene_ids,
                }
            )
        entries.append(
            {
                "dynamic_id": dynamic_id,
                "source_beat_coverage": coverage_rows,
                "currently_assigned_scene_ids": assigned_scene_ids,
                "currently_completed_scene_ids": completed_scene_ids,
                "completion_requirement": "exactly_one_scene",
                "completion_target": {
                    "final_source_beat_id": final_source_beat_id,
                    "candidate_scene_ids_with_final_source_beat": [
                        scene["scene_id"]
                        for scene in final_source_realization_scenes
                    ],
                    "final_assigned_scene_id": (
                        completion_scene["scene_id"]
                        if completion_scene is not None
                        else None
                    ),
                    "occupied_by_dynamic_ids": occupied_by_dynamic_ids,
                    "later_available_completion_scene_ids": (
                        later_available_completion_scene_ids
                    ),
                    "requires_scene_split": requires_scene_split,
                    "required_character_ids": (
                        completion_required_character_ids
                    ),
                    "missing_character_ids": (
                        sorted(
                            set(completion_required_character_ids)
                            - set(
                                completion_scene[
                                    "participating_character_ids"
                                ]
                            )
                        )
                        if completion_scene is not None
                        else completion_required_character_ids
                    ),
                },
            }
        )
    return {
        "dynamics": entries,
        "completion_slot_conflicts": completion_slot_conflicts,
    }


def _scene_patch_authoritative_context(
    context: StepContext,
    candidate: dict[str, Any],
    issues: list[dict[str, Any]],
) -> dict[str, Any]:
    dynamics = context.shared_data["character_interaction_dynamics"][
        "dynamics"
    ]
    beats = context.shared_data["story_beats"]["beats"]
    dynamic_by_id = {
        dynamic["interaction_dynamic_id"]: dynamic
        for dynamic in dynamics
    }
    beat_by_id = {beat["beat_id"]: beat for beat in beats}
    candidate_scenes = candidate.get("scenes", [])
    scene_by_id = {
        scene.get("scene_id"): scene
        for scene in candidate_scenes
        if isinstance(scene, dict) and scene.get("scene_id")
    }

    affected_dynamic_ids: set[str] = set()
    affected_scene_ids: set[str] = set()
    affected_beat_ids: set[str] = set()
    for issue in issues:
        dynamic_id = issue.get("dynamic_id")
        if dynamic_id in dynamic_by_id:
            affected_dynamic_ids.add(dynamic_id)
        scene_id = issue.get("scene_id")
        if scene_id in scene_by_id:
            affected_scene_ids.add(scene_id)
        entity_id = issue.get("entity_id")
        if entity_id in dynamic_by_id:
            affected_dynamic_ids.add(entity_id)
        elif entity_id in scene_by_id:
            affected_scene_ids.add(entity_id)
        elif entity_id in beat_by_id:
            affected_beat_ids.add(entity_id)
        affected_scene_ids.update(
            scene_id
            for scene_id in issue.get("related_scene_ids", [])
            if scene_id in scene_by_id
        )
        scene_index = _scene_index_from_issue_path(
            str(issue.get("path", ""))
        )
        if (
            scene_index is not None
            and 0 <= scene_index < len(candidate_scenes)
        ):
            indexed_scene_id = candidate_scenes[scene_index].get(
                "scene_id"
            )
            if indexed_scene_id in scene_by_id:
                affected_scene_ids.add(indexed_scene_id)

    for scene_id in affected_scene_ids:
        scene = scene_by_id[scene_id]
        affected_beat_ids.update(scene.get("included_beat_ids", []))
        guidance = scene.get("interaction_guidance", {})
        affected_dynamic_ids.update(
            dynamic_id
            for dynamic_id in guidance.get("source_dynamic_ids", [])
            if dynamic_id in dynamic_by_id
        )
        affected_dynamic_ids.update(
            dynamic_id
            for dynamic_id in guidance.get("completed_dynamic_ids", [])
            if dynamic_id in dynamic_by_id
        )

    for dynamic_id in affected_dynamic_ids:
        affected_beat_ids.update(
            dynamic_by_id[dynamic_id]["source_beat_ids"]
        )

    return {
        "dynamics": [
            dynamic
            for dynamic in dynamics
            if dynamic["interaction_dynamic_id"] in affected_dynamic_ids
        ],
        "beats": [
            beat
            for beat in beats
            if beat["beat_id"] in affected_beat_ids
        ],
    }


def _scene_patch_repair_plan(
    context: StepContext,
    candidate: dict[str, Any],
    issues: list[dict[str, Any]],
) -> dict[str, Any]:
    """Describe exact repairable topology without inventing story content."""
    scenes = candidate.get("scenes", [])
    dynamics = context.shared_data["character_interaction_dynamics"][
        "dynamics"
    ]
    dynamic_by_id = {
        dynamic["interaction_dynamic_id"]: dynamic
        for dynamic in dynamics
    }
    ledger_by_id = {
        entry["dynamic_id"]: entry
        for entry in _scene_interaction_coverage_ledger(
            context,
            candidate,
        )["dynamics"]
    }

    completion_repairs: list[dict[str, Any]] = []
    missing_dynamic_ids = list(
        dict.fromkeys(
            dynamic_id
            for issue in issues
            if issue.get("code") == "interaction_change_not_realized"
            for dynamic_id in (
                issue.get("dynamic_id") or issue.get("entity_id"),
            )
            if dynamic_id in dynamic_by_id
        )
    )
    for dynamic_id in missing_dynamic_ids:
        dynamic = dynamic_by_id[dynamic_id]
        target = ledger_by_id[dynamic_id]["completion_target"]
        final_source_beat_id = target["final_source_beat_id"]
        final_beat_scenes = [
            {
                "scene_id": scene["scene_id"],
                "interaction_mode": scene["interaction_guidance"][
                    "interaction_mode"
                ],
                "source_dynamic_ids": scene["interaction_guidance"][
                    "source_dynamic_ids"
                ],
                "completed_dynamic_ids": scene["interaction_guidance"].get(
                    "completed_dynamic_ids",
                    [],
                ),
            }
            for scene in scenes
            if final_source_beat_id in scene["included_beat_ids"]
        ]
        completion_repairs.append(
            {
                "dynamic_id": dynamic_id,
                "final_source_beat_id": final_source_beat_id,
                "current_final_assigned_scene_id": target[
                    "final_assigned_scene_id"
                ],
                "occupied_by_dynamic_ids": target[
                    "occupied_by_dynamic_ids"
                ],
                "later_available_completion_scene_ids": target[
                    "later_available_completion_scene_ids"
                ],
                "final_source_beat_scene_states": final_beat_scenes,
                "required_completed_dynamic_ids": [dynamic_id],
                "required_intended_change": dynamic["intended_change"],
                "required_outcome": (
                    "Complete this dynamic exactly once in its final assigned "
                    "scene. If an existing later empty scene is used, add the "
                    "dynamic to source_dynamic_ids there and make that scene's "
                    "interaction_mode active. Alternatively, move the occupying "
                    "dynamic to the later scene and complete this dynamic in the "
                    "current final assigned scene."
                ),
            }
        )

    duplicate_beat_ids = {
        issue.get("entity_id")
        for issue in issues
        if issue.get("code") == "duplicate_scene_function_realization"
        and isinstance(issue.get("entity_id"), str)
    }
    occurrences: dict[tuple[str, str], list[str]] = {}
    for scene in scenes:
        for realization in scene.get("beat_realizations", []):
            beat_id = realization.get("beat_id")
            if beat_id not in duplicate_beat_ids:
                continue
            for scene_function in realization.get("scene_functions", []):
                occurrences.setdefault(
                    (beat_id, scene_function),
                    [],
                ).append(scene["scene_id"])
    duplicate_scene_functions = [
        {
            "beat_id": beat_id,
            "scene_function": scene_function,
            "scene_ids": scene_ids,
            "required_occurrence_count": 1,
        }
        for (beat_id, scene_function), scene_ids in occurrences.items()
        if len(scene_ids) > 1
    ]
    return {
        "missing_dynamic_completions": completion_repairs,
        "duplicate_scene_functions": duplicate_scene_functions,
    }


def _allowed_scene_patch_ids(
    context: StepContext,
    candidate: dict[str, Any],
    issues: list[dict[str, Any]],
) -> set[str]:
    candidate_scenes = candidate["scenes"]
    scene_by_id = {
        scene["scene_id"]: scene for scene in candidate_scenes
    }
    dynamics = context.shared_data["character_interaction_dynamics"][
        "dynamics"
    ]
    dynamic_by_id = {
        dynamic["interaction_dynamic_id"]: dynamic
        for dynamic in dynamics
    }
    beat_ids = {
        beat["beat_id"]
        for beat in context.shared_data["story_beats"]["beats"]
    }
    allowed: set[str] = set()
    affected_dynamic_ids: set[str] = set()
    affected_beat_ids: set[str] = set()
    for issue in issues:
        for field in ("scene_id",):
            scene_id = issue.get(field)
            if scene_id in scene_by_id:
                allowed.add(scene_id)
        allowed.update(
            scene_id
            for scene_id in issue.get("related_scene_ids", [])
            if scene_id in scene_by_id
        )
        for value in (
            issue.get("dynamic_id"),
            issue.get("entity_id"),
        ):
            if value in dynamic_by_id:
                affected_dynamic_ids.add(value)
            elif value in beat_ids:
                affected_beat_ids.add(value)
            elif value in scene_by_id:
                allowed.add(value)
        scene_index = _scene_index_from_issue_path(
            str(issue.get("path", ""))
        )
        if (
            scene_index is not None
            and 0 <= scene_index < len(candidate_scenes)
        ):
            allowed.add(candidate_scenes[scene_index]["scene_id"])

    for dynamic_id in affected_dynamic_ids:
        dynamic = dynamic_by_id[dynamic_id]
        affected_beat_ids.update(dynamic["source_beat_ids"])
        allowed.update(
            scene["scene_id"]
            for scene in candidate_scenes
            if dynamic_id
            in scene["interaction_guidance"]["source_dynamic_ids"]
        )
    allowed.update(
        scene["scene_id"]
        for scene in candidate_scenes
        if set(scene["included_beat_ids"]) & affected_beat_ids
    )
    return allowed


def _scene_index_from_issue_path(path: str) -> int | None:
    parts = path.split(".")
    if len(parts) < 2 or parts[0] != "scenes":
        return None
    try:
        return int(parts[1])
    except ValueError:
        return None


def _validation_issue_payload(issue: Any) -> dict[str, Any]:
    payload = {
        "code": issue.code,
        "path": issue.path,
        "message": issue.message,
        "entity_id": getattr(issue, "entity_id", None),
        "severity": getattr(issue, "severity", "error"),
    }
    for field in ("scene_id", "dynamic_id"):
        value = getattr(issue, field, None)
        if value is not None:
            payload[field] = value
    related_scene_ids = getattr(issue, "related_scene_ids", ())
    if related_scene_ids:
        payload["related_scene_ids"] = list(related_scene_ids)
    return payload


def _scene_patch_response_schema() -> dict[str, Any]:
    story_scene_schema = _load_dereferenced_schema(
        "story-scenes.schema.json"
    )
    scene_schema = story_scene_schema["properties"]["scenes"]["items"]
    return {
        "type": "object",
        "required": ["scene_patches"],
        "additionalProperties": False,
        "properties": {
            "scene_patches": {
                "type": "array",
                "minItems": 1,
                "items": {
                    "type": "object",
                    "required": ["scene_id", "scene"],
                    "additionalProperties": False,
                    "properties": {
                        "scene_id": {
                            "type": "string",
                            "minLength": 1,
                        },
                        "scene": scene_schema,
                    },
                },
            }
        },
    }


def _scene_candidate_supports_local_patch(
    candidate: dict[str, Any],
) -> bool:
    scenes = candidate.get("scenes")
    if not isinstance(scenes, list):
        return False
    for scene in scenes:
        if not isinstance(scene, dict):
            return False
        if not isinstance(scene.get("scene_id"), str):
            return False
        if not isinstance(scene.get("included_beat_ids"), list):
            return False
        if not all(
            isinstance(item, str)
            for item in scene["included_beat_ids"]
        ):
            return False
        if not isinstance(
            scene.get("participating_character_ids"),
            list,
        ):
            return False
        if not all(
            isinstance(item, str)
            for item in scene["participating_character_ids"]
        ):
            return False
        guidance = scene.get("interaction_guidance")
        if not isinstance(guidance, dict):
            return False
        if not isinstance(guidance.get("source_dynamic_ids"), list):
            return False
        if not all(
            isinstance(item, str)
            for item in guidance["source_dynamic_ids"]
        ):
            return False
        if not isinstance(guidance.get("completed_dynamic_ids"), list):
            return False
        if not all(
            isinstance(item, str)
            for item in guidance["completed_dynamic_ids"]
        ):
            return False
    return True


def _apply_scene_replacement_patches(
    candidate: dict[str, Any],
    patches: list[dict[str, Any]],
    *,
    allowed_scene_ids: set[str],
) -> dict[str, Any]:
    repaired = deepcopy(candidate)
    indexes = {
        scene["scene_id"]: index
        for index, scene in enumerate(repaired["scenes"])
    }
    patched_ids: set[str] = set()
    for patch in patches:
        scene_id = patch["scene_id"]
        if scene_id in patched_ids:
            raise ValueError(
                f"Scene repair contains duplicate patch for {scene_id}"
            )
        if scene_id not in indexes:
            raise ValueError(
                f"Scene repair references unknown scene: {scene_id}"
            )
        if scene_id not in allowed_scene_ids:
            raise ValueError(
                f"Scene repair attempts to patch unrelated scene: {scene_id}"
            )
        replacement = patch["scene"]
        if replacement["scene_id"] != scene_id:
            raise ValueError(
                "Scene repair replacement scene_id must match patch scene_id"
            )
        repaired["scenes"][indexes[scene_id]] = deepcopy(replacement)
        patched_ids.add(scene_id)
    return repaired


def _write_json_atomic(path: Path, payload: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f"{path.name}.tmp")
    temporary.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    temporary.replace(path)


def build_beat_first_steps() -> list[Step]:
    return [
        OrganizeStoryRequirementsStep(),
        GenerateStoryBeatsStep(),
        RealizeStoryRequirementsStep(),
        DetectCausalGapsStep(),
        InterpolateStoryBeatsStep(),
        ReviewStoryBeatsStep(),
        BuildStoryPlotStep(),
        ReviewStoryPlotStep(),
        PlanCausalDebtsStep(),
        FinalizeStoryDesignStep(),
        PlanCharacterInteractionDynamicsStep(),
        AssembleStoryScenesStep(),
        ReviewStoryScenesStep(),
        AssembleStoryChaptersStep(),
        ReviewStoryChaptersStep(),
        ConvertToScenarioOutlineStep(),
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
        if key not in {"allOf", "if", "then", "else", "uniqueItems"}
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
    if isinstance(value, dict) and not schema.get("properties"):
        alternatives = schema.get("oneOf", schema.get("anyOf", ()))
        object_schema = next(
            (
                alternative
                for alternative in alternatives
                if alternative.get("type") == "object"
                or alternative.get("properties")
            ),
            None,
        )
        if object_schema is not None:
            schema = object_schema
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
