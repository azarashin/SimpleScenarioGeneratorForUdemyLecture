from __future__ import annotations

import json
from pathlib import Path

from pipeline.pipeline_comparison import (
    PipelineComparisonReporter,
    missing_comparison_artifacts,
    render_markdown,
)


def _write_run(root: Path, *, duplicate: bool = False, retry: bool = False) -> None:
    artifacts = root / "artifacts"
    artifacts.mkdir(parents=True)
    description = "変化A"
    events = [
        {"event_id": "event-1", "description": description},
        {"event_id": "event-2", "description": description if duplicate else "変化B"},
    ]
    section = {
        "scene_location_id": "location-1",
        "scene_type": "decision",
        "key_events": events,
        "causal_links": [
            {
                "event_id": "event-1",
                "causal_origin": "background_condition",
                "cause_event_ids": [],
            },
            {
                "event_id": "event-2",
                "causal_origin": "prior_event",
                "cause_event_ids": ["event-1"],
            },
        ],
        "participant_presence": [
            {
                "entry_explanation": "到着した",
                "scene_role": "決断する",
                "current_activity": "交渉中",
            }
        ],
        "subsections": [
            {
                "start_state": "前",
                "end_state": "後",
                "state_change": {"description": "変化"},
            }
        ],
    }
    (artifacts / "step-02-generate-outline.json").write_text(
        json.dumps({"scenario_outline": {"chapters": [{"sections": [section]}]}}),
        encoding="utf-8",
    )
    (artifacts / "step-04-generate-sections.json").write_text(
        json.dumps(
            {
                "scenario_sections": [
                    {
                        "narrative_blocks": [
                            {"type": "narration", "text": "本文"},
                            {"type": "dialogue", "text": "台詞"},
                        ],
                        "state_updates": {
                            "completed_event_ids": ["event-1", "event-2"]
                        },
                    }
                ]
            }
        ),
        encoding="utf-8",
    )
    trace = [
        {"event": "step_started", "step": "step-02", "attempt": 2 if retry else 1},
        {
            "event": "step_succeeded",
            "step": "step-02",
            "duration_ms": 10,
            "input_tokens": 20,
            "output_tokens": 30,
        },
    ]
    (root / "trace.jsonl").write_text(
        "\n".join(json.dumps(item) for item in trace), encoding="utf-8"
    )


def test_comparison_reports_quality_and_cost_deltas(tmp_path: Path) -> None:
    fixed = tmp_path / "fixed"
    beat = tmp_path / "beat"
    _write_run(fixed, duplicate=True, retry=True)
    _write_run(beat)

    report = PipelineComparisonReporter().compare(fixed, beat)

    assert report["deltas"]["values"]["duplicate_event_descriptions"] == -1
    assert report["quality_signals"]["duplicate_event_descriptions"] == "beat_first"
    assert report["quality_signals"]["retry_count"] == "beat_first"
    assert "パイプライン比較レポート" in render_markdown(report)


def test_comparison_requires_outline_and_body_artifacts(tmp_path: Path) -> None:
    fixed = tmp_path / "fixed"
    beat = tmp_path / "beat"
    fixed.mkdir()
    _write_run(beat)

    try:
        PipelineComparisonReporter().compare(fixed, beat)
    except FileNotFoundError as exc:
        assert "Outline artifact" in str(exc)
    else:
        raise AssertionError("missing artifacts must fail")


def test_incomplete_run_reports_missing_comparison_artifacts(tmp_path: Path) -> None:
    run = tmp_path / "paused"
    artifacts = run / "artifacts"
    artifacts.mkdir(parents=True)
    (artifacts / "step-00-generate-planning-input.json").write_text(
        "{}", encoding="utf-8"
    )

    assert missing_comparison_artifacts(run) == ["outline", "scenario body"]
