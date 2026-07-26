from __future__ import annotations

import json
import re
import subprocess
import sys
from collections import Counter
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable


LOWER_IS_BETTER = (
    "state_change_free_sections",
    "duplicate_event_descriptions",
    "causal_gaps",
    "missing_completed_events",
    "unexpected_completed_events",
    "max_consecutive_same_scene_type",
    "max_consecutive_same_location",
    "exposition_ratio",
    "retry_count",
)


def _read_json(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def _unwrap(value: Any, key: str) -> Any:
    return value.get(key, value) if isinstance(value, dict) else value


def _normalized(value: Any) -> str:
    return re.sub(r"\s+", " ", str(value or "").strip()).casefold()


def _max_run(values: Iterable[str]) -> int:
    best = current = 0
    previous: str | None = None
    for value in values:
        current = current + 1 if value and value == previous else (1 if value else 0)
        best = max(best, current)
        previous = value
    return best


@dataclass(frozen=True)
class RunArtifacts:
    root: Path
    outline: dict[str, Any]
    sections: list[dict[str, Any]]
    scenes: list[dict[str, Any]]

    @classmethod
    def load(cls, root: Path) -> "RunArtifacts":
        artifacts = root / "artifacts"
        outline_path = artifacts / "scenario-outline.json"
        if not outline_path.exists():
            outline_path = artifacts / "step-02-generate-outline.json"
        if not outline_path.exists():
            raise FileNotFoundError(f"Outline artifact is missing in {artifacts}")
        outline = _unwrap(_read_json(outline_path), "scenario_outline")

        sections_path = artifacts / "step-04-generate-sections.json"
        if not sections_path.exists():
            raise FileNotFoundError(f"Body artifact is missing: {sections_path}")
        sections = _unwrap(_read_json(sections_path), "scenario_sections")

        scenes_path = artifacts / "story-scenes.reviewed.json"
        scenes: list[dict[str, Any]] = []
        if scenes_path.exists():
            scene_document = _unwrap(_read_json(scenes_path), "story_scenes")
            scenes = (
                scene_document.get("scenes", [])
                if isinstance(scene_document, dict)
                else scene_document
            )
        return cls(root, outline, sections, scenes)


def missing_comparison_artifacts(root: Path) -> list[str]:
    """Return artifacts that must exist before a run can be compared."""
    artifacts = root / "artifacts"
    missing: list[str] = []
    if not (
        (artifacts / "scenario-outline.json").exists()
        or (artifacts / "step-02-generate-outline.json").exists()
    ):
        missing.append("outline")
    if not (artifacts / "step-04-generate-sections.json").exists():
        missing.append("scenario body")
    return missing


class PipelineComparisonReporter:
    def compare(self, fixed_run: Path, beat_first_run: Path) -> dict[str, Any]:
        fixed = self.summarize(RunArtifacts.load(fixed_run))
        beat = self.summarize(RunArtifacts.load(beat_first_run))
        deltas = {
            key: round(beat[key] - fixed[key], 4)
            for key in sorted(set(fixed) & set(beat))
            if isinstance(fixed[key], (int, float))
            and not isinstance(fixed[key], bool)
            and isinstance(beat[key], (int, float))
        }
        signals = {
            key: self._preferred(fixed[key], beat[key])
            for key in LOWER_IS_BETTER
            if key in fixed and key in beat
        }
        wins = Counter(signals.values())
        return {
            "report_version": "1.0",
            "generated_at": datetime.now(timezone.utc).isoformat(),
            "fixed_run": fixed_run.name,
            "beat_first_run": beat_first_run.name,
            "metrics": {"fixed": fixed, "beat_first": beat},
            "deltas": {"meaning": "beat_first - fixed", "values": deltas},
            "quality_signals": signals,
            "signal_summary": {
                "fixed_wins": wins["fixed"],
                "beat_first_wins": wins["beat_first"],
                "ties": wins["tie"],
                "note": "Signals are diagnostics, not an automatic overall winner.",
            },
        }

    def summarize(self, run: RunArtifacts) -> dict[str, Any]:
        chapters = run.outline.get("chapters", [])
        outline_sections = [
            section
            for chapter in chapters
            for section in chapter.get("sections", [])
        ]
        events = [
            event
            for section in outline_sections
            for event in section.get("key_events", [])
        ]
        event_ids = [event.get("event_id") for event in events if event.get("event_id")]
        descriptions = [_normalized(event.get("description")) for event in events]
        duplicates = sum(count - 1 for count in Counter(descriptions).values() if count > 1)

        completed = [
            event_id
            for section in run.sections
            for event_id in section.get("state_updates", {}).get("completed_event_ids", [])
        ]
        completed_set, expected_set = set(completed), set(event_ids)
        causal_gaps = self._causal_gaps(outline_sections, expected_set)
        scene_types = self._scene_types(run.scenes, outline_sections)
        locations = [
            _normalized(scene.get("setting", {}).get("location"))
            if isinstance(scene.get("setting"), dict)
            else _normalized(scene.get("setting"))
            for scene in run.scenes
        ] or [_normalized(section.get("scene_location_id") or section.get("scene_location"))
              for section in outline_sections]
        blocks = [
            block
            for section in run.sections
            for block in section.get("narrative_blocks", [])
        ]
        trace = self._trace_metrics(run.root / "trace.jsonl")
        participant_records = [
            participant
            for section in outline_sections
            for participant in section.get("participant_presence", [])
        ]
        unjustified = sum(
            not all(_normalized(item.get(key)) for key in
                    ("entry_explanation", "scene_role", "current_activity"))
            for item in participant_records
        )
        state_change_free = sum(
            not section.get("subsections")
            or all(
                not _normalized(sub.get("state_change", {}).get("description"))
                or _normalized(sub.get("start_state")) == _normalized(sub.get("end_state"))
                for sub in section.get("subsections", [])
            )
            for section in outline_sections
        )
        return {
            "chapter_count": len(chapters),
            "section_count": len(outline_sections),
            "event_count": len(event_ids),
            "state_change_free_sections": state_change_free,
            "duplicate_event_descriptions": duplicates,
            "causal_gaps": causal_gaps,
            "missing_completed_events": len(expected_set - completed_set),
            "unexpected_completed_events": len(completed_set - expected_set),
            "duplicate_completed_events": len(completed) - len(completed_set),
            "scene_type_distribution": dict(sorted(Counter(scene_types).items())),
            "exposition_ratio": round(
                scene_types.count("exposition") / len(scene_types), 4
            ) if scene_types else 0.0,
            "max_consecutive_same_scene_type": _max_run(scene_types),
            "max_consecutive_same_location": _max_run(locations),
            "unique_location_count": len(set(filter(None, locations))),
            "participant_assignment_count": len(participant_records),
            "unjustified_participant_assignments": unjustified,
            "prose_characters": sum(len(block.get("text", "")) for block in blocks),
            "average_characters_per_section": round(
                sum(len(block.get("text", "")) for block in blocks)
                / max(len(run.sections), 1), 1
            ),
            "dialogue_block_count": sum(block.get("type") == "dialogue" for block in blocks),
            "narration_block_count": sum(block.get("type") == "narration" for block in blocks),
            **trace,
        }

    @staticmethod
    def _scene_types(
        scenes: list[dict[str, Any]], outline_sections: list[dict[str, Any]]
    ) -> list[str]:
        if scenes:
            return [_normalized(scene.get("scene_type")) for scene in scenes]
        return [
            _normalized(section.get("scene_type") or section.get("scene_phase") or "unknown")
            for section in outline_sections
        ]

    @staticmethod
    def _causal_gaps(sections: list[dict[str, Any]], expected: set[str]) -> int:
        seen: set[str] = set()
        gaps = 0
        for section in sections:
            for link in section.get("causal_links", []):
                causes = link.get("cause_event_ids", [])
                if link.get("causal_origin") == "prior_event" and (
                    not causes or any(cause not in seen for cause in causes)
                ):
                    gaps += 1
                event_id = link.get("event_id")
                if event_id in expected:
                    seen.add(event_id)
        return gaps

    @staticmethod
    def _trace_metrics(path: Path) -> dict[str, int]:
        totals = {
            "generation_step_count": 0,
            "retry_count": 0,
            "failure_count": 0,
            "duration_ms": 0,
            "input_tokens": 0,
            "output_tokens": 0,
        }
        if not path.exists():
            return totals
        for line in path.read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            event = json.loads(line)
            if event.get("event") == "step_started" and event.get("attempt", 1) > 1:
                totals["retry_count"] += 1
            elif event.get("event") == "step_failed":
                totals["failure_count"] += 1
            elif event.get("event") == "step_succeeded":
                totals["generation_step_count"] += 1
                for key in ("duration_ms", "input_tokens", "output_tokens"):
                    totals[key] += int(event.get(key) or 0)
        return totals

    @staticmethod
    def _preferred(fixed: float, beat: float) -> str:
        if fixed == beat:
            return "tie"
        return "beat_first" if beat < fixed else "fixed"


def render_markdown(report: dict[str, Any]) -> str:
    fixed = report["metrics"]["fixed"]
    beat = report["metrics"]["beat_first"]
    delta = report["deltas"]["values"]
    rows = [
        ("章数", "chapter_count"),
        ("節数", "section_count"),
        ("イベント数", "event_count"),
        ("状態変化なしの節", "state_change_free_sections"),
        ("重複イベント記述", "duplicate_event_descriptions"),
        ("因果参照の欠落", "causal_gaps"),
        ("本文で未完了のイベント", "missing_completed_events"),
        ("本文の文字数", "prose_characters"),
        ("同一シーン種別の最大連続数", "max_consecutive_same_scene_type"),
        ("同一場所の最大連続数", "max_consecutive_same_location"),
        ("exposition比率", "exposition_ratio"),
        ("再試行数", "retry_count"),
        ("入力トークン", "input_tokens"),
        ("出力トークン", "output_tokens"),
        ("実行時間(ms)", "duration_ms"),
    ]
    lines = [
        "# パイプライン比較レポート",
        "",
        f"- 固定構造: `{report['fixed_run']}`",
        f"- ビート先行: `{report['beat_first_run']}`",
        f"- 差分: ビート先行 - 固定構造",
        "",
        "| 指標 | 固定構造 | ビート先行 | 差分 |",
        "|---|---:|---:|---:|",
    ]
    lines.extend(
        f"| {label} | {fixed[key]} | {beat[key]} | {delta.get(key, '-')} |"
        for label, key in rows
    )
    lines += [
        "",
        "## シーン種別",
        "",
        f"- 固定構造: `{json.dumps(fixed['scene_type_distribution'], ensure_ascii=False)}`",
        f"- ビート先行: `{json.dumps(beat['scene_type_distribution'], ensure_ascii=False)}`",
        "",
        "## 判定上の注意",
        "",
        "品質シグナルは低い値を良好とする診断用です。作品の総合的な優劣を自動確定するものではありません。",
        "",
    ]
    return "\n".join(lines)


def run_pipeline(config: Path, input_path: Path, run_id: str) -> None:
    subprocess.run(
        [
            sys.executable,
            "run_pipeline.py",
            "--config",
            str(config),
            "--input",
            str(input_path),
            "--run-id",
            run_id,
        ],
        check=True,
    )
