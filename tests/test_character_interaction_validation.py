from __future__ import annotations

import copy

import pytest

from pipeline.character_interaction_validation import (
    CharacterInteractionValidationError,
    collect_character_interaction_validation_issues,
    validate_character_interaction_dynamics,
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
        "design": {
            "relationship_arcs": [
                {
                    "relationship_arc_id": "relationship-arc-trust",
                    "character_ids": ["c-akari", "c-ren"],
                    "turning_beat_ids": ["beat-disagreement", "beat-agreement"],
                }
            ]
        },
        "character_profiles": [
            {"character_id": "c-akari"},
            {"character_id": "c-ren"},
        ],
        "dynamics": {
            "plot_id": "plot-main",
            "dynamics": [
                {
                    "interaction_dynamic_id": "interaction-dynamic-trust",
                    "relationship_arc_id": "relationship-arc-trust",
                    "source_beat_ids": ["beat-disagreement"],
                    "participant_character_ids": ["c-akari", "c-ren"],
                    "recommended_interaction_mode": "negotiation",
                    "participant_psychologies": [
                        {
                            "character_id": "c-akari",
                            "interpretations_of_others": [
                                {
                                    "target_character_id": "c-ren",
                                    "interpretation": "Ren is acting recklessly.",
                                }
                            ],
                            "possible_misreadings": [],
                        },
                        {
                            "character_id": "c-ren",
                            "interpretations_of_others": [
                                {
                                    "target_character_id": "c-akari",
                                    "interpretation": "Akari values rules over evidence.",
                                }
                            ],
                            "possible_misreadings": [],
                        },
                    ],
                    "asymmetries": [
                        {
                            "asymmetry_type": "authority",
                            "holder_character_id": "c-akari",
                            "available_from_beat_id": None,
                            "known_by_character_ids": ["c-akari", "c-ren"],
                        }
                    ],
                    "pressures": [
                        {
                            "pressure_type": "mutual_dependency",
                            "affected_character_ids": ["c-akari", "c-ren"],
                        }
                    ],
                    "nonverbal_expression_options": [],
                }
            ],
        },
    }


def _codes(artifacts: dict) -> set[str]:
    return {
        issue.code
        for issue in collect_character_interaction_validation_issues(
            **artifacts
        )
    }


def test_valid_character_interaction_dynamics_pass() -> None:
    assert validate_character_interaction_dynamics(**_artifacts()) == ()


def test_plot_id_must_match() -> None:
    artifacts = _artifacts()
    artifacts["dynamics"]["plot_id"] = "plot-other"
    assert "plot_id_mismatch" in _codes(artifacts)


def test_duplicate_dynamic_id_is_rejected() -> None:
    artifacts = _artifacts()
    duplicate = copy.deepcopy(artifacts["dynamics"]["dynamics"][0])
    duplicate["source_beat_ids"] = ["beat-agreement"]
    artifacts["dynamics"]["dynamics"].append(duplicate)
    assert "duplicate_interaction_dynamic_id" in _codes(artifacts)


def test_unknown_source_beat_is_rejected() -> None:
    artifacts = _artifacts()
    artifacts["dynamics"]["dynamics"][0]["source_beat_ids"] = ["beat-unknown"]
    codes = _codes(artifacts)
    assert "unknown_source_beat" in codes
    assert "participant_not_in_source_beats" in codes


def test_source_beats_must_follow_plot_order() -> None:
    artifacts = _artifacts()
    artifacts["dynamics"]["dynamics"][0]["source_beat_ids"] = [
        "beat-agreement",
        "beat-disagreement",
    ]
    assert "source_beat_order_conflict" in _codes(artifacts)


def test_every_source_beat_requires_two_interaction_participants() -> None:
    artifacts = _artifacts()
    artifacts["beats"]["beats"][0]["participating_character_ids"] = ["c-akari"]
    assert "source_beat_without_interaction" in _codes(artifacts)


def test_participant_psychology_set_must_match() -> None:
    artifacts = _artifacts()
    artifacts["dynamics"]["dynamics"][0]["participant_psychologies"].pop()
    assert "missing_participant_psychology" in _codes(artifacts)


def test_interpretation_must_target_another_participant() -> None:
    artifacts = _artifacts()
    interpretation = artifacts["dynamics"]["dynamics"][0][
        "participant_psychologies"
    ][0]["interpretations_of_others"][0]
    interpretation["target_character_id"] = "c-akari"
    assert "self_targeted_interpretation" in _codes(artifacts)


def test_pressure_must_target_participants() -> None:
    artifacts = _artifacts()
    artifacts["dynamics"]["dynamics"][0]["pressures"][0][
        "affected_character_ids"
    ].append("c-outsider")
    assert "pressure_targets_nonparticipant" in _codes(artifacts)


def test_asymmetry_holder_must_know_held_advantage() -> None:
    artifacts = _artifacts()
    artifacts["dynamics"]["dynamics"][0]["asymmetries"][0][
        "known_by_character_ids"
    ] = ["c-ren"]
    assert "asymmetry_unknown_to_holder" in _codes(artifacts)


def test_asymmetry_cannot_be_used_before_it_is_available() -> None:
    artifacts = _artifacts()
    artifacts["dynamics"]["dynamics"][0]["asymmetries"][0][
        "available_from_beat_id"
    ] = "beat-agreement"
    assert "asymmetry_used_before_available" in _codes(artifacts)


def test_multi_party_dependency_may_affect_two_participants() -> None:
    artifacts = _artifacts()
    dynamic = artifacts["dynamics"]["dynamics"][0]
    artifacts["beats"]["beats"][1]["participating_character_ids"] = [
        "c-ren",
        "c-mio",
    ]
    artifacts["character_profiles"].append({"character_id": "c-mio"})
    dynamic["source_beat_ids"] = ["beat-disagreement", "beat-agreement"]
    dynamic["participant_character_ids"].append("c-mio")
    dynamic["participant_psychologies"].append(
        {
            "character_id": "c-mio",
            "interpretations_of_others": [
                {
                    "target_character_id": "c-ren",
                    "interpretation": "Ren may accept a narrower agreement.",
                }
            ],
            "possible_misreadings": [],
        }
    )

    assert validate_character_interaction_dynamics(**artifacts) == ()


def test_asymmetry_may_become_available_during_multi_beat_dynamic() -> None:
    artifacts = _artifacts()
    dynamic = artifacts["dynamics"]["dynamics"][0]
    dynamic["source_beat_ids"] = ["beat-disagreement", "beat-agreement"]
    dynamic["asymmetries"][0]["available_from_beat_id"] = "beat-agreement"

    assert validate_character_interaction_dynamics(**artifacts) == ()


def test_mutual_dependency_requires_at_least_two_affected_participants() -> None:
    artifacts = _artifacts()
    dynamic = artifacts["dynamics"]["dynamics"][0]
    dynamic["pressures"][0]["affected_character_ids"] = ["c-akari"]

    codes = _codes(artifacts)

    assert "insufficient_mutual_dependency_participants" in codes
    assert "negotiation_without_mutual_dependency" in codes


def test_relationship_arc_participants_must_match() -> None:
    artifacts = _artifacts()
    artifacts["design"]["relationship_arcs"][0]["character_ids"] = [
        "c-akari",
        "c-outsider",
    ]
    assert "relationship_arc_participant_mismatch" in _codes(artifacts)


def test_negotiation_requires_mutual_dependency_and_asymmetry() -> None:
    artifacts = _artifacts()
    dynamic = artifacts["dynamics"]["dynamics"][0]
    dynamic["pressures"] = []
    dynamic["asymmetries"] = []
    codes = _codes(artifacts)
    assert "negotiation_without_mutual_dependency" in codes
    assert "negotiation_without_asymmetry" in codes


def test_nonverbal_mode_requires_an_expression_option() -> None:
    artifacts = _artifacts()
    dynamic = artifacts["dynamics"]["dynamics"][0]
    dynamic["recommended_interaction_mode"] = "nonverbal"
    dynamic["pressures"] = []
    dynamic["asymmetries"] = []
    assert "nonverbal_without_expression_option" in _codes(artifacts)


def test_validate_raises_with_all_structural_errors() -> None:
    artifacts = _artifacts()
    artifacts["dynamics"]["plot_id"] = "plot-other"
    artifacts["dynamics"]["dynamics"][0]["source_beat_ids"] = ["beat-unknown"]

    with pytest.raises(CharacterInteractionValidationError) as exc_info:
        validate_character_interaction_dynamics(**artifacts)

    assert len(exc_info.value.issues) > 1
    assert "plot_id_mismatch" in {
        issue.code for issue in exc_info.value.issues
    }
    assert "plot_id_mismatch" in str(exc_info.value)
    assert "unknown_source_beat" in str(exc_info.value)
