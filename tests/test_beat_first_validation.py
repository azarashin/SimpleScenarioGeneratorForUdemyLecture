from __future__ import annotations

import copy
import json
from pathlib import Path
from typing import Any

import pytest

from pipeline.beat_first_validation import (
    BeatFirstValidationError,
    collect_beat_first_validation_issues,
    validate_beat_first_artifacts,
)


EXAMPLES_DIR = Path(__file__).resolve().parent.parent / "examples" / "beat-first"


def _load(name: str) -> dict[str, Any]:
    return json.loads((EXAMPLES_DIR / name).read_text(encoding="utf-8"))


@pytest.fixture
def artifacts() -> dict[str, dict[str, Any]]:
    return {
        "requirements": _load("story-requirements.json"),
        "beats": _load("story-beats.reviewed.json"),
        "plot": _load("story-plot.reviewed.json"),
        "design": _load("story-design.json"),
    }


def _codes(artifacts: dict[str, dict[str, Any]]) -> set[str]:
    return {
        issue.code
        for issue in collect_beat_first_validation_issues(**artifacts)
    }


def test_golden_artifacts_pass_formal_validation(
    artifacts: dict[str, dict[str, Any]],
) -> None:
    validate_beat_first_artifacts(**artifacts)


def test_unknown_beat_reference_is_reported(
    artifacts: dict[str, dict[str, Any]],
) -> None:
    artifacts["plot"]["causal_links"][0]["effect_beat_id"] = "beat-unknown"

    issues = collect_beat_first_validation_issues(**artifacts)

    issue = next(item for item in issues if item.code == "unknown_beat_reference")
    assert issue.artifact == "story-plot"
    assert issue.path == "causal_links[0].effect_beat_id"
    assert issue.entity_id == "beat-unknown"
    assert issue.to_dict()["code"] == "unknown_beat_reference"


def test_duplicate_beat_id_is_reported(
    artifacts: dict[str, dict[str, Any]],
) -> None:
    duplicate = copy.deepcopy(artifacts["beats"]["beats"][0])
    artifacts["beats"]["beats"].append(duplicate)

    assert "duplicate_id" in _codes(artifacts)


def test_major_beat_cannot_have_parent(
    artifacts: dict[str, dict[str, Any]],
) -> None:
    artifacts["beats"]["beats"][0]["parent_major_beat_id"] = (
        "beat-collateral-signed"
    )

    assert "major_beat_has_parent" in _codes(artifacts)


def test_supporting_beat_requires_parent(
    artifacts: dict[str, dict[str, Any]],
) -> None:
    supporting = next(
        beat
        for beat in artifacts["beats"]["beats"]
        if beat["beat_level"] == "supporting"
    )
    supporting["parent_major_beat_id"] = None

    assert "supporting_beat_missing_parent" in _codes(artifacts)


def test_supporting_beat_parent_must_be_major(
    artifacts: dict[str, dict[str, Any]],
) -> None:
    supporting_beats = [
        beat
        for beat in artifacts["beats"]["beats"]
        if beat["beat_level"] == "supporting"
    ]
    supporting_beats[0]["parent_major_beat_id"] = supporting_beats[1]["beat_id"]

    assert "parent_beat_not_major" in _codes(artifacts)


def test_supporting_beat_rejects_unknown_parent(
    artifacts: dict[str, dict[str, Any]],
) -> None:
    supporting = next(
        beat
        for beat in artifacts["beats"]["beats"]
        if beat["beat_level"] == "supporting"
    )
    supporting["parent_major_beat_id"] = "beat-unknown"

    assert "unknown_parent_major_beat" in _codes(artifacts)


def test_story_requires_at_least_one_major_beat(
    artifacts: dict[str, dict[str, Any]],
) -> None:
    fallback_parent = artifacts["beats"]["beats"][0]["beat_id"]
    for beat in artifacts["beats"]["beats"]:
        beat["beat_level"] = "supporting"
        beat["parent_major_beat_id"] = fallback_parent

    assert "missing_major_beat" in _codes(artifacts)


def test_every_participant_requires_character_moment_state(
    artifacts: dict[str, dict[str, Any]],
) -> None:
    artifacts["beats"]["beats"][0]["character_states"].pop()

    assert "missing_character_moment_state" in _codes(artifacts)


def test_character_moment_state_rejects_non_participant(
    artifacts: dict[str, dict[str, Any]],
) -> None:
    state = copy.deepcopy(
        artifacts["beats"]["beats"][0]["character_states"][0]
    )
    state["character_id"] = "c-kamiya"
    artifacts["beats"]["beats"][0]["character_states"].append(state)

    assert "unexpected_character_moment_state" in _codes(artifacts)


def test_character_moment_state_rejects_duplicate_character(
    artifacts: dict[str, dict[str, Any]],
) -> None:
    artifacts["beats"]["beats"][0]["character_states"].append(
        copy.deepcopy(
            artifacts["beats"]["beats"][0]["character_states"][0]
        )
    )

    assert "duplicate_character_moment_state" in _codes(artifacts)


def test_causal_self_reference_is_reported(
    artifacts: dict[str, dict[str, Any]],
) -> None:
    artifacts["plot"]["causal_links"][0]["effect_beat_id"] = (
        artifacts["plot"]["causal_links"][0]["cause_beat_id"]
    )

    assert "causal_self_reference" in _codes(artifacts)


def test_duplicate_causal_link_is_reported(
    artifacts: dict[str, dict[str, Any]],
) -> None:
    artifacts["plot"]["causal_links"].append(
        copy.deepcopy(artifacts["plot"]["causal_links"][0])
    )

    assert "duplicate_causal_link" in _codes(artifacts)


def test_causal_cycle_is_reported(
    artifacts: dict[str, dict[str, Any]],
) -> None:
    artifacts["plot"]["causal_links"].append(
        {
            "cause_beat_id": "beat-rights-transfer-agreed",
            "effect_beat_id": "beat-cash-deadline",
            "relation": "therefore",
            "description": "invalid cycle for testing",
        }
    )

    assert "causal_cycle" in _codes(artifacts)


def test_unreachable_main_beat_is_reported(
    artifacts: dict[str, dict[str, Any]],
) -> None:
    artifacts["plot"]["causal_links"] = [
        link
        for link in artifacts["plot"]["causal_links"]
        if link["effect_beat_id"] != "beat-event-fails"
    ]

    assert "unreachable_beat" in _codes(artifacts)


def test_climax_must_be_in_main_plot(
    artifacts: dict[str, dict[str, Any]],
) -> None:
    artifacts["plot"]["main_beat_ids"].remove("beat-rights-transfer-agreed")

    codes = _codes(artifacts)

    assert "climax_not_in_main_plot" in codes
    assert "main_plot_missing_beats" in codes


def test_thread_membership_mismatch_is_reported(
    artifacts: dict[str, dict[str, Any]],
) -> None:
    company_thread = artifacts["plot"]["plot_threads"][0]
    company_thread["beat_ids"].remove("beat-cash-deadline")

    assert "thread_membership_mismatch" in _codes(artifacts)


def test_unresolved_thread_status_must_match_declared_ids(
    artifacts: dict[str, dict[str, Any]],
) -> None:
    artifacts["plot"]["plot_threads"][0]["status"] = "intentionally_unresolved"
    artifacts["plot"]["plot_threads"][0]["resolution"] = None

    assert "thread_status_mismatch" in _codes(artifacts)


def test_missing_requirement_coverage_is_reported(
    artifacts: dict[str, dict[str, Any]],
) -> None:
    artifacts["plot"]["requirement_coverage"].pop()

    assert "missing_requirement_coverage" in _codes(artifacts)


def test_unsatisfied_requirement_is_reported(
    artifacts: dict[str, dict[str, Any]],
) -> None:
    artifacts["plot"]["requirement_coverage"][0]["status"] = "unsatisfied"

    assert "requirement_unsatisfied" in _codes(artifacts)


def test_must_requirement_requires_supporting_beat(
    artifacts: dict[str, dict[str, Any]],
) -> None:
    artifacts["plot"]["requirement_coverage"][0]["satisfied_by_beat_ids"] = []

    assert "requirement_unsatisfied" in _codes(artifacts)


def test_structural_must_requirement_may_be_deferred_to_chapter_validation(
    artifacts: dict[str, dict[str, Any]],
) -> None:
    artifacts["requirements"]["requirements"].append(
        {
            "requirement_id": "req-structure-limit",
            "category": "structure",
            "obligation": "must",
            "statement": "Use at most four scenes per chapter.",
            "source": {"kind": "input", "reference": "target_length"},
        }
    )
    artifacts["plot"]["requirement_coverage"].append(
        {
            "requirement_id": "req-structure-limit",
            "satisfied_by_beat_ids": [],
            "status": "not_applicable",
            "explanation": "Validated after scenes and chapters are assembled.",
        }
    )

    assert "requirement_unsatisfied" not in _codes(artifacts)


def test_plot_design_mismatch_is_reported(
    artifacts: dict[str, dict[str, Any]],
) -> None:
    artifacts["design"]["final_state"] = "different ending"

    assert "plot_design_mismatch" in _codes(artifacts)


def test_foreshadow_payoff_must_follow_plant(
    artifacts: dict[str, dict[str, Any]],
) -> None:
    foreshadow = artifacts["design"]["foreshadowing"][0]
    foreshadow["plant_beat_id"], foreshadow["payoff_beat_id"] = (
        foreshadow["payoff_beat_id"],
        foreshadow["plant_beat_id"],
    )

    assert "invalid_foreshadow_order" in _codes(artifacts)


def test_validate_raises_error_with_all_issues(
    artifacts: dict[str, dict[str, Any]],
) -> None:
    artifacts["design"]["plot_id"] = "plot-other"
    artifacts["design"]["final_state"] = "different ending"

    with pytest.raises(BeatFirstValidationError) as caught:
        validate_beat_first_artifacts(**artifacts)

    assert len(caught.value.issues) == 2
    message = str(caught.value)
    assert "story-design.plot_id" in message
    assert "story-design.final_state" in message
