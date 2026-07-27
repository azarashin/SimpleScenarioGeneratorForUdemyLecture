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
    assert "none_guidance_contains_interaction" in _codes(artifacts)


def test_none_mode_interaction_content_is_deterministically_cleared() -> None:
    artifacts = _artifacts()
    guidance = artifacts["scenes"]["scenes"][1]["interaction_guidance"]
    guidance["source_dynamic_ids"] = ["dynamic-trust"]
    guidance["psychological_pressures"] = [{"affected_character_ids": ["c-akari"]}]
    guidance["conversation_onset"] = {"initiator_character_id": "c-akari"}
    guidance["observable_nonverbal_behavior"] = ["Akari looks away."]
    guidance["intended_change"] = {"relationship_change": "A false change."}

    normalize_none_interaction_guidance(artifacts["scenes"])

    assert guidance["source_dynamic_ids"] == []
    assert guidance["psychological_pressures"] == []
    assert guidance["conversation_onset"] is None
    assert guidance["observable_nonverbal_behavior"] == []
    assert guidance["intended_change"] is None
    assert validate_scene_interaction_guidance(**artifacts) == ()


def test_intended_change_must_be_realized_exactly_once() -> None:
    missing = _artifacts()
    missing["scenes"]["scenes"][0]["interaction_guidance"][
        "intended_change"
    ] = None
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
    later_guidance = artifacts["scenes"]["scenes"][1]["interaction_guidance"]
    later_guidance.update(
        {
            "interaction_mode": "negotiation",
            "source_dynamic_ids": ["dynamic-trust"],
            "psychological_pressures": [],
            "conversation_onset": {"initiator_character_id": "c-ren"},
            "observable_nonverbal_behavior": [],
            "intended_change": None,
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

    agreement_scene = artifacts["scenes"]["scenes"][1]
    agreement_scene["participating_character_ids"] = ["c-ren", "c-mio"]
    agreement_scene["interaction_guidance"].update(
        {
            "interaction_mode": "negotiation",
            "source_dynamic_ids": ["dynamic-trust"],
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
            "intended_change": None,
        }
    )

    assert validate_scene_interaction_guidance(**artifacts) == ()


def test_validate_raises_only_structural_errors() -> None:
    artifacts = _artifacts()
    artifacts["scenes"]["plot_id"] = "plot-other"

    with pytest.raises(SceneInteractionValidationError) as exc_info:
        validate_scene_interaction_guidance(**artifacts)

    assert "plot_id_mismatch" in {
        issue.code for issue in exc_info.value.issues
    }
    assert "plot_id_mismatch" in str(exc_info.value)
