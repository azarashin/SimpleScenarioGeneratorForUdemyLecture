from __future__ import annotations

import json
import sys
from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace

import pytest

import pipeline.steps as steps_module
from pipeline.scenario_quality import ScenarioBodyQualityChecker
from pipeline.scenario_state import (
    advance_scenario_state,
    create_initial_scenario_state,
)
from pipeline.schema_validation import StepSchemaValidator
from pipeline.text_generation import (
    GenerationResponse,
    LLMResponseFormatError,
    MockTextGenerationProvider,
    OpenAITextGenerationProvider,
    extract_llm_json_text,
    parse_llm_json_object,
    ScenarioBodyMockTextGenerationProvider,
    TextGenerationProvider,
    create_text_generation_provider,
    resolve_api_key,
)
from pipeline.engine import ExecutionOptions, StepExecutionEngine
from pipeline.steps import GenerateSectionsStep, build_minimal_steps


class FailSecondSectionProvider(TextGenerationProvider):
    def __init__(self) -> None:
        self.delegate = ScenarioBodyMockTextGenerationProvider()
        self.calls = 0

    def generate_json(
        self, *, prompt: str, model: str, temperature: float, **_: object
    ):
        self.calls += 1
        if self.calls == 2:
            raise RuntimeError("planned section failure")
        return self.delegate.generate_json(
            prompt=prompt,
            model=model,
            temperature=temperature,
        )


def test_section_generation_restores_immutable_target_identity() -> None:
    generated = {
        "chapter_no": 99,
        "section_no": 99,
        "section_title": "Paraphrased title",
    }

    GenerateSectionsStep._restore_target_identity(
        generated,
        {"chapter_no": 2},
        {"section_no": 2, "section_title": "受話器が示すもう一人"},
    )

    assert generated == {
        "chapter_no": 2,
        "section_no": 2,
        "section_title": "受話器が示すもう一人",
    }


def test_section_generation_keeps_dynamic_npcs_out_of_character_state() -> None:
    generated = {
        "state_updates": {
            "character_locations": [
                {"character_id": "c001", "location": "office"},
                {
                    "character_id": "char_mizuno_former_guard",
                    "location": "safe house",
                },
            ],
            "possessions": [
                {"character_id": "char_mizuno_former_guard", "items": ["key"]}
            ],
            "introduced_entities": [
                {
                    "entity_id": "char_mizuno_former_guard",
                    "type": "character",
                    "name": "元警備員・水野",
                    "description": "正式プロフィールを持たない臨時NPC。",
                }
            ],
        }
    }

    removed = GenerateSectionsStep._normalize_character_state_updates(
        generated, {"c001"}
    )

    assert removed == {"char_mizuno_former_guard"}
    assert generated["state_updates"]["character_locations"] == [
        {"character_id": "c001", "location": "office"}
    ]
    assert generated["state_updates"]["possessions"] == []
    assert generated["state_updates"]["introduced_entities"][0][
        "entity_id"
    ] == "char_mizuno_former_guard"


class InvalidFormatOnceProvider(TextGenerationProvider):
    def __init__(self) -> None:
        self.delegate = ScenarioBodyMockTextGenerationProvider()
        self.calls = 0

    def generate_json(
        self, *, prompt: str, model: str, temperature: float, **_: object
    ):
        self.calls += 1
        if self.calls == 1:
            parse_llm_json_object('```json\n{"scenario_sections": []}\n```')
        return self.delegate.generate_json(
            prompt=prompt,
            model=model,
            temperature=temperature,
        )


class AlwaysFailProvider(TextGenerationProvider):
    def __init__(self) -> None:
        self.calls = 0

    def generate_json(
        self, *, prompt: str, model: str, temperature: float, **_: object
    ):
        self.calls += 1
        raise ConnectionError("provider unavailable")


class FailAfterFirstSectionProvider(TextGenerationProvider):
    def __init__(self) -> None:
        self.delegate = ScenarioBodyMockTextGenerationProvider()
        self.calls = 0

    def generate_json(
        self, *, prompt: str, model: str, temperature: float, **_: object
    ):
        self.calls += 1
        if self.calls > 1:
            raise ConnectionError("second section unavailable")
        return self.delegate.generate_json(
            prompt=prompt,
            model=model,
            temperature=temperature,
        )


class SchemaInvalidOnceProvider(TextGenerationProvider):
    def __init__(self) -> None:
        self.delegate = ScenarioBodyMockTextGenerationProvider()
        self.prompts: list[str] = []

    def generate_json(
        self, *, prompt: str, model: str, temperature: float, **_: object
    ):
        self.prompts.append(prompt)
        response = self.delegate.generate_json(
            prompt=prompt,
            model=model,
            temperature=temperature,
        )
        if len(self.prompts) == 1:
            del response.data["scenario_sections"][0]["narrative_blocks"]
        return response


class TimeoutOnceProvider(TextGenerationProvider):
    def __init__(self) -> None:
        self.delegate = ScenarioBodyMockTextGenerationProvider()
        self.prompts: list[str] = []

    def generate_json(
        self, *, prompt: str, model: str, temperature: float, **_: object
    ):
        self.prompts.append(prompt)
        if len(self.prompts) == 1:
            raise TimeoutError("request timed out")
        return self.delegate.generate_json(
            prompt=prompt,
            model=model,
            temperature=temperature,
        )


class UnknownSpeakerProvider(TextGenerationProvider):
    def __init__(self) -> None:
        self.delegate = ScenarioBodyMockTextGenerationProvider()

    def generate_json(
        self, *, prompt: str, model: str, temperature: float, **_: object
    ):
        response = self.delegate.generate_json(
            prompt=prompt,
            model=model,
            temperature=temperature,
        )
        response.data["scenario_sections"][0]["narrative_blocks"][1][
            "speaker_id"
        ] = "undefined-character"
        return response


class FakeResponsesClient:
    def __init__(self, output_text: str) -> None:
        self.output_text = output_text
        self.calls = []

    def create(self, **kwargs):
        self.calls.append(kwargs)
        return SimpleNamespace(
            id="resp-test",
            output_text=self.output_text,
            usage=SimpleNamespace(input_tokens=21, output_tokens=34),
        )


class FakeOpenAIClient:
    def __init__(self, output_text: str) -> None:
        self.responses = FakeResponsesClient(output_text)
        self.timeouts: list[float] = []

    def with_options(self, *, timeout: float):
        self.timeouts.append(timeout)
        return self


class UnderLengthOnceProvider(TextGenerationProvider):
    def __init__(self) -> None:
        self.delegate = ScenarioBodyMockTextGenerationProvider()
        self.calls = 0
        self.prompts: list[str] = []
        self.initial_state_updates = None

    def generate_json(
        self, *, prompt: str, model: str, temperature: float, **_: object
    ):
        self.calls += 1
        self.prompts.append(prompt)
        response = self.delegate.generate_json(
            prompt=prompt,
            model=model,
            temperature=temperature,
        )
        if self.calls == 1:
            self.initial_state_updates = deepcopy(
                response.data["scenario_sections"][0]["state_updates"]
            )
            for block in response.data["scenario_sections"][0]["narrative_blocks"]:
                block["text"] = "too short"
        else:
            response.data["scenario_sections"][0]["state_updates"][
                "state_change_evidence"
            ] = []
        return response


class InvalidStateEvidenceOnceProvider(TextGenerationProvider):
    def __init__(self) -> None:
        self.delegate = ScenarioBodyMockTextGenerationProvider()
        self.calls = 0
        self.prompts: list[str] = []

    def generate_json(
        self, *, prompt: str, model: str, temperature: float, **_: object
    ):
        self.calls += 1
        self.prompts.append(prompt)
        response = self.delegate.generate_json(
            prompt=prompt,
            model=model,
            temperature=temperature,
        )
        if self.calls == 1:
            evidence = response.data["scenario_sections"][0][
                "state_updates"
            ]["state_change_evidence"][0]
            evidence["evidence_event_ids"] = ["phase-9-beat-9"]
            evidence["effective_event_id"] = "phase-9-beat-9"
        return response


class MissingUnresolvedThreadOnceProvider(TextGenerationProvider):
    def __init__(self) -> None:
        self.delegate = ScenarioBodyMockTextGenerationProvider()
        self.calls = 0
        self.prompts: list[str] = []

    def generate_json(
        self, *, prompt: str, model: str, temperature: float, **_: object
    ):
        self.calls += 1
        self.prompts.append(prompt)
        response = self.delegate.generate_json(
            prompt=prompt,
            model=model,
            temperature=temperature,
        )
        if self.calls == 1:
            response.data["scenario_sections"][0]["state_updates"][
                "unresolved_plot_threads"
            ] = []
        return response


class TooFewDialogueBlocksOnceProvider(TextGenerationProvider):
    def __init__(self) -> None:
        self.delegate = ScenarioBodyMockTextGenerationProvider()
        self.calls = 0
        self.prompts: list[str] = []

    def generate_json(
        self, *, prompt: str, model: str, temperature: float, **_: object
    ):
        self.calls += 1
        self.prompts.append(prompt)
        response = self.delegate.generate_json(
            prompt=prompt,
            model=model,
            temperature=temperature,
        )
        if self.calls == 1:
            section = response.data["scenario_sections"][0]
            dialogue_seen = 0
            retained = []
            for block in section["narrative_blocks"]:
                if block["type"] == "dialogue":
                    dialogue_seen += 1
                    if dialogue_seen > 5:
                        continue
                retained.append(block)
            section["narrative_blocks"] = retained
        return response


class DialogueRatioOnceProvider(TextGenerationProvider):
    def __init__(self) -> None:
        self.delegate = ScenarioBodyMockTextGenerationProvider()
        self.calls = 0
        self.prompts: list[str] = []

    def generate_json(
        self, *, prompt: str, model: str, temperature: float, **_: object
    ):
        self.calls += 1
        self.prompts.append(prompt)
        response = self.delegate.generate_json(
            prompt=prompt,
            model=model,
            temperature=temperature,
        )
        if self.calls == 1:
            for block in response.data["scenario_sections"][0][
                "narrative_blocks"
            ]:
                if block["type"] == "dialogue":
                    block["text"] = "短い応答。"
        return response


def test_mock_provider_returns_queued_json_and_records_request() -> None:
    source = {"scenario_sections": [{"chapter_no": 1}]}
    provider = MockTextGenerationProvider([source])

    response = provider.generate_json(
        prompt="generate section",
        model="test-model",
        temperature=0.2,
    )

    assert response == GenerationResponse(data=source, model="test-model")
    assert provider.requests[0].prompt == "generate section"
    assert provider.requests[0].model == "test-model"
    assert provider.requests[0].temperature == 0.2

    response.data["scenario_sections"].append({"chapter_no": 2})
    assert source == {"scenario_sections": [{"chapter_no": 1}]}


def test_mock_provider_preserves_response_metadata() -> None:
    provider = MockTextGenerationProvider(
        [
            GenerationResponse(
                data={"ok": True},
                model="returned-model",
                input_tokens=12,
                output_tokens=34,
                provider_metadata={"request_id": "mock-1"},
            )
        ]
    )

    response = provider.generate_json(prompt="p", model="requested-model", temperature=0.7)

    assert response.model == "returned-model"
    assert response.input_tokens == 12
    assert response.output_tokens == 34
    assert response.provider_metadata == {"request_id": "mock-1"}


def test_mock_provider_fails_when_queue_is_empty() -> None:
    provider = MockTextGenerationProvider()

    with pytest.raises(RuntimeError, match="response queue is empty"):
        provider.generate_json(prompt="p", model="m", temperature=0.2)


def test_provider_factory_exposes_mock_and_rejects_unknown_provider() -> None:
    assert isinstance(create_text_generation_provider("mock"), TextGenerationProvider)

    with pytest.raises(ValueError, match="Unsupported text generation provider"):
        create_text_generation_provider("unknown")


def test_api_key_is_read_from_named_environment_variable(monkeypatch) -> None:
    monkeypatch.setenv("SCENARIO_TEST_API_KEY", "secret-value")

    assert resolve_api_key("SCENARIO_TEST_API_KEY") == "secret-value"


def test_missing_api_key_fails_without_exposing_a_secret(monkeypatch) -> None:
    monkeypatch.delenv("SCENARIO_MISSING_API_KEY", raising=False)

    with pytest.raises(RuntimeError, match="SCENARIO_MISSING_API_KEY"):
        resolve_api_key("SCENARIO_MISSING_API_KEY")


def test_scenario_sections_are_generated_and_checkpointed_individually(make_context) -> None:
    context, trace = make_context()
    provider = context.text_generation_provider

    output = StepExecutionEngine(build_minimal_steps()).run(context)

    assert len(output["scenario_sections"]) == 1
    assert len(provider.requests) == 1
    checkpoints = list((Path(context.artifacts_dir) / "sections").glob("*.json"))
    assert len(checkpoints) == 1
    assert sum(
        event.get("event") == "section_generated" for event in trace.events
    ) == 1


def test_section_is_generated_as_subsections_and_merged(make_context) -> None:
    context, trace = make_context()
    context.config.scenario_body_generation.subsections_per_section = 3
    provider = context.text_generation_provider

    output = StepExecutionEngine(build_minimal_steps()).run(context)

    assert len(output["scenario_sections"]) == 1
    assert len(provider.requests) == 3
    outline_subsections = output["scenario_outline"]["chapters"][0]["sections"][0][
        "subsections"
    ]
    subsection_event_ids = [
        item["key_events"][0]["event_id"] for item in outline_subsections
    ]
    assert len(subsection_event_ids) == len(set(subsection_event_ids)) == 3
    assert all(item["state_change"] in item["key_events"] for item in outline_subsections)
    assert all(item["must_not_repeat"] for item in outline_subsections)
    checkpoints = list(
        (Path(context.artifacts_dir) / "sections").glob("*-subsection-*.json")
    )
    assert len(checkpoints) == 3
    checkpoint_states = [
        json.loads(path.read_text(encoding="utf-8"))["state_after"]
        for path in sorted(checkpoints)
    ]
    assert [state["current_subsection"] for state in checkpoint_states] == [1, 2, 3]
    blocks = output["scenario_sections"][0]["narrative_blocks"]
    assert len({block["block_id"] for block in blocks}) == len(blocks)
    assert sum(
        event.get("event") == "subsection_generated" for event in trace.events
    ) == 3


def test_section_retry_reuses_completed_checkpoint(make_context) -> None:
    context, trace = make_context()
    context.shared_data["input"]["scenario_idea"]["target_length"] = {
        "chapter_count": 1,
        "sections_per_chapter": 2,
    }
    provider = FailSecondSectionProvider()
    context.text_generation_provider = provider

    output = StepExecutionEngine(build_minimal_steps()).run(context)

    assert len(output["scenario_sections"]) == 2
    assert provider.calls == 3
    integrated_artifact = (
        Path(context.artifacts_dir) / "step-04-generate-sections.json"
    )
    integrated = json.loads(integrated_artifact.read_text(encoding="utf-8"))
    assert len(integrated["scenario_sections"]) == 2
    assert any(
        event.get("event") == "section_checkpoint_loaded"
        and event.get("section_no") == 1
        for event in trace.events
    )


def test_openai_provider_uses_responses_api_and_parses_json() -> None:
    responses = FakeResponsesClient('{"scenario_sections": []}')
    client = SimpleNamespace(responses=responses)
    provider = OpenAITextGenerationProvider(
        api_key="not-used-by-fake",
        timeout_seconds=30,
        client=client,
    )

    result = provider.generate_json(
        prompt="generate",
        model="gpt-test",
        temperature=0.2,
    )

    assert result.data == {"scenario_sections": []}
    assert result.input_tokens == 21
    assert result.output_tokens == 34
    assert result.provider_metadata["response_id"] == "resp-test"
    assert len(responses.calls) == 1
    assert responses.calls[0]["model"] == "gpt-test"
    assert responses.calls[0]["input"] == "generate"
    assert responses.calls[0]["temperature"] == 0.2
    assert responses.calls[0]["text"]["format"]["type"] == "json_schema"
    assert responses.calls[0]["text"]["format"]["strict"] is True
    response_schema = responses.calls[0]["text"]["format"]["schema"]
    section_schema = response_schema["properties"]["scenario_sections"]["items"]
    assert "state_updates" in section_schema["required"]
    assert set(section_schema["properties"]["state_updates"]["required"]) == {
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
    }
    assert set(section_schema["properties"]["state_updates"]["required"]) == set(
        section_schema["properties"]["state_updates"]["properties"]
    )


def test_openai_provider_disables_sdk_retry_layer(monkeypatch) -> None:
    captured: dict[str, object] = {}

    class FakeOpenAI:
        def __init__(self, **kwargs):
            captured.update(kwargs)

    monkeypatch.setitem(
        sys.modules,
        "openai",
        SimpleNamespace(OpenAI=FakeOpenAI),
    )

    OpenAITextGenerationProvider(
        api_key="test-key",
        timeout_seconds=30,
    )

    assert captured["max_retries"] == 0


def test_openai_provider_accepts_step_specific_response_schema() -> None:
    responses = FakeResponsesClient('{"character_profiles": []}')
    provider = OpenAITextGenerationProvider(
        api_key="not-used-by-fake",
        timeout_seconds=30,
        client=SimpleNamespace(responses=responses),
    )
    schema = {
        "type": "object",
        "required": ["character_profiles"],
        "additionalProperties": False,
        "properties": {"character_profiles": {"type": "array"}},
    }

    provider.generate_json(
        prompt="generate profiles",
        model="gpt-test",
        temperature=0.2,
        response_schema=schema,
        response_name="character_profile_generation",
    )

    response_format = responses.calls[0]["text"]["format"]
    assert response_format["name"] == "character_profile_generation"
    assert response_format["schema"] == schema


def test_openai_provider_applies_request_specific_timeout() -> None:
    client = FakeOpenAIClient('{"scenario_sections": []}')
    provider = OpenAITextGenerationProvider(
        api_key="not-used-by-fake",
        timeout_seconds=30,
        client=client,
    )

    provider.generate_json(
        prompt="generate",
        model="gpt-test",
        temperature=0.2,
        timeout_seconds=600,
    )

    assert client.timeouts == [600]
    assert len(client.responses.calls) == 1


def test_openai_provider_omits_temperature_for_gpt_5_6() -> None:
    responses = FakeResponsesClient('{"scenario_sections": []}')
    provider = OpenAITextGenerationProvider(
        api_key="not-used-by-fake",
        timeout_seconds=30,
        client=SimpleNamespace(responses=responses),
    )

    provider.generate_json(
        prompt="generate",
        model="gpt-5.6-luna",
        temperature=0.2,
    )

    assert "temperature" not in responses.calls[0]


def test_openai_provider_rejects_non_json_output() -> None:
    provider = OpenAITextGenerationProvider(
        api_key="not-used-by-fake",
        timeout_seconds=30,
        client=SimpleNamespace(responses=FakeResponsesClient("not-json")),
    )

    with pytest.raises(LLMResponseFormatError, match="JSON object"):
        provider.generate_json(prompt="p", model="m", temperature=0.2)


@pytest.mark.parametrize(
    "raw_response",
    [
        '```json\n{"scenario_sections": []}\n```',
        'Here is the result: {"scenario_sections": []}',
        '{"scenario_sections": []}\nGeneration complete.',
    ],
)
def test_llm_json_parser_rejects_fences_and_explanatory_text(
    raw_response: str,
) -> None:
    with pytest.raises(LLMResponseFormatError):
        parse_llm_json_object(raw_response)


def test_llm_json_parser_accepts_whitespace_around_one_object() -> None:
    assert extract_llm_json_text(' \n {"scenario_sections": []}\t') == (
        '{"scenario_sections": []}'
    )
    assert parse_llm_json_object(' \n {"scenario_sections": []}\t') == {
        "scenario_sections": []
    }


def test_llm_json_parser_rejects_duplicate_keys() -> None:
    with pytest.raises(LLMResponseFormatError, match="duplicate key"):
        parse_llm_json_object('{"scenario_sections": [], "scenario_sections": []}')


def test_invalid_llm_response_format_enters_retry_before_save(make_context) -> None:
    context, trace = make_context()
    provider = InvalidFormatOnceProvider()
    context.text_generation_provider = provider

    output = StepExecutionEngine(build_minimal_steps()).run(context)

    assert len(output["scenario_sections"]) == 1
    assert provider.calls == 2
    assert any(
        event.get("event") == "step_retry_scheduled"
        and event.get("retry_phase") == "prompt_revision"
        and "Markdown code fences" in event.get("previous_failure_reason", "")
        for event in trace.events
    )
    checkpoint = Path(context.artifacts_dir) / "sections" / "chapter-001-section-001.json"
    assert checkpoint.exists()


def test_schema_violation_goes_directly_to_prompt_revision(make_context) -> None:
    context, trace = make_context()
    provider = SchemaInvalidOnceProvider()
    context.text_generation_provider = provider

    output = StepExecutionEngine(build_minimal_steps()).run(context)

    assert len(output["scenario_sections"]) == 1
    assert len(provider.prompts) == 2
    assert "PROMPT REVISION" not in provider.prompts[0]
    assert "PROMPT REVISION" in provider.prompts[1]
    scheduled = [
        event["retry_phase"]
        for event in trace.events
        if event.get("step") == "step-04-generate-sections"
        and event.get("event") == "step_retry_scheduled"
    ]
    assert scheduled == ["prompt_revision"]


def test_api_timeout_uses_short_retry_with_identical_prompt(make_context) -> None:
    context, trace = make_context()
    provider = TimeoutOnceProvider()
    context.text_generation_provider = provider

    output = StepExecutionEngine(build_minimal_steps()).run(context)

    assert len(output["scenario_sections"]) == 1
    assert len(provider.prompts) == 2
    assert provider.prompts[0] == provider.prompts[1]
    scheduled = [
        event["retry_phase"]
        for event in trace.events
        if event.get("step") == "step-04-generate-sections"
        and event.get("event") == "step_retry_scheduled"
    ]
    assert scheduled == ["short_retry"]


def test_unknown_speaker_id_is_rejected(make_context) -> None:
    context, trace = make_context()
    context.config.retry_strategy.short_retries = 0
    context.config.retry_strategy.prompt_revision_retries = 0
    context.config.retry_strategy.fallback_enabled = False
    context.text_generation_provider = UnknownSpeakerProvider()

    with pytest.raises(RuntimeError, match="Step failed: step-04-generate-sections"):
        StepExecutionEngine(build_minimal_steps()).run(context)

    failures = [
        event
        for event in trace.events
        if event.get("step") == "step-04-generate-sections"
        and event.get("event") == "step_failed"
    ]
    assert len(failures) == 1
    assert "unknown speaker 'undefined-character'" in failures[0]["failure_reason"]


def test_under_length_section_is_supplemented_before_checkpoint_is_saved(
    make_context,
) -> None:
    context, trace = make_context()
    provider = UnderLengthOnceProvider()
    context.text_generation_provider = provider

    output = StepExecutionEngine(build_minimal_steps()).run(context)

    assert len(output["scenario_sections"]) == 1
    assert provider.calls == 2
    assert "SUPPLEMENTAL EXPANSION PHASE" in provider.prompts[1]
    assert "PREVIOUS GENERATED JSON" in provider.prompts[1]
    body_config = context.config.scenario_body_generation
    assert f"remain within {body_config.min_characters}-{body_config.max_characters}" in (
        provider.prompts[1]
    )
    assert sum(
        event.get("event") == "subsection_supplement_succeeded"
        for event in trace.events
    ) == 1
    assert output["scenario_sections"][0]["state_updates"] == (
        provider.initial_state_updates
    )
    assert not any(
        event.get("event") == "step_retry_scheduled" for event in trace.events
    )
    assert sum(event.get("event") == "section_generated" for event in trace.events) == 1
    checkpoint = Path(context.artifacts_dir) / "sections" / "chapter-001-section-001.json"
    payload = json.loads(checkpoint.read_text(encoding="utf-8"))
    combined = "".join(block["text"] for block in payload["section"]["narrative_blocks"])
    assert sum(not character.isspace() for character in combined) >= body_config.min_characters


def test_state_evidence_error_skips_supplement_and_uses_prompt_revision(
    make_context,
) -> None:
    context, trace = make_context("nonlocal-evidence-retry")
    provider = InvalidStateEvidenceOnceProvider()
    context.text_generation_provider = provider

    output = StepExecutionEngine(build_minimal_steps()).run(context)

    assert len(output["scenario_sections"]) == 1
    assert provider.calls == 2
    assert "SUPPLEMENTAL EXPANSION PHASE" not in provider.prompts[0]
    assert "SUPPLEMENTAL EXPANSION PHASE" not in provider.prompts[1]
    assert "PROMPT REVISION" in provider.prompts[1]
    assert not any(
        event.get("event") == "subsection_supplement_started"
        for event in trace.events
    )
    assert any(
        event.get("event") == "step_retry_scheduled"
        and event.get("retry_phase") == "prompt_revision"
        and "uncompleted evidence events"
        in event.get("previous_failure_reason", "")
        for event in trace.events
    )


def test_unresolved_budget_error_skips_supplement_and_uses_prompt_revision(
    make_context,
) -> None:
    context, trace = make_context("nonlocal-unresolved-budget-retry")
    StepExecutionEngine(build_minimal_steps()[:2]).run(context)
    subsection = context.shared_data["scenario_outline"]["chapters"][0][
        "sections"
    ][0]["subsections"][0]
    subsection["planned_state_updates"]["opened_thread_ids"] = [
        "thread-required"
    ]
    subsection["structural_budget"] = {
        "target_characters": (
            context.config.scenario_body_generation.target_characters
        ),
        "beat_count": len(subsection["key_events"]),
        "scene_count": 1,
        "dialogue_ratio": 0.45,
        "narration_ratio": 0.55,
        "state_changes_required": 1,
        "major_decisions_required": 0,
        "unresolved_elements_required": 1,
    }
    provider = MissingUnresolvedThreadOnceProvider()
    context.text_generation_provider = provider

    output = StepExecutionEngine([GenerateSectionsStep()]).run(context)

    assert len(output["scenario_sections"]) == 1
    assert provider.calls == 2
    assert "SUPPLEMENTAL EXPANSION PHASE" not in provider.prompts[0]
    assert "SUPPLEMENTAL EXPANSION PHASE" not in provider.prompts[1]
    assert "PROMPT REVISION" in provider.prompts[1]
    assert not any(
        event.get("event") == "subsection_supplement_started"
        for event in trace.events
    )
    assert any(
        event.get("event") == "step_retry_scheduled"
        and event.get("retry_phase") == "prompt_revision"
        and "unresolved element count"
        in event.get("previous_failure_reason", "")
        for event in trace.events
    )


def test_dialogue_count_does_not_trigger_repair_or_outer_retry(make_context) -> None:
    context, trace = make_context()
    provider = TooFewDialogueBlocksOnceProvider()
    context.text_generation_provider = provider

    output = StepExecutionEngine(build_minimal_steps()).run(context)

    assert len(output["scenario_sections"]) == 1
    assert provider.calls == 1
    assert sum(
        event.get("event") == "subsection_supplement_succeeded"
        for event in trace.events
    ) == 0
    assert not any(
        event.get("event") == "step_retry_scheduled" for event in trace.events
    )


def test_invalid_existing_checkpoint_is_regenerated(make_context) -> None:
    context, _ = make_context()
    engine = StepExecutionEngine(build_minimal_steps())
    engine.run(context)
    checkpoint = Path(context.artifacts_dir) / "sections" / "chapter-001-section-001.json"
    payload = json.loads(checkpoint.read_text(encoding="utf-8"))
    for block in payload["section"]["narrative_blocks"]:
        block["text"] = "invalid checkpoint"
    checkpoint.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    provider = ScenarioBodyMockTextGenerationProvider()
    context.text_generation_provider = provider

    output = engine.run(
        context,
        options=ExecutionOptions(from_step="step-04-generate-sections"),
    )

    assert len(output["scenario_sections"]) == 1
    assert len(provider.requests) == 1


def _checkpoint_target(context) -> tuple[dict, dict]:
    chapter = context.shared_data["scenario_outline"]["chapters"][0]
    section = chapter["sections"][0]
    subsection = section["subsections"][0]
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
        "participating_characters": section["participating_characters"],
        "participant_presence": section["participant_presence"],
        "subsections": [subsection],
    }
    return chapter, target_section


def _load_test_checkpoint(
    context,
    *,
    checkpoint: Path,
    prompt_hash: str,
    previous_state: dict,
):
    chapter, target_section = _checkpoint_target(context)
    body_config = context.config.scenario_body_generation
    return GenerateSectionsStep()._load_checkpoint(
        checkpoint,
        prompt_hash,
        StepSchemaValidator(),
        chapter,
        target_section,
        ScenarioBodyQualityChecker(),
        {
            profile["character_id"]
            for profile in context.shared_data["character_profiles"]
        },
        body_config.min_characters,
        body_config.max_characters,
        body_config.require_event_mentions,
        previous_state,
        False,
    )


def test_completed_event_replay_in_checkpoint_is_rejected_before_reuse(
    make_context,
) -> None:
    context, _ = make_context("completed-event-checkpoint")
    StepExecutionEngine(build_minimal_steps()).run(context)
    checkpoint = (
        Path(context.artifacts_dir)
        / "sections"
        / "chapter-001-section-001.json"
    )
    payload = json.loads(checkpoint.read_text(encoding="utf-8"))
    previous_state = deepcopy(payload["state_after"])
    chapter, target_section = _checkpoint_target(context)
    payload["state_after"] = advance_scenario_state(
        previous_state,
        chapter_no=chapter["chapter_no"],
        subsection_no=1,
        outline_section=target_section,
        generated_section=payload["section"],
    )
    checkpoint.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )

    loaded = _load_test_checkpoint(
        context,
        checkpoint=checkpoint,
        prompt_hash=payload["prompt_hash"],
        previous_state=previous_state,
    )

    assert loaded is None


def test_forbidden_restatement_in_checkpoint_is_rejected_before_reuse(
    make_context,
) -> None:
    context, _ = make_context("forbidden-restatement-checkpoint")
    StepExecutionEngine(build_minimal_steps()).run(context)
    checkpoint = (
        Path(context.artifacts_dir)
        / "sections"
        / "chapter-001-section-001.json"
    )
    payload = json.loads(checkpoint.read_text(encoding="utf-8"))
    forbidden_conclusion = "closed conclusion must stay implicit"
    payload["section"]["narrative_blocks"][0]["text"] += (
        f" {forbidden_conclusion}"
    )
    valid_character_ids = {
        profile["character_id"]
        for profile in context.shared_data["character_profiles"]
    }
    previous_state = create_initial_scenario_state(valid_character_ids)
    previous_state["explanation_ledger"]["forbidden_restatements"] = [
        forbidden_conclusion
    ]
    chapter, target_section = _checkpoint_target(context)
    payload["state_after"] = advance_scenario_state(
        previous_state,
        chapter_no=chapter["chapter_no"],
        subsection_no=1,
        outline_section=target_section,
        generated_section=payload["section"],
    )
    checkpoint.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )

    loaded = _load_test_checkpoint(
        context,
        checkpoint=checkpoint,
        prompt_hash=payload["prompt_hash"],
        previous_state=previous_state,
    )

    assert loaded is None


def test_rejected_section_artifact_is_replaced_atomically(
    make_context,
) -> None:
    context, _ = make_context("atomic-rejected-section")
    checkpoint = (
        Path(context.artifacts_dir)
        / "sections"
        / "chapter-001-section-001.json"
    )
    rejected = checkpoint.with_name(
        "chapter-001-section-001.rejected.json"
    )
    rejected.parent.mkdir(parents=True, exist_ok=True)
    rejected.write_text('{"old": true}', encoding="utf-8")

    GenerateSectionsStep()._write_rejected(
        checkpoint,
        {"narrative_blocks": [{"text": "rejected body"}]},
        ValueError("planned rejection"),
        context.config.scenario_body_generation,
    )

    payload = json.loads(rejected.read_text(encoding="utf-8"))
    assert payload["failure_reason"] == "planned rejection"
    assert payload["section"]["narrative_blocks"][0]["text"] == (
        "rejected body"
    )
    assert not rejected.with_suffix(".tmp").exists()


def test_interaction_invalid_checkpoint_is_rejected_before_reuse(
    make_context,
    monkeypatch,
) -> None:
    context, _ = make_context()
    engine = StepExecutionEngine(build_minimal_steps())
    engine.run(context)
    checkpoint = (
        Path(context.artifacts_dir)
        / "sections"
        / "chapter-001-section-001.json"
    )
    payload = json.loads(checkpoint.read_text(encoding="utf-8"))
    payload["section"]["narrative_blocks"][0]["text"] += (
        " stale-interaction-checkpoint"
    )
    checkpoint.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    original_validator = (
        steps_module.validate_body_interaction_realization
    )

    def reject_stale_interaction(*, outline_section, generated_section):
        if any(
            "stale-interaction-checkpoint" in block["text"]
            for block in generated_section["narrative_blocks"]
        ):
            raise ValueError("stale interaction checkpoint")
        return original_validator(
            outline_section=outline_section,
            generated_section=generated_section,
        )

    monkeypatch.setattr(
        steps_module,
        "validate_body_interaction_realization",
        reject_stale_interaction,
    )
    provider = ScenarioBodyMockTextGenerationProvider()
    context.text_generation_provider = provider

    output = engine.run(
        context,
        options=ExecutionOptions(
            from_step="step-04-generate-sections"
        ),
    )

    assert len(output["scenario_sections"]) == 1
    assert len(provider.requests) == 1
    assert all(
        "stale-interaction-checkpoint" not in block["text"]
        for block in output["scenario_sections"][0]["narrative_blocks"]
    )


def test_section_fallback_fails_without_saving_synthetic_content(make_context) -> None:
    context, trace = make_context()
    context.config.retry_strategy.short_retries = 0
    context.config.retry_strategy.prompt_revision_retries = 0
    context.config.retry_strategy.fallback_enabled = True
    provider = AlwaysFailProvider()
    context.text_generation_provider = provider

    with pytest.raises(RuntimeError, match="Step failed: step-04-generate-sections"):
        StepExecutionEngine(build_minimal_steps()).run(context)

    assert provider.calls == 1
    assert not (Path(context.artifacts_dir) / "step-04-generate-sections.json").exists()
    assert not (Path(context.artifacts_dir) / "sections").exists()
    assert any(
        event.get("retry_phase") == "fallback"
        and "no synthetic fallback content was saved" in event.get("failure_reason", "")
        for event in trace.events
        if event.get("event") == "step_failed"
    )
    fallback_failures = [
        event
        for event in trace.events
        if event.get("event") == "step_failed"
        and event.get("retry_phase") == "fallback"
    ]
    assert len(fallback_failures) == 1


def test_section_fallback_runs_real_generation_for_local_ratio_failure(
    make_context,
) -> None:
    context, trace = make_context("local-ratio-fallback")
    StepExecutionEngine(build_minimal_steps()[:2]).run(context)
    subsection = context.shared_data["scenario_outline"]["chapters"][0][
        "sections"
    ][0]["subsections"][0]
    subsection["structural_budget"] = {
        "target_characters": (
            context.config.scenario_body_generation.target_characters
        ),
        "beat_count": len(subsection["key_events"]),
        "scene_count": 1,
        "dialogue_ratio": 0.55,
        "narration_ratio": 0.45,
        "state_changes_required": 1,
        "major_decisions_required": 0,
        "unresolved_elements_required": 0,
    }
    provider = DialogueRatioOnceProvider()
    context.text_generation_provider = provider

    result = GenerateSectionsStep().run_fallback(
        context,
        (
            "Consistency check failed (2 issue(s)): chapter 1 section 1 "
            "dialogue ratio must be within 0.15 of 0.55, got 0.39; "
            "chapter 1 section 1 narration ratio must be within 0.15 of "
            "0.45, got 0.61"
        ),
    )

    assert len(result.output["scenario_sections"]) == 1
    assert provider.calls == 2
    assert "PROMPT REVISION" in provider.prompts[0]
    supplement_prompt = provider.prompts[1]
    assert "SUPPLEMENTAL EXPANSION PHASE" in supplement_prompt
    assert "dialogue character share, not dialogue block count" in (
        supplement_prompt
    )
    assert "Do not force extra conversational turns" in supplement_prompt
    assert any(
        event.get("event") == "subsection_supplement_succeeded"
        for event in trace.events
    )
    assert not GenerateSectionsStep._failure_reason_is_locally_repairable(
        (
            "Consistency check failed (2 issue(s)): chapter 1 section 1 "
            "body length must be 850-1600 non-whitespace characters, got 818; "
            "chapter 1 section 1 state changes lack event evidence"
        )
    )


def test_all_outline_sections_are_generated_in_outline_order(make_context) -> None:
    context, _ = make_context()
    context.shared_data["input"]["scenario_idea"]["target_length"] = {
        "chapter_count": 2,
        "sections_per_chapter": 2,
    }

    output = StepExecutionEngine(build_minimal_steps()).run(context)

    expected = [
        (chapter["chapter_no"], section["section_no"], section["section_title"])
        for chapter in output["scenario_outline"]["chapters"]
        for section in chapter["sections"]
    ]
    actual = [
        (section["chapter_no"], section["section_no"], section["section_title"])
        for section in output["scenario_sections"]
    ]
    assert len(actual) == 4
    assert actual == expected


def test_failed_run_keeps_completed_section_and_resume_only_generates_missing_one(
    make_context,
) -> None:
    context, trace = make_context()
    context.shared_data["input"]["scenario_idea"]["target_length"] = {
        "chapter_count": 1,
        "sections_per_chapter": 2,
    }
    failing_provider = FailAfterFirstSectionProvider()
    context.text_generation_provider = failing_provider
    engine = StepExecutionEngine(build_minimal_steps())

    with pytest.raises(RuntimeError, match="Step failed: step-04-generate-sections"):
        engine.run(context)

    checkpoint_dir = Path(context.artifacts_dir) / "sections"
    assert (checkpoint_dir / "chapter-001-section-001.json").exists()
    assert not (checkpoint_dir / "chapter-001-section-002.json").exists()
    integrated_artifact = (
        Path(context.artifacts_dir) / "step-04-generate-sections.json"
    )
    assert not integrated_artifact.exists()

    resumed_provider = ScenarioBodyMockTextGenerationProvider()
    context.text_generation_provider = resumed_provider
    output = engine.run(
        context,
        options=ExecutionOptions(from_step="step-04-generate-sections"),
    )

    assert len(output["scenario_sections"]) == 2
    assert len(resumed_provider.requests) == 1
    assert integrated_artifact.exists()
    assert any(
        event.get("event") == "section_checkpoint_loaded"
        and event.get("section_no") == 1
        for event in trace.events
    )
def test_section_generation_restores_plan_owned_structure_contract() -> None:
    generated = {
        "structure_metrics": {
            "scene_count": 99,
            "state_change_count": 99,
            "major_decision_count": 99,
        },
        "state_updates": {
            "completed_event_ids": ["invented-event"],
        },
    }
    target = {
        "key_events": [
            {"event_id": "phase-1-beat-1"},
            {"event_id": "phase-1-beat-2"},
        ]
    }
    subsection = {
        "structural_budget": {
            "scene_count": 2,
            "state_changes_required": 1,
            "major_decisions_required": 1,
        }
    }

    GenerateSectionsStep._restore_generated_structure_contract(
        generated,
        target_section=target,
        subsection=subsection,
    )

    assert generated["state_updates"]["completed_event_ids"] == [
        "phase-1-beat-1",
        "phase-1-beat-2",
    ]
    assert generated["structure_metrics"] == {
        "scene_count": 2,
        "state_change_count": 1,
        "major_decision_count": 1,
    }
