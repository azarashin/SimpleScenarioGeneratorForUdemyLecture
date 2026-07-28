from __future__ import annotations

import hashlib
import json
from copy import deepcopy
from pathlib import Path
from typing import Any

from .body_interaction_validation import (
    BodyInteractionValidationError,
    validate_body_interaction_realization,
)
from .errors import ConsistencyCheckError
from .prose_metadata_validation import (
    PRODUCTION_NOTE_PROMPT_CONTRACT,
    ProseMetadataLeakageError,
    validate_no_production_notes,
)
from .scenario_quality import ScenarioBodyQualityChecker
from .story_state_snapshot import (
    validate_story_state_unchanged,
)
from .text_generation import (
    ScenarioBodyMockTextGenerationProvider,
    generate_json_with_optional_timeout,
)
from .types import Step, StepContext, StepResult


class FinalPolishResponseError(ValueError):
    pass


class FinalPolishStep(Step):
    name = "step-04c-final-polish"
    schema_name = "step-04c-final-polish.schema.json"
    checkpoint_contract = "final-polish-section-v2"
    input_keys = (
        "character_profiles",
        "scenario_outline",
        "scenario_sections",
        "story_state_snapshot",
    )

    def __init__(self) -> None:
        self._retry_unit_key: str | None = None

    def artifact_filename(self) -> str:
        return "scenario-sections.final.json"

    def artifact_payload(self, output: dict[str, Any]) -> Any:
        return output["scenario_sections"]

    def restore_artifact(self, payload: Any) -> dict[str, Any]:
        if not isinstance(payload, list):
            raise ValueError("scenario-sections.final.json must contain an array")
        return {"scenario_sections": payload}

    def run(self, context: StepContext) -> StepResult:
        return self._run(
            context,
            retry_feedback=None,
            retry_unit_key=None,
            allow_source_fallback=False,
        )

    def run_with_prompt_revision(
        self, context: StepContext, failure_reason: str
    ) -> StepResult:
        return self._run(
            context,
            retry_feedback=failure_reason,
            retry_unit_key=self._retry_unit_key,
            allow_source_fallback=False,
        )

    def run_fallback(
        self, context: StepContext, failure_reason: str
    ) -> StepResult:
        return self._run(
            context,
            retry_feedback=failure_reason,
            retry_unit_key=self._retry_unit_key,
            allow_source_fallback=True,
        )

    def retry_phase_for_error(self, error: Exception) -> str | None:
        if isinstance(error, FinalPolishResponseError):
            return "prompt_revision"
        return None

    def _run(
        self,
        context: StepContext,
        *,
        retry_feedback: str | None,
        retry_unit_key: str | None,
        allow_source_fallback: bool,
    ) -> StepResult:
        sections = context.shared_data["scenario_sections"]
        outline_by_location = {
            (chapter["chapter_no"], section["section_no"]): section
            for chapter in context.shared_data["scenario_outline"]["chapters"]
            for section in chapter["sections"]
        }
        profiles = context.shared_data["character_profiles"]
        polished_sections: list[dict[str, Any]] = []
        prompts: list[str] = []
        input_tokens = 0
        output_tokens = 0
        interaction_warning_count = 0
        checkpoint_loaded_count = 0
        generated_section_count = 0
        model = (
            "deterministic-final-polish"
            if isinstance(
                context.text_generation_provider,
                ScenarioBodyMockTextGenerationProvider,
            )
            else context.config.text_generation.model
        )

        for section in sections:
            location = (section["chapter_no"], section["section_no"])
            unit_key = (
                f"chapter-{location[0]:03d}-section-{location[1]:03d}"
            )
            outline_section = outline_by_location[location]
            section_retry_feedback = (
                retry_feedback
                if retry_unit_key == unit_key
                else None
            )
            base_prompt = _build_polish_prompt(
                section=section,
                outline_section=outline_section,
                character_profiles=profiles,
                retry_feedback=None,
            )
            prompt = _build_polish_prompt(
                section=section,
                outline_section=outline_section,
                character_profiles=profiles,
                retry_feedback=section_retry_feedback,
            )
            prompts.append(prompt)
            response_schema = _polish_response_schema(section)
            fingerprint = self._section_fingerprint(
                context=context,
                prompt=base_prompt,
                response_schema=response_schema,
            )
            checkpoint_path = (
                Path(context.artifacts_dir)
                / "final-polish-sections"
                / f"{unit_key}.json"
            )
            checkpoint = self._load_section_checkpoint(
                context=context,
                checkpoint_path=checkpoint_path,
                fingerprint=fingerprint,
                unit_key=unit_key,
                section=section,
                outline_section=outline_section,
            )
            if checkpoint is not None:
                polished_section, warnings = checkpoint
                checkpoint_loaded_count += 1
            else:
                try:
                    if isinstance(
                        context.text_generation_provider,
                        ScenarioBodyMockTextGenerationProvider,
                    ):
                        polished_texts = {
                            block["block_id"]: block["text"]
                            for block in section["narrative_blocks"]
                        }
                        model = "deterministic-final-polish"
                        input_tokens += max(1, len(prompt) // 4)
                        output_tokens += max(
                            1,
                            len(
                                json.dumps(
                                    polished_texts,
                                    ensure_ascii=False,
                                )
                            )
                            // 4,
                        )
                    else:
                        response = generate_json_with_optional_timeout(
                            context.text_generation_provider,
                            prompt=prompt,
                            model=context.config.text_generation.model,
                            temperature=context.config.temperature_for(
                                self.name
                            ),
                            response_schema=response_schema,
                            response_name=(
                                f"final_polish_{section['chapter_no']}_"
                                f"{section['section_no']}"
                            ),
                            timeout_seconds=(
                                context.config.text_generation.timeout_override_for(
                                    self.name
                                )
                            ),
                        )
                        polished_texts = response.data["polished_texts"]
                        model = response.model
                        input_tokens += response.input_tokens or 0
                        output_tokens += response.output_tokens or 0

                    polished_section = _apply_polished_texts(
                        section=section,
                        polished_texts=polished_texts,
                    )
                    warnings = self._validate_polished_section(
                        context=context,
                        outline_section=outline_section,
                        polished_section=polished_section,
                    )
                except Exception as exc:  # noqa: BLE001
                    if (
                        allow_source_fallback
                        and isinstance(exc, FinalPolishResponseError)
                        and self._is_prose_balance_failure(str(exc))
                    ):
                        polished_texts = {
                            block["block_id"]: block["text"]
                            for block in section["narrative_blocks"]
                        }
                        polished_section = deepcopy(section)
                        warnings = self._validate_polished_section(
                            context=context,
                            outline_section=outline_section,
                            polished_section=polished_section,
                        )
                        context.trace_logger.log(
                            {
                                "run_id": context.run_id,
                                "step": self.name,
                                "event": "final_polish_source_text_restored",
                                "unit": unit_key,
                                "failure_reason": str(exc),
                            }
                        )
                    else:
                        self._retry_unit_key = unit_key
                        raise

                self._write_section_checkpoint(
                    checkpoint_path=checkpoint_path,
                    fingerprint=fingerprint,
                    polished_texts=polished_texts,
                )
                generated_section_count += 1
                context.trace_logger.log(
                    {
                        "run_id": context.run_id,
                        "step": self.name,
                        "event": "final_polish_section_checkpoint_saved",
                        "unit": unit_key,
                        "checkpoint_path": str(checkpoint_path),
                    }
                )

            if self._retry_unit_key == unit_key:
                self._retry_unit_key = None
            for warning in warnings:
                interaction_warning_count += 1
                context.trace_logger.log(
                    {
                        "run_id": context.run_id,
                        "step": self.name,
                        "event": "final_polish_interaction_warning",
                        "chapter_no": section["chapter_no"],
                        "section_no": section["section_no"],
                        "warning_code": warning.code,
                        "message": warning.message,
                    }
                )
            polished_sections.append(polished_section)

        combined_prompt = "\n\n--- NEXT SECTION ---\n\n".join(prompts)
        return StepResult(
            output={"scenario_sections": polished_sections},
            prompt=combined_prompt,
            prompt_version="v1",
            prompt_hash=hashlib.sha256(
                combined_prompt.encode("utf-8")
            ).hexdigest(),
            model=model,
            temperature=context.config.temperature_for(self.name),
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            metadata={
                "section_count": len(polished_sections),
                "block_count": sum(
                    len(section["narrative_blocks"])
                    for section in polished_sections
                ),
                "interaction_warning_count": interaction_warning_count,
                "checkpoint_loaded_count": checkpoint_loaded_count,
                "generated_section_count": generated_section_count,
                "checkpoint_dir": str(
                    Path(context.artifacts_dir) / "final-polish-sections"
                ),
            },
        )

    def _section_fingerprint(
        self,
        *,
        context: StepContext,
        prompt: str,
        response_schema: dict[str, Any],
    ) -> str:
        payload = {
            "checkpoint_contract": self.checkpoint_contract,
            "prompt": prompt,
            "model": context.config.text_generation.model,
            "temperature": context.config.temperature_for(self.name),
            "response_schema": response_schema,
        }
        return hashlib.sha256(
            json.dumps(
                payload,
                ensure_ascii=False,
                sort_keys=True,
                separators=(",", ":"),
            ).encode("utf-8")
        ).hexdigest()

    def _load_section_checkpoint(
        self,
        *,
        context: StepContext,
        checkpoint_path: Path,
        fingerprint: str,
        unit_key: str,
        section: dict[str, Any],
        outline_section: dict[str, Any],
    ) -> tuple[dict[str, Any], tuple[Any, ...]] | None:
        if not checkpoint_path.exists() or context.force:
            return None

        try:
            checkpoint = json.loads(
                checkpoint_path.read_text(encoding="utf-8")
            )
            stored_fingerprint = checkpoint.get("fingerprint")
            if stored_fingerprint != fingerprint:
                context.trace_logger.log(
                    {
                        "run_id": context.run_id,
                        "step": self.name,
                        "event": (
                            "final_polish_section_checkpoint_invalidated"
                        ),
                        "unit": unit_key,
                        "checkpoint_path": str(checkpoint_path),
                    }
                )
                return None
            polished_section = _apply_polished_texts(
                section=section,
                polished_texts=checkpoint["polished_texts"],
            )
            warnings = self._validate_polished_section(
                context=context,
                outline_section=outline_section,
                polished_section=polished_section,
            )
        except (
            AttributeError,
            KeyError,
            OSError,
            TypeError,
            ValueError,
        ) as exc:
            context.trace_logger.log(
                {
                    "run_id": context.run_id,
                    "step": self.name,
                    "event": "final_polish_section_checkpoint_rejected",
                    "unit": unit_key,
                    "checkpoint_path": str(checkpoint_path),
                    "failure_reason": str(exc),
                }
            )
            return None

        context.trace_logger.log(
            {
                "run_id": context.run_id,
                "step": self.name,
                "event": "final_polish_section_checkpoint_loaded",
                "unit": unit_key,
                "checkpoint_path": str(checkpoint_path),
            }
        )
        return polished_section, warnings

    @staticmethod
    def _is_prose_balance_failure(failure_reason: str) -> bool:
        return any(
            marker in failure_reason
            for marker in (
                "body length must be",
                "dialogue ratio must be",
                "narration ratio must be",
            )
        )

    @staticmethod
    def _validate_polished_section(
        *,
        context: StepContext,
        outline_section: dict[str, Any],
        polished_section: dict[str, Any],
    ) -> tuple[Any, ...]:
        try:
            if "key_events" in outline_section:
                body = context.config.scenario_body_generation
                subsection_count = max(
                    1,
                    len(outline_section.get("subsections", [])),
                )
                ScenarioBodyQualityChecker().check_section(
                    generated_section=polished_section,
                    outline_section=outline_section,
                    valid_character_ids={
                        profile["character_id"]
                        for profile in context.shared_data[
                            "character_profiles"
                        ]
                    },
                    min_characters=(
                        body.min_characters * subsection_count
                    ),
                    max_characters=(
                        body.max_characters * subsection_count
                    ),
                    require_event_mentions=body.require_event_mentions,
                )
            validate_no_production_notes(polished_section)
            return validate_body_interaction_realization(
                outline_section=outline_section,
                generated_section=polished_section,
            )
        except (
            BodyInteractionValidationError,
            ConsistencyCheckError,
            ProseMetadataLeakageError,
        ) as exc:
            raise FinalPolishResponseError(str(exc)) from exc

    @staticmethod
    def _write_section_checkpoint(
        *,
        checkpoint_path: Path,
        fingerprint: str,
        polished_texts: dict[str, str],
    ) -> None:
        checkpoint_path.parent.mkdir(parents=True, exist_ok=True)
        temporary_path = checkpoint_path.with_suffix(".tmp")
        temporary_path.write_text(
            json.dumps(
                {
                    "fingerprint": fingerprint,
                    "polished_texts": polished_texts,
                },
                ensure_ascii=False,
                indent=2,
            ),
            encoding="utf-8",
        )
        temporary_path.replace(checkpoint_path)


class ValidateFinalPolishStateStep(Step):
    name = "step-04d-validate-final-polish-state"
    schema_name = "step-04d-validate-final-polish-state.schema.json"
    input_keys = (
        "story_state_snapshot",
        "scenario_outline",
        "story_causal_debts",
        "scenario_sections",
        "causal_debt_queue",
    )

    def artifact_filename(self) -> str:
        return "final-polish-state-validation.json"

    def artifact_payload(self, output: dict[str, Any]) -> Any:
        return output["final_polish_state_validation"]

    def restore_artifact(self, payload: Any) -> dict[str, Any]:
        if not isinstance(payload, dict):
            raise ValueError(
                "final-polish-state-validation.json must contain an object"
            )
        return {"final_polish_state_validation": payload}

    def retry_phase_for_error(self, error: Exception) -> str | None:
        del error
        # This step only compares already-produced artifacts. No retry can change
        # its result without rerunning the upstream polish step.
        return "none"

    def run(self, context: StepContext) -> StepResult:
        snapshot = context.shared_data["story_state_snapshot"]
        validate_story_state_unchanged(
            snapshot=snapshot,
            causal_debt_plan=context.shared_data["story_causal_debts"],
            scenario_sections=context.shared_data["scenario_sections"],
            causal_debt_queue=context.shared_data["causal_debt_queue"],
        )
        outline_by_location = {
            (chapter["chapter_no"], section["section_no"]): section
            for chapter in context.shared_data["scenario_outline"]["chapters"]
            for section in chapter["sections"]
        }
        interaction_warnings = []
        for section in context.shared_data["scenario_sections"]:
            location = (section["chapter_no"], section["section_no"])
            validate_no_production_notes(section)
            warnings = validate_body_interaction_realization(
                outline_section=outline_by_location[location],
                generated_section=section,
            )
            for warning in warnings:
                interaction_warnings.append(
                    {
                        "code": warning.code,
                        "chapter_no": location[0],
                        "section_no": location[1],
                        "entity_id": warning.entity_id,
                        "message": warning.message,
                    }
                )
        report = {
            "passed": True,
            "snapshot_version": snapshot["snapshot_version"],
            "semantic_fingerprint": snapshot["semantic_fingerprint"],
            "validated_section_count": len(
                context.shared_data["scenario_sections"]
            ),
            "validated_event_count": len(snapshot["completed_event_ids"]),
            "validated_state_change_count": len(
                snapshot["state_change_ids"]
            ),
            "validated_causal_debt_count": len(
                snapshot["causal_debt_queue"]
            ),
            "interaction_warnings": interaction_warnings,
        }
        return StepResult(
            output={"final_polish_state_validation": report},
            model="deterministic-final-polish-state-validator",
            temperature=context.config.temperature_for(self.name),
            metadata=report,
        )


def _build_polish_prompt(
    *,
    section: dict[str, Any],
    outline_section: dict[str, Any],
    character_profiles: list[dict[str, Any]],
    retry_feedback: str | None = None,
) -> str:
    voices = [
        {
            "character_id": profile["character_id"],
            "name": profile["name"],
            "speech": profile["speech"],
        }
        for profile in character_profiles
    ]
    blocks = [
        {
            "block_id": block["block_id"],
            "type": block["type"],
            "speaker_id": block["speaker_id"],
            "text": block["text"],
        }
        for block in section["narrative_blocks"]
    ]
    psychological_focus = [
        {
            "subsection_no": subsection["subsection_no"],
            "subsection_title": subsection["subsection_title"],
            "psychological_focus": subsection["psychological_focus"],
        }
        for subsection in outline_section["subsections"]
    ]
    prompt = (
        "Polish only the wording of this completed scenario section. Improve "
        "readability, rhythm, character voice, and remove redundant explanation. "
        "Return polished_texts using the exact block_id keys required by the "
        "response schema. "
        "Do not add, remove, merge, split, or reorder blocks. Do not change events, "
        "decisions, consequences, information disclosure, character knowledge, "
        "relationships, possessions, locations, chronology, speaker attribution, "
        "or causal-debt realization. Preserve ambiguity and unresolved matters. "
        "A wording change must not imply a new fact or remove an existing fact.\n\n"
        "PRODUCTION NOTE CLEANUP CONTRACT\n"
        "Review findings and factual-boundary analysis belong to internal artifacts, "
        "not to the audience-facing scenario. Remove any source-provenance label, "
        "review explanation, or parenthetical production note already present in a "
        "block while preserving its supported dialogue, action, meaning, and dramatic "
        "function. Such a label is not a story fact and must not survive polishing."
        f"{PRODUCTION_NOTE_PROMPT_CONTRACT}\n\n"
        "PSYCHOLOGICAL FOCUS CONTRACT\n"
        f"{json.dumps(psychological_focus, ensure_ascii=False, indent=2)}\n\n"
        "Preserve each Subsection's expression_channel, conversation_onset, "
        "protected self-image, active misreading, unspoken_material, and intended "
        "change. Never turn nonverbal pressure into dialogue. Never make "
        "unspoken_material explicit in dialogue. Do not flatten subtext into "
        "explanation, jump directly to the underlying conflict, or add greetings, "
        "small talk, repeated objections, a dialogue-count target, or a fixed "
        "exchange sequence. Improve wording without changing how the interpersonal "
        "pressure is expressed.\n\n"
        f"CHARACTER VOICES\n{json.dumps(voices, ensure_ascii=False, indent=2)}\n\n"
        f"SECTION\n{json.dumps({'chapter_no': section['chapter_no'], 'section_no': section['section_no'], 'section_title': section['section_title'], 'blocks': blocks}, ensure_ascii=False, indent=2)}"
    )
    if retry_feedback:
        ratio_guidance = ""
        if "dialogue ratio must be" in retry_feedback:
            ratio_guidance += (
                "Preserve the accepted dialogue share by non-whitespace "
                "character count. Do not shorten dialogue or expand narration "
                "past the stated ratio band. Improve psychologically motivated "
                "speech in place without adding conversational turns.\n"
            )
        if "narration ratio must be" in retry_feedback:
            ratio_guidance += (
                "Keep narration within its stated ratio band while preserving "
                "actions, interior response, and nonverbal behavior. Do not add "
                "filler dialogue or a monologue to rebalance it.\n"
            )
        prompt += (
            "\n\nPREVIOUS ATTEMPT FAILURE\n"
            f"{retry_feedback}\n\n"
            f"{ratio_guidance}"
            "Correct this exact failure in the new response. Re-check the source "
            "SECTION and return every response-schema block_id key exactly once. "
            "Do not preserve the invalid response structure from the previous attempt."
        )
    return prompt


def _polish_response_schema(section: dict[str, Any]) -> dict[str, Any]:
    block_ids = [
        block["block_id"] for block in section["narrative_blocks"]
    ]
    return {
        "type": "object",
        "required": ["polished_texts"],
        "additionalProperties": False,
        "properties": {
            "polished_texts": {
                "type": "object",
                "required": block_ids,
                "additionalProperties": False,
                "properties": {
                    block_id: {"type": "string", "minLength": 1}
                    for block_id in block_ids
                },
            }
        },
    }


def _apply_polished_texts(
    *,
    section: dict[str, Any],
    polished_texts: dict[str, str],
) -> dict[str, Any]:
    expected_ids = {
        block["block_id"] for block in section["narrative_blocks"]
    }
    actual_ids = set(polished_texts)
    if actual_ids != expected_ids:
        raise FinalPolishResponseError(
            "Final polish must return exactly the required block_id keys"
        )
    polished = deepcopy(section)
    for block in polished["narrative_blocks"]:
        text = polished_texts[block["block_id"]].strip()
        if not text:
            raise FinalPolishResponseError(
                f"Final polish returned empty text for {block['block_id']}"
            )
        block["text"] = text
    return polished
