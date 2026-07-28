from copy import deepcopy
from pathlib import Path

import pytest

from pipeline.consistency import ConsistencyCheckError, PipelineConsistencyChecker
from pipeline.engine import StepExecutionEngine
from pipeline.steps import GenerateDialogueTagsStep


def _profiles():
    return [
        {
            "character_id": "c001",
            "name": "葵",
            "role": "主人公",
            "personality": {
                "core_traits": ["誠実"],
                "values": ["友情"],
                "weaknesses": ["慎重"],
            },
            "speech": {
                "style": "自然",
                "first_person": "私",
                "verbal_tics": [],
            },
            "appearance": {
                "age_impression": "成人",
                "features": ["黒髪"],
                "costume": "普段着",
            },
            "emotion_model": {
                "available_expressions": ["neutral", "smile", "angry", "confused"]
            },
        }
    ]


def _state_updates():
    return {
        "character_locations": [],
        "possessions": [],
        "known_information": [],
        "relationship_changes": [],
        "introduced_entities": [],
        "unresolved_plot_threads": [],
        "resolved_plot_threads": [],
        "state_change_evidence": [
            {
                "state_change_id": "change-dialogue",
                "affected_state_fields": ["character_state"],
                "description": "葵が対話を続ける。",
                "evidence_event_ids": ["phase-1-beat-1"],
                "effective_event_id": "phase-1-beat-1",
            }
        ],
        "completed_event_ids": ["phase-1-beat-1"],
        "continuity_summary": "葵が立ち上がり、対話を続けた。",
    }


def _sections():
    return [
        {
            "chapter_no": 1,
            "section_no": 1,
            "section_title": "対話",
            "narrative_blocks": [
                {"block_id": "n1", "type": "narration", "text": "葵は立った。", "speaker_id": None},
                {"block_id": "d1", "type": "dialogue", "text": "ありがとう。", "speaker_id": "c001"},
                {"block_id": "d2", "type": "dialogue", "text": "どういうこと？", "speaker_id": "c001"},
            ],
            "state_updates": _state_updates(),
        }
    ]


def test_step_generates_one_supported_tag_per_dialogue(make_context):
    context, _ = make_context()
    context.shared_data.update(
        {"character_profiles": _profiles(), "scenario_sections": _sections()}
    )

    output = StepExecutionEngine([GenerateDialogueTagsStep()]).run(context)

    tags = output["dialogue_expression_tags"]
    assert [tag["block_id"] for tag in tags] == ["d1", "d2"]
    assert [tag["expression"] for tag in tags] == ["smile", "confused"]
    assert all(tag["speaker_id"] == "c001" for tag in tags)
    assert all(tag["emotion_reason"] for tag in tags)
    assert (
        Path(context.artifacts_dir) / "step-05-generate-dialogue-tags.json"
    ).exists()


def test_step_uses_character_rules_and_local_context_for_expressions(
    make_context,
):
    context, _ = make_context()
    profile = deepcopy(_profiles()[0])
    profile["emotion_model"] = {
        "available_expressions": [
            "neutral",
            "confident",
            "serious",
            "shocked",
            "determined",
        ],
        "preferred_expressions": [
            "neutral",
            "confident",
            "serious",
            "shocked",
            "determined",
        ],
        "expression_rules": [
            {
                "condition": "中核企画を未来へ広げるとき",
                "expression": "confident",
            },
            {
                "condition": "契約条件と権利を確認するとき",
                "expression": "serious",
            },
            {
                "condition": "内定取り消しや解雇を告げられたとき",
                "expression": "shocked",
            },
            {
                "condition": "記録を必ず残すと決めるとき",
                "expression": "determined",
            },
        ],
    }
    section = _sections()[0]
    section["narrative_blocks"] = [
        {
            "block_id": "n1",
            "type": "narration",
            "text": "会議が始まった。",
            "speaker_id": None,
        },
        {
            "block_id": "b-1-1-1-002",
            "type": "dialogue",
            "text": "この企画を会社の中核にして、未来へ広げます。",
            "speaker_id": "c001",
        },
        {
            "block_id": "b-1-1-1-003",
            "type": "dialogue",
            "text": "契約条件と権利の範囲を確認します。",
            "speaker_id": "c001",
        },
        {
            "block_id": "b-1-1-1-004",
            "type": "dialogue",
            "text": "内定取り消しという話は、いつ決まったのですか。",
            "speaker_id": "c001",
        },
        {
            "block_id": "b-1-1-1-005",
            "type": "dialogue",
            "text": "会社が消滅しても、この記録は必ず残すと決めました。",
            "speaker_id": "c001",
        },
    ]
    context.shared_data.update(
        {
            "character_profiles": [profile],
            "scenario_sections": [section],
            "scenario_outline": {
                "chapters": [
                    {
                        "chapter_no": 1,
                        "sections": [
                            {
                                "section_no": 1,
                                "section_purpose": "決断の代償を示す。",
                                "scene_activity": "契約と雇用を確認する。",
                                "subsections": [
                                    {
                                        "subsection_no": 1,
                                        "subsection_purpose": "判断する。",
                                        "start_state": "条件は未確認。",
                                        "end_state": "判断が下る。",
                                        "character_states": [],
                                        "psychological_focus": {
                                            "protected_self_images": [],
                                            "active_misreadings": [],
                                            "unspoken_material": [],
                                            "intended_change": None,
                                        },
                                    }
                                ],
                            }
                        ],
                    }
                ]
            },
        }
    )

    result = GenerateDialogueTagsStep().run(context)
    tags = result.output["dialogue_expression_tags"]

    assert [tag["expression"] for tag in tags] == [
        "confident",
        "serious",
        "shocked",
        "determined",
    ]
    assert all(
        "人物別表情ルール" in tag["emotion_reason"] for tag in tags
    )


def test_consistency_rejects_missing_dialogue_tag():
    tags = [
        {
            "chapter_no": 1,
            "section_no": 1,
            "block_id": "d1",
            "speaker_id": "c001",
            "expression": "smile",
            "emotion_reason": "肯定的な語句",
        }
    ]
    data = {
        "character_profiles": _profiles(),
        "scenario_sections": _sections(),
    }

    with pytest.raises(ConsistencyCheckError, match="cover every dialogue block"):
        PipelineConsistencyChecker().check(
            data, {"dialogue_expression_tags": tags}
        )


def test_consistency_rejects_unsupported_expression():
    tags = []
    for section in _sections():
        for block in section["narrative_blocks"]:
            if block["type"] == "dialogue":
                tags.append(
                    {
                        "chapter_no": 1,
                        "section_no": 1,
                        "block_id": block["block_id"],
                        "speaker_id": "c001",
                        "expression": "smile",
                        "emotion_reason": "理由",
                    }
                )
    invalid = deepcopy(tags)
    invalid[0]["expression"] = "shocked"

    with pytest.raises(ConsistencyCheckError, match="does not support expression"):
        PipelineConsistencyChecker().check(
            {"character_profiles": _profiles(), "scenario_sections": _sections()},
            {"dialogue_expression_tags": invalid},
        )


def test_consistency_rejects_all_neutral_expression_collapse():
    profiles = _profiles()
    profiles[0]["emotion_model"]["expression_rules"] = [
        {
            "condition": "感謝を伝えるとき",
            "expression": "smile",
        }
    ]
    sections = _sections()
    sections[0]["narrative_blocks"].extend(
        [
            {
                "block_id": "d3",
                "type": "dialogue",
                "text": "続けます。",
                "speaker_id": "c001",
            },
            {
                "block_id": "d4",
                "type": "dialogue",
                "text": "確認します。",
                "speaker_id": "c001",
            },
        ]
    )
    tags = [
        {
            "chapter_no": 1,
            "section_no": 1,
            "block_id": block["block_id"],
            "speaker_id": "c001",
            "expression": "neutral",
            "emotion_reason": "中立",
        }
        for block in sections[0]["narrative_blocks"]
        if block["type"] == "dialogue"
    ]

    with pytest.raises(
        ConsistencyCheckError,
        match="collapse every dialogue block to neutral",
    ):
        PipelineConsistencyChecker().check(
            {
                "character_profiles": profiles,
                "scenario_sections": sections,
            },
            {"dialogue_expression_tags": tags},
        )
