from __future__ import annotations

import argparse
import json
from datetime import datetime
from pathlib import Path

from pipeline.config import load_config
from pipeline.pipeline_comparison import (
    PipelineComparisonReporter,
    missing_comparison_artifacts,
    render_markdown,
    run_pipeline,
)


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Run and compare fixed-structure and beat-first pipelines"
    )
    parser.add_argument("--input", type=Path, default=Path("examples/input.json"))
    parser.add_argument("--fixed-config", type=Path)
    parser.add_argument("--beat-first-config", type=Path)
    parser.add_argument("--fixed-run", type=Path)
    parser.add_argument("--beat-first-run", type=Path)
    parser.add_argument("--comparison-id")
    parser.add_argument("--output-root", type=Path, default=Path("output/comparisons"))
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    comparison_id = args.comparison_id or datetime.now().strftime(
        "comparison-%Y%m%d-%H%M%S"
    )
    existing = bool(args.fixed_run or args.beat_first_run)
    configured = bool(args.fixed_config or args.beat_first_config)
    if existing == configured:
        raise ValueError(
            "Specify either both run directories or both configuration files."
        )

    if existing:
        if not args.fixed_run or not args.beat_first_run:
            raise ValueError("--fixed-run and --beat-first-run must be specified together.")
        fixed_run, beat_run = args.fixed_run, args.beat_first_run
    else:
        if not args.fixed_config or not args.beat_first_config:
            raise ValueError(
                "--fixed-config and --beat-first-config must be specified together."
            )
        fixed_cfg = load_config(args.fixed_config)
        beat_cfg = load_config(args.beat_first_config)
        if fixed_cfg.beat_first_outline.enabled:
            raise ValueError("The fixed configuration enables beat-first mode.")
        if not beat_cfg.beat_first_outline.enabled:
            raise ValueError("The beat-first configuration does not enable beat-first mode.")
        fixed_id = f"{comparison_id}-fixed"
        beat_id = f"{comparison_id}-beat-first"
        run_pipeline(args.fixed_config, args.input, fixed_id)
        run_pipeline(args.beat_first_config, args.input, beat_id)
        fixed_run = Path(fixed_cfg.output_root) / fixed_id
        beat_run = Path(beat_cfg.output_root) / beat_id

    incomplete = {
        "fixed": missing_comparison_artifacts(fixed_run),
        "beat-first": missing_comparison_artifacts(beat_run),
    }
    incomplete = {key: value for key, value in incomplete.items() if value}
    if incomplete:
        print("\nComparison deferred: one or more runs are not complete.")
        for mode, missing in incomplete.items():
            print(f"- {mode}: missing {', '.join(missing)}")
        if configured:
            print(
                "Review the artifact(s) shown above, then run the same "
                "compare_pipeline_modes.py command again."
            )
        else:
            print(
                "Complete the specified run(s) with run_pipeline.py, then rerun "
                "this comparison command."
            )
        return

    report = PipelineComparisonReporter().compare(fixed_run, beat_run)
    destination = args.output_root / comparison_id
    destination.mkdir(parents=True, exist_ok=False)
    json_path = destination / "comparison-report.json"
    markdown_path = destination / "comparison-report.md"
    json_path.write_text(
        json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    markdown_path.write_text(render_markdown(report), encoding="utf-8")
    print(f"Comparison JSON: {json_path}")
    print(f"Comparison Markdown: {markdown_path}")


if __name__ == "__main__":
    main()
