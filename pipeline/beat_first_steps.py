from __future__ import annotations

import hashlib
import json
from copy import deepcopy
from pathlib import Path
from typing import Any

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
from .story_scene_validation import validate_story_scenes
from .scene_interaction_validation import (
    SceneInteractionValidationError,
    normalize_none_interaction_guidance,
    validate_scene_interaction_guidance,
)
from .outline_interaction_validation import (
    validate_outline_psychological_focus,
)
from .story_chapter_validation import validate_story_chapters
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
        return self._run_with_prompt(context, prompt)

    def _run_with_prompt(
        self,
        context: StepContext,
        prompt: str,
    ) -> StepResult:
        temperature = context.config.temperature_for(self.name)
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
            response_schema = _load_dereferenced_schema(self.artifact_schema_name)
            api_schema = _strict_api_schema(response_schema)
            response = context.text_generation_provider.generate_json(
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
        prompt = self._build_prompt(context)
        temperature = context.config.temperature_for(self.name)
        requirements = _hard_beat_requirements(
            context.shared_data["story_requirements"]
        )
        if not requirements or isinstance(
            context.text_generation_provider,
            ScenarioBodyMockTextGenerationProvider,
        ):
            artifact = deepcopy(context.shared_data["story_major_beats"])
            assessments = {
                requirement["requirement_id"]: {
                    "status": "already_realized",
                    "evidence_beat_ids": [
                        beat["beat_id"]
                        for beat in artifact["beats"]
                        if requirement["requirement_id"]
                        in beat["requirement_ids"]
                    ][:1]
                    or [artifact["beats"][0]["beat_id"]],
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
        else:
            response_schema = _requirement_realization_response_schema(
                requirements
            )
            response = context.text_generation_provider.generate_json(
                prompt=prompt,
                model=context.config.text_generation.model,
                temperature=temperature,
                response_schema=_strict_api_schema(response_schema),
                response_name=self.response_name,
            )
            normalized = _strip_optional_nulls(
                response.data,
                response_schema,
            )
            assessments = normalized["requirement_realizations"]
            artifact = apply_requirement_realizations(
                major_beats=context.shared_data["story_major_beats"],
                requirements=requirements,
                realizations=assessments,
            )
            model = response.model
            input_tokens = response.input_tokens
            output_tokens = response.output_tokens

        validate_major_beat_spine(artifact)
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
        if not _gap_assessments(context.shared_data["story_causal_gaps"]):
            groups: dict[str, list[dict[str, Any]]] = {}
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
            model = "beat-first-golden-mock"
            input_tokens = max(1, len(prompt) // 4)
            output_tokens = max(
                1, len(json.dumps(groups, ensure_ascii=False)) // 4
            )
        else:
            response_schema = _supporting_beats_response_schema(
                context.shared_data["story_causal_gaps"]
            )
            response = context.text_generation_provider.generate_json(
                prompt=prompt,
                model=context.config.text_generation.model,
                temperature=temperature,
                response_schema=_strict_api_schema(response_schema),
                response_name=self.response_name,
            )
            stripped = _strip_optional_nulls(
                response.data,
                response_schema,
            )
            groups = stripped["supporting_beats_by_gap"]
            model = response.model
            input_tokens = response.input_tokens
            output_tokens = response.output_tokens

        artifact = assemble_interpolated_story_beats(
            major_beats=context.shared_data["story_major_beats"],
            causal_gaps=context.shared_data["story_causal_gaps"],
            supporting_beats_by_gap=groups,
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

    def artifact_filename(self) -> str:
        return self.primary_filename

    def artifact_payload(self, output: dict[str, Any]) -> Any:
        return output[self.primary_key]

    def restore_artifact(self, payload: Any) -> dict[str, Any]:
        return {self.primary_key: payload}

    def supplementary_artifacts(self, output: dict[str, Any]) -> dict[str, Any]:
        return {self.report_filename: output[self.report_key]}

    def run(self, context: StepContext) -> StepResult:
        prompt = self._build_prompt(context)
        temperature = context.config.temperature_for(self.name)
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
            step_schema = _load_dereferenced_schema(self.schema_name)
            response_schema = step_schema["properties"]["output"]
            response = context.text_generation_provider.generate_json(
                prompt=prompt,
                model=context.config.text_generation.model,
                temperature=temperature,
                response_schema=_strict_api_schema(response_schema),
                response_name=self.response_name,
            )
            normalized = _strip_optional_nulls(response.data, response_schema)
            primary = normalized[self.primary_key]
            report = normalized[self.report_key]
            model = response.model
            input_tokens = response.input_tokens
            output_tokens = response.output_tokens
        output = {self.primary_key: primary, self.report_key: report}
        if not report["passed"]:
            detail = report["summary"]
            findings = report.get("findings", [])
            if findings:
                first = findings[0]
                reason = first.get("reason") or first.get("message")
                instruction = first.get("instruction")
                if reason:
                    detail += f"; first finding: {reason}"
                if instruction:
                    detail += f"; required correction: {instruction}"
            raise self._unresolved_review_error(
                report=report,
                detail=detail,
            )
        self._validate_review(context, primary, report)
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

    def _build_prompt(self, context: StepContext) -> str:
        raise NotImplementedError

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
            model = "deterministic-no-supporting-beats"
            input_tokens = 0
            output_tokens = 0
        else:
            response_schema = _review_supporting_beats_response_schema(
                context.shared_data["story_causal_gaps"]
            )
            response = context.text_generation_provider.generate_json(
                prompt=prompt,
                model=context.config.text_generation.model,
                temperature=temperature,
                response_schema=_strict_api_schema(response_schema),
                response_name="supporting_beat_review",
            )
            normalized = _strip_optional_nulls(
                response.data,
                response_schema,
            )
            report = normalized["story_beat_review"]
            primary = assemble_interpolated_story_beats(
                major_beats=context.shared_data["story_major_beats"],
                causal_gaps=context.shared_data["story_causal_gaps"],
                supporting_beats_by_gap=normalized[
                    "supporting_beats_by_gap"
                ],
            )
            model = response.model
            input_tokens = response.input_tokens
            output_tokens = response.output_tokens

        if not report["passed"]:
            raise ValueError(
                _review_failure_message(
                    report_filename=self.report_filename,
                    report=report,
                )
            )
        self._validate_review(context, primary, report)
        return StepResult(
            output={
                self.primary_key: primary,
                self.report_key: report,
            },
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
    detail = report["summary"]
    findings = report.get("findings", [])
    if findings:
        first = findings[0]
        reason = first.get("reason") or first.get("message")
        instruction = first.get("instruction")
        if reason:
            detail += f"; first finding: {reason}"
        if instruction:
            detail += f"; required correction: {instruction}"
    return (
        f"{report_filename} reports unresolved semantic findings: {detail}"
    )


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
        return None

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
    plot["plot_threads"] = [
        thread
        for thread in plot["plot_threads"]
        if thread["thread_id"] in declared_thread_ids
    ]
    present_thread_ids = {
        thread["thread_id"] for thread in plot["plot_threads"]
    }
    missing_thread_ids = declared_thread_ids - present_thread_ids
    if missing_thread_ids:
        raise ValueError(
            "Plot is missing declared thread definitions: "
            f"{sorted(missing_thread_ids)}"
        )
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
        prompt = (
            f"{self._build_prompt(context)}\n\n"
            "PREVIOUS ATTEMPT VALIDATION FAILURE\n"
            f"{failure_reason}\n\n"
            "Correct this exact scheduling failure. Preserve valid debts and do not "
            "move a source beat or invent a new beat."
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

    def _validate_semantics(
        self,
        context: StepContext,
        artifact: dict[str, Any],
    ) -> None:
        restore_causal_debt_source_decisions(
            beats=context.shared_data["story_beats"],
            causal_debts=artifact,
        )
        normalize_terminal_causal_debts(
            plot=context.shared_data["story_plot"],
            causal_debts=artifact,
        )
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
    _failed_candidate: dict[str, Any] | None = None
    _failed_candidate_context: StepContext | None = None

    def run(self, context: StepContext) -> StepResult:
        # A Step instance may be reused for another engine run. Only retries from
        # this initial attempt may see its failed candidate.
        self._clear_failed_candidate()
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
        if isinstance(error, SceneInteractionValidationError):
            return "prompt_revision"
        return None

    def _run_with_feedback(
        self,
        context: StepContext,
        failure_reason: str,
    ) -> StepResult:
        candidate = self._failed_candidate_for(context)
        candidate_feedback = ""
        if candidate is not None:
            candidate_feedback = (
                "\n\nPREVIOUS SCENE CANDIDATE (COMPACT SNAPSHOT)\n"
                f"{self._json(candidate)}\n\n"
                "Use this candidate as the repair baseline. Preserve its valid "
                "scene grouping and guidance, and make the smallest changes needed "
                "to correct the listed failures."
            )
        prompt = (
            f"{self._build_prompt(context)}"
            f"{candidate_feedback}\n\n"
            "PREVIOUS ATTEMPT VALIDATION FAILURES\n"
            f"{failure_reason}\n\n"
            "Correct every listed issue while preserving valid scene assembly and "
            "all upstream beats, dynamics, causal schedules, and story facts. Do "
            "not hide an issue by dropping a required dynamic, source beat, "
            "participant, or intended change."
        )
        return self._run_with_prompt(context, prompt)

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
            "information early. A dynamic may span consecutive scenes, but set its "
            "intended_change in exactly one scene; earlier setup scenes use null. "
            "A non-null intended_change completes every dynamic listed in that "
            "scene's source_dynamic_ids. Reference multiple dynamics together only "
            "when they genuinely complete in that same scene; otherwise keep their "
            "completion scenes separate and use null on setup scenes. "
            "Do not prescribe utterances, an exchange order, greetings, small talk, "
            "or repeated objections. Do not create chapters."
        )

    def _validate_semantics(
        self,
        context: StepContext,
        artifact: dict[str, Any],
    ) -> None:
        normalize_none_interaction_guidance(artifact)
        try:
            validate_scene_interaction_guidance(
                dynamics=context.shared_data["character_interaction_dynamics"],
                scenes=artifact,
                beats=context.shared_data["story_beats"],
                plot=context.shared_data["story_plot"],
            )
        except SceneInteractionValidationError:
            self._failed_candidate = self._compact_candidate(artifact)
            self._failed_candidate_context = context
            raise
        else:
            self._clear_failed_candidate()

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

    @staticmethod
    def _compact_candidate(
        artifact: dict[str, Any],
    ) -> dict[str, Any]:
        return {
            "plot_id": artifact.get("plot_id"),
            "scenes": [
                {
                    "scene_id": scene.get("scene_id"),
                    "included_beat_ids": deepcopy(
                        scene.get("included_beat_ids", [])
                    ),
                    "participating_character_ids": deepcopy(
                        scene.get("participating_character_ids", [])
                    ),
                    "interaction_guidance": deepcopy(
                        scene.get("interaction_guidance")
                    ),
                }
                for scene in artifact.get("scenes", [])
                if isinstance(scene, dict)
            ],
        }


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

    def _build_prompt(self, context: StepContext) -> str:
        return (
            "Audit and revise draft scenes. Return a review report and complete "
            "reviewed scenes.\n\nDRAFT SCENES\n"
            f"{json.dumps(context.shared_data['story_scenes_draft'], ensure_ascii=False, indent=2)}"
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
            "be assigned to scenes that realize its source beats, all dynamic "
            "participants must be present, and its intended change must complete "
            "exactly once. Conversation modes require a motivated onset grounded in "
            "the current scene or established history; do not insert generic small "
            "talk. Preserve exposure boundaries and future information timing. "
            "Use warnings, not blocking findings, for a weak onset, abrupt topic "
            "bridge, premature emotional disclosure that can be locally repaired "
            "later, or a scene that may work better nonverbally."
        )

    def _validate_review(
        self, context: StepContext, primary: dict[str, Any], report: dict[str, Any]
    ) -> None:
        normalize_none_interaction_guidance(primary)
        scene_ids = {scene["scene_id"] for scene in primary["scenes"]}
        for finding in report["findings"]:
            unknown = set(finding["target_scene_ids"]) - scene_ids
            if unknown:
                raise ValueError(f"Scene review references unknown scenes: {sorted(unknown)}")
        for warning in report["warnings"]:
            unknown = set(warning["scene_ids"]) - scene_ids
            if unknown:
                raise ValueError(
                    "Scene review warning references unknown scenes: "
                    f"{sorted(unknown)}"
                )
        validate_story_scenes(
            beats=context.shared_data["story_beats"],
            plot=context.shared_data["story_plot"],
            design=context.shared_data["story_design"],
            scenes=primary,
        )
        validate_scene_interaction_guidance(
            dynamics=context.shared_data["character_interaction_dynamics"],
            scenes=primary,
            beats=context.shared_data["story_beats"],
            plot=context.shared_data["story_plot"],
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
        return (
            "Audit and revise draft chapter boundaries. Return a review report and "
            "complete reviewed chapters.\n\nDRAFT CHAPTERS\n"
            f"{json.dumps(context.shared_data['story_chapters_draft'], ensure_ascii=False, indent=2)}"
            "\n\nReject chapters without a distinct question or turning point, page-"
            "count-only splits, overloaded stages, repeated problems, weak handoffs, "
            "and a final chapter that does not answer prior choices."
        )

    def _validate_review(
        self, context: StepContext, primary: dict[str, Any], report: dict[str, Any]
    ) -> None:
        chapter_ids = {chapter["chapter_id"] for chapter in primary["chapters"]}
        for finding in report["findings"]:
            unknown = set(finding["target_chapter_ids"]) - chapter_ids
            if unknown:
                raise ValueError(f"Chapter review references unknown chapters: {sorted(unknown)}")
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
