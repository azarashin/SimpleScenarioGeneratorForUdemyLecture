from __future__ import annotations

import copy

import pytest

from pipeline.scene_interaction_validation import (
    SceneInteractionValidationError,
    collect_scene_interaction_validation_issues,
    normalize_none_interaction_guidance,
    validate_scene_interaction_guidance,
)


def _artifacts() -> dict:
    return {
        "beats": {
            "beats": [
                {
                    "beat_id": "beat-disagreement",
                    "participating_character_ids": ["c-akari", "c-ren"],
                },
                {
                    "beat_id": "beat-agreement",
                    "participating_character_ids": ["c-akari", "c-ren"],
                },
            ]
        },
        "plot": {
            "plot_id": "plot-main",
            "main_beat_ids": ["beat-disagreement", "beat-agreement"],
        },
        "dynamics": {
            "plot_id": "plot-main",
            "dynamics": [
                {
                    "interaction_dynamic_id": "dynamic-trust",
                    "source_beat_ids": ["beat-disagreement"],
                    "participant_character_ids": ["c-akari", "c-ren"],
                    "recommended_interaction_mode": "negotiation",
                    "asymmetries": [
                        {
                            "available_from_beat_id": None,
                        }
                    ],
                }
            ],
        },
        "scenes": {
            "plot_id": "plot-main",
            "scenes": [
                {
                    "scene_id": "scene-disagreement",
                    "participating_character_ids": ["c-akari", "c-ren"],
                    "included_beat_ids": ["beat-disagreement"],
                    "interaction_guidance": {
                        "interaction_mode": "negotiation",
                        "source_dynamic_ids": ["dynamic-trust"],
                        "completed_dynamic_ids": ["dynamic-trust"],
                        "reason": "They need a joint decision.",
                        "psychological_pressures": [
                            {
                                "affected_character_ids": [
                                    "c-akari",
                                    "c-ren",
                                ]
                            }
                        ],
                        "conversation_onset": {
                            "initiator_character_id": "c-akari",
                        },
                        "exposure_boundary": {
                            "may_be_spoken_directly": ["the deadline"],
                            "may_be_implied_only": ["fear of failure"],
                            "must_remain_unspoken": ["envy"],
                        },
                        "observable_nonverbal_behavior": [
                            "Ren closes the folder."
                        ],
                        "intended_change": {
                            "relationship_change": "They accept shared control."
                        },
                    },
                },
                {
                    "scene_id": "scene-agreement",
                    "participating_character_ids": ["c-akari", "c-ren"],
                    "included_beat_ids": ["beat-agreement"],
                    "interaction_guidance": {
                        "interaction_mode": "none",
                        "source_dynamic_ids": [],
                        "completed_dynamic_ids": [],
                        "reason": "The prior change is put into action.",
                        "psychological_pressures": [],
                        "conversation_onset": None,
                        "exposure_boundary": {
                            "may_be_spoken_directly": [],
                            "may_be_implied_only": [],
                            "must_remain_unspoken": [],
                        },
                        "observable_nonverbal_behavior": [],
                        "intended_change": None,
                    },
                },
            ],
        },
    }


def _codes(artifacts: dict) -> set[str]:
    return {
        issue.code
        for issue in collect_scene_interaction_validation_issues(**artifacts)
    }


def test_valid_scene_interaction_guidance_passes() -> None:
    assert validate_scene_interaction_guidance(**_artifacts()) == ()


def test_unknown_dynamic_reference_is_rejected() -> None:
    artifacts = _artifacts()
    artifacts["scenes"]["scenes"][0]["interaction_guidance"][
        "source_dynamic_ids"
    ] = ["dynamic-unknown"]
    codes = _codes(artifacts)
    assert "unknown_interaction_dynamic" in codes
    assert "unassigned_interaction_dynamic" in codes


def test_scene_requires_dynamic_participants_active_in_its_source_beats() -> None:
    artifacts = _artifacts()
    scene = artifacts["scenes"]["scenes"][0]
    scene["participating_character_ids"] = ["c-akari"]

    issues = collect_scene_interaction_validation_issues(**artifacts)
    missing = next(
        issue
        for issue in issues
        if issue.code == "dynamic_participant_missing_from_scene"
    )

    assert missing.scene_id == "scene-disagreement"
    assert missing.dynamic_id == "dynamic-trust"
    assert "c-ren" in missing.message
    assert (
        "dynamic_participants_not_covered_by_assigned_scenes"
        in {issue.code for issue in issues}
    )


def test_dynamic_reference_without_source_beat_remains_a_hard_error() -> None:
    artifacts = _artifacts()
    scene = artifacts["scenes"]["scenes"][0]
    scene["included_beat_ids"] = ["beat-agreement"]

    issues = collect_scene_interaction_validation_issues(**artifacts)
    mismatch = next(
        issue
        for issue in issues
        if issue.code == "dynamic_without_source_beat_in_scene"
    )

    assert mismatch.scene_id == "scene-disagreement"
    assert mismatch.dynamic_id == "dynamic-trust"
    assert "unrealized_dynamic_source_beat" in {
        issue.code for issue in issues
    }
    assert "dynamic_participant_missing_from_scene" not in {
        issue.code for issue in issues
    }

    with pytest.raises(SceneInteractionValidationError) as exc_info:
        validate_scene_interaction_guidance(**artifacts)

    error = str(exc_info.value)
    assert "scene_id=scene-disagreement" in error
    assert "dynamic_id=dynamic-trust" in error


def test_scene_local_people_references_must_be_participants() -> None:
    artifacts = _artifacts()
    guidance = artifacts["scenes"]["scenes"][0]["interaction_guidance"]
    guidance["conversation_onset"]["initiator_character_id"] = "c-outsider"
    guidance["psychological_pressures"][0][
        "affected_character_ids"
    ].append("c-outsider")
    codes = _codes(artifacts)
    assert "conversation_initiator_not_in_scene" in codes
    assert "scene_pressure_targets_nonparticipant" in codes


def test_exposure_levels_cannot_overlap() -> None:
    artifacts = _artifacts()
    boundary = artifacts["scenes"]["scenes"][0]["interaction_guidance"][
        "exposure_boundary"
    ]
    boundary["must_remain_unspoken"].append("the deadline")
    assert "overlapping_exposure_boundary" in _codes(artifacts)


def test_none_mode_cannot_carry_interaction_content() -> None:
    artifacts = _artifacts()
    guidance = artifacts["scenes"]["scenes"][1]["interaction_guidance"]
    guidance["observable_nonverbal_behavior"] = ["Akari looks away."]
    guidance["completed_dynamic_ids"] = ["dynamic-trust"]
    assert "none_guidance_contains_interaction" in _codes(artifacts)


def test_none_mode_interaction_content_is_deterministically_cleared() -> None:
    artifacts = _artifacts()
    guidance = artifacts["scenes"]["scenes"][1]["interaction_guidance"]
    guidance["source_dynamic_ids"] = ["dynamic-trust"]
    guidance["completed_dynamic_ids"] = ["dynamic-trust"]
    guidance["psychological_pressures"] = [{"affected_character_ids": ["c-akari"]}]
    guidance["conversation_onset"] = {"initiator_character_id": "c-akari"}
    guidance["observable_nonverbal_behavior"] = ["Akari looks away."]
    guidance["intended_change"] = {"relationship_change": "A false change."}

    normalize_none_interaction_guidance(artifacts["scenes"])

    assert guidance["source_dynamic_ids"] == []
    assert guidance["completed_dynamic_ids"] == []
    assert guidance["psychological_pressures"] == []
    assert guidance["conversation_onset"] is None
    assert guidance["observable_nonverbal_behavior"] == []
    assert guidance["intended_change"] is None
    assert validate_scene_interaction_guidance(**artifacts) == ()


def test_completed_dynamics_must_be_a_subset_of_source_dynamics() -> None:
    artifacts = _artifacts()
    guidance = artifacts["scenes"]["scenes"][0]["interaction_guidance"]
    guidance["completed_dynamic_ids"].append("dynamic-unreferenced")

    assert "completed_dynamic_not_in_source_dynamics" in _codes(artifacts)


def test_completed_dynamics_and_intended_change_must_agree() -> None:
    without_completion = _artifacts()
    without_completion["scenes"]["scenes"][0]["interaction_guidance"][
        "completed_dynamic_ids"
    ] = []
    assert (
        "intended_change_without_completed_dynamic"
        in _codes(without_completion)
    )

    without_change = _artifacts()
    without_change["scenes"]["scenes"][0]["interaction_guidance"][
        "intended_change"
    ] = None
    assert (
        "completed_dynamic_without_intended_change"
        in _codes(without_change)
    )


def test_one_scene_level_change_cannot_complete_multiple_dynamics() -> None:
    artifacts = _artifacts()
    second_dynamic = copy.deepcopy(
        artifacts["dynamics"]["dynamics"][0]
    )
    second_dynamic["interaction_dynamic_id"] = "dynamic-respect"
    artifacts["dynamics"]["dynamics"].append(second_dynamic)
    guidance = artifacts["scenes"]["scenes"][0]["interaction_guidance"]
    guidance["source_dynamic_ids"].append("dynamic-respect")
    guidance["completed_dynamic_ids"].append("dynamic-respect")

    assert (
        "multiple_dynamic_completions_in_scene"
        in _codes(artifacts)
    )


def test_dynamic_must_be_completed_exactly_once() -> None:
    missing = _artifacts()
    missing["scenes"]["scenes"][0]["interaction_guidance"][
        "intended_change"
    ] = None
    missing["scenes"]["scenes"][0]["interaction_guidance"][
        "completed_dynamic_ids"
    ] = []
    assert "interaction_change_not_realized" in _codes(missing)

    duplicate = _artifacts()
    second = copy.deepcopy(duplicate["scenes"]["scenes"][0])
    second["scene_id"] = "scene-disagreement-followup"
    duplicate["scenes"]["scenes"].append(second)
    duplicate_issues = collect_scene_interaction_validation_issues(
        **duplicate
    )
    duplicate_change = next(
        issue
        for issue in duplicate_issues
        if issue.code == "duplicate_interaction_change"
    )
    assert duplicate_change.dynamic_id == "dynamic-trust"
    assert duplicate_change.related_scene_ids == (
        "scene-disagreement",
        "scene-disagreement-followup",
    )

    with pytest.raises(SceneInteractionValidationError) as exc_info:
        validate_scene_interaction_guidance(**duplicate)

    error = str(exc_info.value)
    assert "dynamic_id=dynamic-trust" in error
    assert (
        "scene_ids=scene-disagreement,scene-disagreement-followup"
        in error
    )


def test_mode_deviation_is_a_nonblocking_warning() -> None:
    artifacts = _artifacts()
    artifacts["scenes"]["scenes"][0]["interaction_guidance"][
        "interaction_mode"
    ] = "emotional_exchange"
    warnings = validate_scene_interaction_guidance(**artifacts)
    assert [warning.code for warning in warnings] == [
        "interaction_mode_deviation"
    ]


def test_asymmetry_cannot_be_used_before_available() -> None:
    artifacts = _artifacts()
    artifacts["dynamics"]["dynamics"][0]["asymmetries"][0][
        "available_from_beat_id"
    ] = "beat-agreement"
    assert "scene_uses_asymmetry_before_available" in _codes(artifacts)


def test_asymmetry_may_become_available_in_later_assigned_scene() -> None:
    artifacts = _artifacts()
    dynamic = artifacts["dynamics"]["dynamics"][0]
    dynamic["source_beat_ids"] = ["beat-disagreement", "beat-agreement"]
    dynamic["asymmetries"][0]["available_from_beat_id"] = "beat-agreement"
    earlier_guidance = artifacts["scenes"]["scenes"][0][
        "interaction_guidance"
    ]
    intended_change = earlier_guidance["intended_change"]
    earlier_guidance["completed_dynamic_ids"] = []
    earlier_guidance["intended_change"] = None
    later_guidance = artifacts["scenes"]["scenes"][1]["interaction_guidance"]
    later_guidance.update(
        {
            "interaction_mode": "negotiation",
            "source_dynamic_ids": ["dynamic-trust"],
            "completed_dynamic_ids": ["dynamic-trust"],
            "psychological_pressures": [],
            "conversation_onset": {"initiator_character_id": "c-ren"},
            "observable_nonverbal_behavior": [],
            "intended_change": intended_change,
        }
    )

    assert validate_scene_interaction_guidance(**artifacts) == ()


def test_multi_party_dynamic_only_requires_source_beat_participants_per_scene() -> None:
    artifacts = _artifacts()
    dynamic = artifacts["dynamics"]["dynamics"][0]
    dynamic["source_beat_ids"] = [
        "beat-disagreement",
        "beat-agreement",
    ]
    dynamic["participant_character_ids"] = [
        "c-akari",
        "c-ren",
        "c-mio",
    ]
    artifacts["beats"]["beats"][1]["participating_character_ids"] = [
        "c-ren",
        "c-mio",
    ]
    initial_guidance = artifacts["scenes"]["scenes"][0][
        "interaction_guidance"
    ]
    intended_change = initial_guidance["intended_change"]
    initial_guidance["completed_dynamic_ids"] = []
    initial_guidance["intended_change"] = None

    agreement_scene = artifacts["scenes"]["scenes"][1]
    agreement_scene["participating_character_ids"] = ["c-ren", "c-mio"]
    agreement_scene["interaction_guidance"].update(
        {
            "interaction_mode": "negotiation",
            "source_dynamic_ids": ["dynamic-trust"],
            "completed_dynamic_ids": ["dynamic-trust"],
            "psychological_pressures": [
                {
                    "affected_character_ids": ["c-ren", "c-mio"],
                }
            ],
            "conversation_onset": {
                "initiator_character_id": "c-ren",
            },
            "observable_nonverbal_behavior": [
                "Mio leaves the unsigned page between them."
            ],
            "intended_change": intended_change,
        }
    )

    assert validate_scene_interaction_guidance(**artifacts) == ()


def test_nonverbal_dynamic_can_use_a_setup_scene_before_completion() -> None:
    artifacts = _artifacts()
    dynamic = artifacts["dynamics"]["dynamics"][0]
    dynamic["source_beat_ids"] = [
        "beat-disagreement",
        "beat-agreement",
    ]
    dynamic["recommended_interaction_mode"] = "nonverbal"

    setup_guidance = artifacts["scenes"]["scenes"][0][
        "interaction_guidance"
    ]
    intended_change = setup_guidance["intended_change"]
    setup_guidance.update(
        {
            "interaction_mode": "nonverbal",
            "completed_dynamic_ids": [],
            "conversation_onset": None,
            "observable_nonverbal_behavior": [
                "Ren leaves the unsigned page between them."
            ],
            "intended_change": None,
        }
    )

    completion_scene = artifacts["scenes"]["scenes"][1]
    completion_scene["interaction_guidance"].update(
        {
            "interaction_mode": "nonverbal",
            "source_dynamic_ids": ["dynamic-trust"],
            "completed_dynamic_ids": ["dynamic-trust"],
            "psychological_pressures": [],
            "conversation_onset": None,
            "observable_nonverbal_behavior": [
                "Akari signs beside Ren without taking the folder."
            ],
            "intended_change": intended_change,
        }
    )

    assert validate_scene_interaction_guidance(**artifacts) == ()


def test_dynamic_completion_waits_for_final_split_beat_realization() -> None:
    artifacts = _artifacts()
    followup = copy.deepcopy(artifacts["scenes"]["scenes"][0])
    followup["scene_id"] = "scene-disagreement-followup"
    followup["interaction_guidance"]["completed_dynamic_ids"] = []
    followup["interaction_guidance"]["intended_change"] = None
    artifacts["scenes"]["scenes"].insert(1, followup)

    issues = collect_scene_interaction_validation_issues(**artifacts)
    early_completion = next(
        issue
        for issue in issues
        if issue.code
        == "dynamic_completion_before_final_assigned_scene"
    )

    assert early_completion.related_scene_ids == (
        "scene-disagreement",
        "scene-disagreement-followup",
    )


def test_overlapping_source_beats_can_complete_each_dynamic_once() -> None:
    artifacts = _overlapping_dynamic_artifacts()

    assert validate_scene_interaction_guidance(**artifacts) == ()

    scene_007 = next(
        scene["interaction_guidance"]
        for scene in artifacts["scenes"]["scenes"]
        if scene["scene_id"] == "scene-007"
    )
    assert scene_007["source_dynamic_ids"] == [
        "dynamic-004",
        "dynamic-005",
    ]
    assert scene_007["completed_dynamic_ids"] == ["dynamic-005"]

    scene_012 = next(
        scene["interaction_guidance"]
        for scene in artifacts["scenes"]["scenes"]
        if scene["scene_id"] == "scene-012"
    )
    assert scene_012["source_dynamic_ids"] == [
        "dynamic-007",
        "dynamic-008",
    ]
    assert scene_012["completed_dynamic_ids"] == ["dynamic-008"]


def test_validate_raises_only_structural_errors() -> None:
    artifacts = _artifacts()
    artifacts["scenes"]["plot_id"] = "plot-other"

    with pytest.raises(SceneInteractionValidationError) as exc_info:
        validate_scene_interaction_guidance(**artifacts)

    assert "plot_id_mismatch" in {
        issue.code for issue in exc_info.value.issues
    }
    assert "plot_id_mismatch" in str(exc_info.value)


def _overlapping_dynamic_artifacts() -> dict:
    beat_specs = [
        ("beat-006", ["c-a", "c-b"]),
        ("beat-007", ["c-b", "c-c"]),
        ("beat-011", ["c-a", "c-c"]),
        ("beat-012", ["c-c", "c-d"]),
    ]
    dynamic_specs = [
        (
            "dynamic-004",
            ["beat-006", "beat-007"],
            ["c-a", "c-b", "c-c"],
        ),
        ("dynamic-005", ["beat-007"], ["c-b", "c-c"]),
        (
            "dynamic-007",
            ["beat-011", "beat-012"],
            ["c-a", "c-c", "c-d"],
        ),
        ("dynamic-008", ["beat-012"], ["c-c", "c-d"]),
    ]
    scene_specs = [
        (
            "scene-006",
            "beat-006",
            ["c-a", "c-b"],
            ["dynamic-004"],
            [],
        ),
        (
            "scene-007",
            "beat-007",
            ["c-b", "c-c"],
            ["dynamic-004", "dynamic-005"],
            ["dynamic-005"],
        ),
        (
            "scene-007-dynamic-004-completion",
            "beat-007",
            ["c-b", "c-c"],
            ["dynamic-004"],
            ["dynamic-004"],
        ),
        (
            "scene-011",
            "beat-011",
            ["c-a", "c-c"],
            ["dynamic-007"],
            [],
        ),
        (
            "scene-012",
            "beat-012",
            ["c-c", "c-d"],
            ["dynamic-007", "dynamic-008"],
            ["dynamic-008"],
        ),
        (
            "scene-012-dynamic-007-completion",
            "beat-012",
            ["c-c", "c-d"],
            ["dynamic-007"],
            ["dynamic-007"],
        ),
    ]
    return {
        "beats": {
            "beats": [
                {
                    "beat_id": beat_id,
                    "participating_character_ids": participants,
                }
                for beat_id, participants in beat_specs
            ]
        },
        "plot": {
            "plot_id": "plot-overlap",
            "main_beat_ids": [beat_id for beat_id, _ in beat_specs],
        },
        "dynamics": {
            "plot_id": "plot-overlap",
            "dynamics": [
                {
                    "interaction_dynamic_id": dynamic_id,
                    "source_beat_ids": source_beat_ids,
                    "participant_character_ids": participants,
                    "recommended_interaction_mode": "negotiation",
                    "asymmetries": [],
                }
                for dynamic_id, source_beat_ids, participants in dynamic_specs
            ],
        },
        "scenes": {
            "plot_id": "plot-overlap",
            "scenes": [
                {
                    "scene_id": scene_id,
                    "participating_character_ids": participants,
                    "included_beat_ids": [beat_id],
                    "interaction_guidance": {
                        "interaction_mode": "negotiation",
                        "source_dynamic_ids": source_dynamic_ids,
                        "completed_dynamic_ids": completed_dynamic_ids,
                        "reason": "The overlapping dynamics advance separately.",
                        "psychological_pressures": [],
                        "conversation_onset": {
                            "initiator_character_id": participants[0],
                        },
                        "exposure_boundary": {
                            "may_be_spoken_directly": [],
                            "may_be_implied_only": [],
                            "must_remain_unspoken": [],
                        },
                        "observable_nonverbal_behavior": [],
                        "intended_change": (
                            {
                                "relationship_change": (
                                    f"{completed_dynamic_ids[0]} changes."
                                )
                            }
                            if completed_dynamic_ids
                            else None
                        ),
                    },
                }
                for (
                    scene_id,
                    beat_id,
                    participants,
                    source_dynamic_ids,
                    completed_dynamic_ids,
                ) in scene_specs
            ],
        },
    }
