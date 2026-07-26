from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from pipeline.beat_first_validation import (
    BeatFirstValidationError,
    validate_interpolated_story_beats,
    validate_major_beat_spine,
    validate_story_causal_gaps,
)


EXAMPLES_DIR = Path(__file__).resolve().parent.parent / "examples" / "beat-first"


def _load(name: str) -> dict[str, Any]:
    return json.loads((EXAMPLES_DIR / name).read_text(encoding="utf-8"))


def _major_beats() -> dict[str, Any]:
    beats = _load("story-beats.reviewed.json")
    beats["beats"] = [
        beat for beat in beats["beats"] if beat["beat_level"] == "major"
    ]
    return beats


def _codes(error: BeatFirstValidationError) -> set[str]:
    return {issue.code for issue in error.issues}


def test_golden_causal_gap_audit_and_interpolation_are_valid() -> None:
    major_beats = _major_beats()
    causal_gaps = _load("story-causal-gaps.json")
    interpolated = _load("story-beats.reviewed.json")

    validate_major_beat_spine(major_beats)
    validate_story_causal_gaps(
        major_beats=major_beats,
        causal_gaps=causal_gaps,
    )
    validate_interpolated_story_beats(
        major_beats=major_beats,
        causal_gaps=causal_gaps,
        interpolated_beats=interpolated,
    )


def test_major_spine_rejects_supporting_beat() -> None:
    beats = _load("story-beats.reviewed.json")

    with pytest.raises(BeatFirstValidationError) as caught:
        validate_major_beat_spine(beats)

    assert "major_spine_contains_supporting_beat" in _codes(caught.value)


def test_causal_gap_audit_requires_every_adjacent_pair() -> None:
    major_beats = _major_beats()
    causal_gaps = _load("story-causal-gaps.json")
    causal_gaps["transition_assessments"].pop()

    with pytest.raises(BeatFirstValidationError) as caught:
        validate_story_causal_gaps(
            major_beats=major_beats,
            causal_gaps=causal_gaps,
        )

    assert "transition_assessment_count_mismatch" in _codes(caught.value)


def test_gap_assessment_requires_repair_data() -> None:
    major_beats = _major_beats()
    causal_gaps = _load("story-causal-gaps.json")
    assessment = causal_gaps["transition_assessments"][0]
    assessment["gap_id"] = None
    assessment["gap_types"] = []
    assessment["missing_preconditions"] = []
    assessment["supporting_beat_proposals"] = []

    with pytest.raises(BeatFirstValidationError) as caught:
        validate_story_causal_gaps(
            major_beats=major_beats,
            causal_gaps=causal_gaps,
        )

    assert {
        "gap_missing_id",
        "gap_missing_type",
        "gap_missing_precondition",
        "gap_missing_proposal",
    } <= _codes(caught.value)


def test_interpolation_preserves_major_beat_spine() -> None:
    major_beats = _major_beats()
    causal_gaps = _load("story-causal-gaps.json")
    interpolated = _load("story-beats.reviewed.json")
    first_major = next(
        beat for beat in interpolated["beats"] if beat["beat_level"] == "major"
    )
    first_major["goal"] = "changed during interpolation"

    with pytest.raises(BeatFirstValidationError) as caught:
        validate_interpolated_story_beats(
            major_beats=major_beats,
            causal_gaps=causal_gaps,
            interpolated_beats=interpolated,
        )

    assert "major_beat_spine_changed" in _codes(caught.value)


def test_interpolation_rejects_unknown_source_gap() -> None:
    major_beats = _major_beats()
    causal_gaps = _load("story-causal-gaps.json")
    interpolated = _load("story-beats.reviewed.json")
    supporting = next(
        beat
        for beat in interpolated["beats"]
        if beat["beat_level"] == "supporting"
    )
    supporting["source_gap_ids"] = ["gap-unknown"]

    with pytest.raises(BeatFirstValidationError) as caught:
        validate_interpolated_story_beats(
            major_beats=major_beats,
            causal_gaps=causal_gaps,
            interpolated_beats=interpolated,
        )

    assert "unknown_source_gap" in _codes(caught.value)


def test_interpolation_requires_every_gap_to_be_filled() -> None:
    major_beats = _major_beats()
    causal_gaps = _load("story-causal-gaps.json")
    interpolated = _load("story-beats.reviewed.json")
    missing_gap_id = "gap-collateral-to-failure"
    interpolated["beats"] = [
        beat
        for beat in interpolated["beats"]
        if missing_gap_id not in beat["source_gap_ids"]
    ]

    with pytest.raises(BeatFirstValidationError) as caught:
        validate_interpolated_story_beats(
            major_beats=major_beats,
            causal_gaps=causal_gaps,
            interpolated_beats=interpolated,
        )

    assert "unfilled_causal_gap" in _codes(caught.value)
