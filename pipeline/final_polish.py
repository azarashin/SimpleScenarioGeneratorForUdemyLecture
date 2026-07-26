from __future__ import annotations

import hashlib
import json
from copy import deepcopy
from typing import Any

from .story_state_snapshot import (
    StoryStateSnapshotMismatch,
    validate_story_state_unchanged,
)
from .text_generation import ScenarioBodyMockTextGenerationProvider
from .types import Step, StepContext, StepResult


class FinalPolishResponseError(ValueError):
    pass


class FinalPolishStep(Step):
    name = "step-04c-final-polish"
    schema_name = "step-04c-final-polish.schema.json"
    input_keys = (
        "character_profiles",
        "scenario_sections",
        "story_state_snapshot",
    )

    def artifact_filename(self) -> str:
        return "scenario-sections.final.json"

    def artifact_payload(self, output: dict[str, Any]) -> Any:
        return output["scenario_sections"]

    def restore_artifact(self, payload: Any) -> dict[str, Any]:
        if not isinstance(payload, list):
            raise ValueError("scenario-sections.final.json must contain an array")
        return {"scenario_sections": payload}

    def run(self, context: StepContext) -> StepResult:
        return self._run(context, retry_feedback=None)

    def run_with_prompt_revision(
        self, context: StepContext, failure_reason: str
    ) -> StepResult:
        return self._run(context, retry_feedback=failure_reason)

    def run_fallback(
        self, context: StepContext, failure_reason: str
    ) -> StepResult:
        return self._run(context, retry_feedback=failure_reason)

    def retry_phase_for_error(self, error: Exception) -> str | None:
        if isinstance(error, FinalPolishResponseError):
            return "prompt_revision"
        return None

    def _run(
        self,
        context: StepContext,
        *,
        retry_feedback: str | None,
    ) -> StepResult:
        sections = context.shared_data["scenario_sections"]
        profiles = context.shared_data["character_profiles"]
        polished_sections: list[dict[str, Any]] = []
        prompts: list[str] = []
        input_tokens = 0
        output_tokens = 0

        for section in sections:
            prompt = _build_polish_prompt(
                section=section,
                character_profiles=profiles,
                retry_feedback=retry_feedback,
            )
            prompts.append(prompt)
            if isinstance(
                context.text_generation_provider,
                ScenarioBodyMockTextGenerationProvider,
            ):
                polished_blocks = [
                    {"block_id": block["block_id"], "text": block["text"]}
                    for block in section["narrative_blocks"]
                ]
                model = "deterministic-final-polish"
                input_tokens += max(1, len(prompt) // 4)
                output_tokens += max(
                    1,
                    len(json.dumps(polished_blocks, ensure_ascii=False)) // 4,
                )
            else:
                response = context.text_generation_provider.generate_json(
                    prompt=prompt,
                    model=context.config.text_generation.model,
                    temperature=context.config.temperature_for(self.name),
                    response_schema=_polish_response_schema(),
                    response_name=(
                        f"final_polish_{section['chapter_no']}_"
                        f"{section['section_no']}"
                    ),
                )
                polished_blocks = response.data["polished_blocks"]
                model = response.model
                input_tokens += response.input_tokens or 0
                output_tokens += response.output_tokens or 0

            polished_sections.append(
                _apply_polished_texts(
                    section=section,
                    polished_blocks=polished_blocks,
                )
            )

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
            },
        )


class ValidateFinalPolishStateStep(Step):
    name = "step-04d-validate-final-polish-state"
    schema_name = "step-04d-validate-final-polish-state.schema.json"
    input_keys = (
        "story_state_snapshot",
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
        if isinstance(error, StoryStateSnapshotMismatch):
            return "none"
        return None

    def run(self, context: StepContext) -> StepResult:
        snapshot = context.shared_data["story_state_snapshot"]
        validate_story_state_unchanged(
            snapshot=snapshot,
            causal_debt_plan=context.shared_data["story_causal_debts"],
            scenario_sections=context.shared_data["scenario_sections"],
            causal_debt_queue=context.shared_data["causal_debt_queue"],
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
    prompt = (
        "Polish only the wording of this completed scenario section. Improve "
        "readability, rhythm, character voice, and remove redundant explanation. "
        "Return exactly one polished text for every block_id, in the same order. "
        "Do not add, remove, merge, split, or reorder blocks. Do not change events, "
        "decisions, consequences, information disclosure, character knowledge, "
        "relationships, possessions, locations, chronology, speaker attribution, "
        "or causal-debt realization. Preserve ambiguity and unresolved matters. "
        "A wording change must not imply a new fact or remove an existing fact.\n\n"
        f"CHARACTER VOICES\n{json.dumps(voices, ensure_ascii=False, indent=2)}\n\n"
        f"SECTION\n{json.dumps({'chapter_no': section['chapter_no'], 'section_no': section['section_no'], 'section_title': section['section_title'], 'blocks': blocks}, ensure_ascii=False, indent=2)}"
    )
    if retry_feedback:
        prompt += (
            "\n\nPREVIOUS ATTEMPT FAILURE\n"
            f"{retry_feedback}\n\n"
            "Correct this exact failure in the new response. Re-check the source "
            "SECTION and copy every block_id exactly once in its original order. "
            "Do not preserve the invalid response structure from the previous attempt."
        )
    return prompt


def _polish_response_schema() -> dict[str, Any]:
    return {
        "type": "object",
        "required": ["polished_blocks"],
        "additionalProperties": False,
        "properties": {
            "polished_blocks": {
                "type": "array",
                "minItems": 1,
                "items": {
                    "type": "object",
                    "required": ["block_id", "text"],
                    "additionalProperties": False,
                    "properties": {
                        "block_id": {"type": "string", "minLength": 1},
                        "text": {"type": "string", "minLength": 1},
                    },
                },
            }
        },
    }


def _apply_polished_texts(
    *,
    section: dict[str, Any],
    polished_blocks: list[dict[str, Any]],
) -> dict[str, Any]:
    expected_ids = [
        block["block_id"] for block in section["narrative_blocks"]
    ]
    actual_ids = [block["block_id"] for block in polished_blocks]
    if actual_ids != expected_ids:
        raise FinalPolishResponseError(
            "Final polish must return every block_id exactly once in original order"
        )
    polished = deepcopy(section)
    for block, replacement in zip(
        polished["narrative_blocks"], polished_blocks, strict=True
    ):
        text = replacement["text"].strip()
        if not text:
            raise FinalPolishResponseError(
                f"Final polish returned empty text for {block['block_id']}"
            )
        block["text"] = text
    return polished
