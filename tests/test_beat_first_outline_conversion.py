from __future__ import annotations

from copy import deepcopy
import json
from pathlib import Path

import pytest
from jsonschema import Draft202012Validator
from referencing import Registry, Resource

from pipeline.beat_first_outline_conversion import (
    BeatFirstOutlineConversionError,
    convert_beat_first_outline,
)
from pipeline.consistency import PipelineConsistencyChecker
from pipeline.outline_interaction_validation import (
    validate_outline_psychological_focus,
)
from pipeline.scene_interaction_validation import (
    validate_scene_interaction_guidance,
)
from pipeline.story_scene_validation import validate_story_scenes


ROOT = Path(__file__).resolve().parent.parent
EXAMPLES = ROOT / "examples" / "beat-first"
SCHEMAS = ROOT / "schemas"


def _load(name: str):
    return json.loads((EXAMPLES / name).read_text(encoding="utf-8"))


def _validator(name: str) -> Draft202012Validator:
    registry = Registry()
    for path in SCHEMAS.glob("*.schema.json"):
        contents = json.loads(path.read_text(encoding="utf-8"))
        resource = Resource.from_contents(contents)
        registry = registry.with_resource(path.as_uri(), resource)
        if schema_id := contents.get("$id"):
            registry = registry.with_resource(schema_id, resource)
    schema = json.loads((SCHEMAS / name).read_text(encoding="utf-8"))
    return Draft202012Validator(schema, registry=registry)


def _convert():
    return convert_beat_first_outline(
        requirements=_load("story-requirements.json"),
        beats=_load("story-beats.reviewed.json"),
        plot=_load("story-plot.reviewed.json"),
        design=_load("story-design.json"),
        dynamics=_load("character-interaction-dynamics.json"),
        scenes=_load("story-scenes.reviewed.json"),
        chapters=_load("story-chapters.reviewed.json"),
    )


def test_conversion_produces_valid_legacy_outline_and_traceability() -> None:
    outline, traceability = _convert()

    _validator("scenario-outline.schema.json").validate(outline)
    _validator("scenario-outline-traceability.schema.json").validate(traceability)
    assert len(outline["chapters"]) == 4
    assert sum(len(item["sections"]) for item in outline["chapters"]) == 9
    assert sum(
        len(section["key_events"])
        for chapter in outline["chapters"]
        for section in chapter["sections"]
    ) == 10


def test_conversion_uses_one_scene_per_section_and_one_beat_per_subsection() -> None:
    outline, traceability = _convert()

    first_chapter = outline["chapters"][0]
    first_trace = traceability["chapters"][0]
    assert first_chapter["sections"][1]["section_title"] == "安全な融資の消失"
    assert len(first_chapter["sections"][1]["subsections"]) == 2
    assert first_trace["sections"][1]["scene_id"] == "scene-bank-offer"
    first_subsection = first_chapter["sections"][1]["subsections"][0]
    assert first_subsection["structural_budget"] == {
        "target_characters": 1200,
        "beat_count": 1,
        "scene_count": 1,
        "dialogue_ratio": 0.55,
        "narration_ratio": 0.45,
        "state_changes_required": 1,
        "major_decisions_required": 0,
        "unresolved_elements_required": 1,
    }
    assert {
        state["character_id"] for state in first_subsection["character_states"]
    } == {"c-takase", "c-kamiya"}
    assert first_trace["sections"][1]["beat_event_mappings"] == [
        {
            "beat_id": "beat-unsecured-loan-refused",
            "scene_functions": ["execution"],
            "event_id": "phase-2-beat-1",
        },
        {
            "beat_id": "beat-collateral-offer",
            "scene_functions": ["execution"],
            "event_id": "phase-2-beat-2",
        },
    ]


def test_conversion_localizes_scene_interaction_into_matching_subsection() -> None:
    outline, _traceability = _convert()
    subsections = [
        subsection
        for chapter in outline["chapters"]
        for section in chapter["sections"]
        for subsection in section["subsections"]
    ]
    active = [
        subsection["psychological_focus"]
        for subsection in subsections
        if subsection["psychological_focus"]["source_dynamic_ids"]
    ]

    by_dynamic_id = {
        focus["source_dynamic_ids"][0]: focus for focus in active
    }
    assert set(by_dynamic_id) == {
        "interaction-dynamic-bank-terms",
        "interaction-dynamic-founders-collateral",
        "interaction-dynamic-failure-silence",
        "interaction-dynamic-founders-repair",
    }
    assert by_dynamic_id[
        "interaction-dynamic-founders-collateral"
    ]["active_character_ids"] == ["c-takase", "c-mizuno"]
    assert by_dynamic_id[
        "interaction-dynamic-founders-collateral"
    ]["expression_channel"] == "mixed"
    assert by_dynamic_id[
        "interaction-dynamic-failure-silence"
    ]["expression_channel"] == "nonverbal"
    assert by_dynamic_id[
        "interaction-dynamic-failure-silence"
    ]["conversation_onset"] is None
    assert by_dynamic_id[
        "interaction-dynamic-founders-repair"
    ]["conversation_onset"] is not None


def test_multibeat_practical_exchange_places_onset_and_change_once() -> None:
    outline, _traceability = _convert()
    bank_section = outline["chapters"][0]["sections"][1]
    first_focus = bank_section["subsections"][0]["psychological_focus"]
    second_focus = bank_section["subsections"][1]["psychological_focus"]

    assert first_focus["expression_channel"] == "dialogue"
    assert first_focus["conversation_onset"] is not None
    assert first_focus["intended_change"] is None
    assert second_focus["conversation_onset"] is None
    assert second_focus["intended_change"] is not None


def test_multidynamic_multibeat_focus_uses_local_participants_and_completions() -> None:
    requirements = _load("story-requirements.json")
    beats = _load("story-beats.reviewed.json")
    plot = _load("story-plot.reviewed.json")
    design = _load("story-design.json")
    dynamics = _load("character-interaction-dynamics.json")
    scenes = _load("story-scenes.reviewed.json")
    chapters = _load("story-chapters.reviewed.json")

    scene = next(
        item
        for item in scenes["scenes"]
        if item["scene_id"] == "scene-bank-offer"
    )
    second_beat_id = scene["included_beat_ids"][-1]
    second_beat = next(
        item for item in beats["beats"] if item["beat_id"] == second_beat_id
    )
    second_beat["scene_functions"] = ["signal", "execution"]
    mizuno_state = deepcopy(second_beat["character_states"][1])
    mizuno_state["character_id"] = "c-mizuno"
    second_beat["participating_character_ids"] = [
        "c-takase",
        "c-mizuno",
    ]
    second_beat["character_states"] = [
        second_beat["character_states"][0],
        mizuno_state,
    ]
    scene["participating_character_ids"].append("c-mizuno")

    primary = next(
        item
        for item in dynamics["dynamics"]
        if item["interaction_dynamic_id"]
        == "interaction-dynamic-bank-terms"
    )
    primary["participant_character_ids"].append("c-mizuno")
    mizuno_psychology = deepcopy(primary["participant_psychologies"][1])
    mizuno_psychology["character_id"] = "c-mizuno"
    primary["participant_psychologies"].append(mizuno_psychology)

    remains_active = deepcopy(primary)
    remains_active["interaction_dynamic_id"] = (
        "interaction-dynamic-bank-ongoing"
    )
    dynamics["dynamics"].append(remains_active)
    scene["interaction_guidance"]["source_dynamic_ids"] = [
        primary["interaction_dynamic_id"],
        remains_active["interaction_dynamic_id"],
    ]
    scene["interaction_guidance"]["completed_dynamic_ids"] = [
        primary["interaction_dynamic_id"],
    ]
    followup_scene = deepcopy(scene)
    followup_scene["scene_id"] = "scene-bank-offer-ongoing-completion"
    followup_scene["scene_type"] = "relationship"
    followup_scene["included_beat_ids"] = [second_beat_id]
    followup_scene["beat_realizations"] = [
        realization
        for realization in followup_scene["beat_realizations"]
        if realization["beat_id"] == second_beat_id
    ]
    scene["beat_realizations"][-1]["scene_functions"] = ["signal"]
    followup_scene["beat_realizations"][0]["scene_functions"] = ["execution"]
    followup_scene["interaction_guidance"]["source_dynamic_ids"] = [
        remains_active["interaction_dynamic_id"]
    ]
    followup_scene["interaction_guidance"]["completed_dynamic_ids"] = [
        remains_active["interaction_dynamic_id"]
    ]
    followup_scene["interaction_guidance"]["intended_change"] = deepcopy(
        remains_active["intended_change"]
    )
    scene_index = scenes["scenes"].index(scene)
    scenes["scenes"].insert(scene_index + 1, followup_scene)
    chapter = next(
        chapter
        for chapter in chapters["chapters"]
        if scene["scene_id"] in chapter["included_scene_ids"]
    )
    chapter_scene_index = chapter["included_scene_ids"].index(
        scene["scene_id"]
    )
    chapter["included_scene_ids"].insert(
        chapter_scene_index + 1,
        followup_scene["scene_id"],
    )

    assert validate_scene_interaction_guidance(
        dynamics=dynamics,
        scenes=scenes,
        beats=beats,
        plot=plot,
    ) == ()
    assert validate_story_scenes(
        beats=beats,
        plot=plot,
        design=design,
        scenes=scenes,
    ) == ()

    outline, traceability = convert_beat_first_outline(
        requirements=requirements,
        beats=beats,
        plot=plot,
        design=design,
        dynamics=dynamics,
        scenes=scenes,
        chapters=chapters,
    )

    bank_trace = next(
        (chapter["chapter_no"], section["section_no"])
        for chapter in traceability["chapters"]
        for section in chapter["sections"]
        if section["scene_id"] == scene["scene_id"]
    )
    bank_section = outline["chapters"][bank_trace[0] - 1]["sections"][
        bank_trace[1] - 1
    ]
    first_focus = bank_section["subsections"][0]["psychological_focus"]
    second_focus = bank_section["subsections"][1]["psychological_focus"]

    assert first_focus["source_dynamic_ids"] == [
        "interaction-dynamic-bank-terms",
        "interaction-dynamic-bank-ongoing",
    ]
    assert first_focus["active_character_ids"] == [
        "c-takase",
        "c-kamiya",
    ]
    assert second_focus["source_dynamic_ids"] == [
        "interaction-dynamic-bank-terms",
        "interaction-dynamic-bank-ongoing",
    ]
    assert second_focus["active_character_ids"] == [
        "c-takase",
        "c-mizuno",
    ]
    assert {
        item["character_id"]
        for item in second_focus["protected_self_images"]
    } == {"c-takase", "c-mizuno"}
    assert first_focus["intended_change"] is None
    assert second_focus["intended_change"] is not None
    followup_trace = next(
        (chapter["chapter_no"], section["section_no"])
        for chapter in traceability["chapters"]
        for section in chapter["sections"]
        if section["scene_id"] == followup_scene["scene_id"]
    )
    followup_focus = outline["chapters"][followup_trace[0] - 1][
        "sections"
    ][followup_trace[1] - 1]["subsections"][0]["psychological_focus"]
    assert followup_focus["intended_change"] is not None
    assert (
        validate_outline_psychological_focus(
            dynamics=dynamics,
            scenes=scenes,
            outline=outline,
            traceability=traceability,
        )
        is None
    )


def test_nonverbal_focus_sets_a_narration_only_structural_budget() -> None:
    outline, _traceability = _convert()
    focus_subsection = next(
        subsection
        for chapter in outline["chapters"]
        for section in chapter["sections"]
        for subsection in section["subsections"]
        if subsection["psychological_focus"]["expression_channel"]
        == "nonverbal"
    )

    assert focus_subsection["structural_budget"]["dialogue_ratio"] == 0
    assert focus_subsection["structural_budget"]["narration_ratio"] == 1


def test_conversion_uses_empty_focus_outside_planned_interactions() -> None:
    outline, _traceability = _convert()
    first = outline["chapters"][0]["sections"][0]["subsections"][0][
        "psychological_focus"
    ]

    assert first == {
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
    }


def test_conversion_rejects_missing_scene_assignment() -> None:
    chapters = _load("story-chapters.reviewed.json")
    chapters["chapters"][-1]["included_scene_ids"].pop()

    with pytest.raises(BeatFirstOutlineConversionError):
        convert_beat_first_outline(
            requirements=_load("story-requirements.json"),
            beats=_load("story-beats.reviewed.json"),
            plot=_load("story-plot.reviewed.json"),
            design=_load("story-design.json"),
            dynamics=_load("character-interaction-dynamics.json"),
            scenes=_load("story-scenes.reviewed.json"),
            chapters=chapters,
        )


def test_conversion_maps_one_beat_across_multiple_scene_events() -> None:
    requirements = _load("story-requirements.json")
    beats = _load("story-beats.reviewed.json")
    plot = _load("story-plot.reviewed.json")
    design = _load("story-design.json")
    scenes = _load("story-scenes.reviewed.json")
    chapters = _load("story-chapters.reviewed.json")
    beat = beats["beats"][0]
    beat["scene_functions"] = ["signal", "execution"]
    scenes["scenes"][0]["beat_realizations"][0]["scene_functions"] = ["signal"]
    scenes["scenes"][1]["included_beat_ids"].insert(0, beat["beat_id"])
    scenes["scenes"][1]["beat_realizations"].insert(
        0,
        {
            "beat_id": beat["beat_id"],
            "scene_functions": ["execution"],
        },
    )

    outline, traceability = convert_beat_first_outline(
        requirements=requirements,
        beats=beats,
        plot=plot,
        design=design,
        dynamics=_load("character-interaction-dynamics.json"),
        scenes=scenes,
        chapters=chapters,
    )

    mappings = [
        mapping
        for chapter in traceability["chapters"]
        for section in chapter["sections"]
        for mapping in section["beat_event_mappings"]
        if mapping["beat_id"] == beat["beat_id"]
    ]
    assert [item["scene_functions"] for item in mappings] == [
        ["signal"],
        ["execution"],
    ]
    assert len({item["event_id"] for item in mappings}) == 2
    realized_subsections = [
        subsection
        for chapter in outline["chapters"]
        for section in chapter["sections"]
        for subsection in section["subsections"]
        if subsection["key_events"][0]["event_id"]
        in {mapping["event_id"] for mapping in mappings}
    ]
    assert [
        subsection["structural_budget"]["unresolved_elements_required"]
        for subsection in realized_subsections
    ] == [
        len(subsection["planned_state_updates"]["opened_thread_ids"])
        for subsection in realized_subsections
    ]
    assert (
        realized_subsections[-1]["structural_budget"][
            "unresolved_elements_required"
        ]
        == 0
    )
    _validator("scenario-outline.schema.json").validate(outline)
    _validator("scenario-outline-traceability.schema.json").validate(
        traceability
    )


def test_conversion_allows_plot_thread_resolved_by_its_only_beat() -> None:
    requirements = _load("story-requirements.json")
    beats = _load("story-beats.reviewed.json")
    plot = _load("story-plot.reviewed.json")
    design = _load("story-design.json")
    scenes = _load("story-scenes.reviewed.json")
    chapters = _load("story-chapters.reviewed.json")
    thread = plot["plot_threads"][0]
    thread["beat_ids"] = thread["beat_ids"][:1]
    thread["status"] = "resolved"
    thread["resolution"] = "Resolved in the same state-changing beat."

    outline, _traceability = convert_beat_first_outline(
        requirements=requirements,
        beats=beats,
        plot=plot,
        design=design,
        dynamics=_load("character-interaction-dynamics.json"),
        scenes=scenes,
        chapters=chapters,
    )

    converted_thread = outline["story_plan"]["plot_threads"][0]
    assert converted_thread["open_event_id"] == converted_thread["resolve_event_id"]
    PipelineConsistencyChecker().check(
        {
            "input": json.loads(
                (ROOT / "examples" / "input.json").read_text(encoding="utf-8")
            ),
            "character_profiles": _load("character-profiles.json"),
            "story_requirements": requirements,
            "story_scenes": scenes,
            "story_chapters": chapters,
        },
        {"scenario_outline": outline},
    )
