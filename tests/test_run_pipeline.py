from __future__ import annotations

from argparse import Namespace

from pipeline.engine import PipelineStepError
from run_pipeline import build_resume_command


def test_pipeline_step_error_preserves_legacy_message_and_failure_fields() -> None:
    error = PipelineStepError(
        failed_step="step-04-review-sections",
        reason="review failed",
        attempts=5,
        retry_phase="fallback",
        state_path="output/run/run-state.json",
        trace_path="output/run/trace.jsonl",
    )

    assert error.failed_step == "step-04-review-sections"
    assert error.reason == "review failed"
    assert "Step failed: step-04-review-sections" in str(error)
    assert "Attempts: 5" in str(error)


def test_resume_command_preserves_cli_inputs_and_uses_failed_step() -> None:
    args = Namespace(
        config="examples/pipeline.openai.config.json",
        input="examples/compile idea.txt",
        run_id="compile",
        from_step="step-04-generate-sections",
        force=False,
    )

    command = build_resume_command(args, "step-04-review-sections")

    assert command == (
        'python run_pipeline.py --config examples/pipeline.openai.config.json '
        '--input "examples/compile idea.txt" --run-id compile '
        "--from-step step-04-review-sections"
    )


def test_resume_command_uses_resolved_generated_run_id_and_preserves_force() -> None:
    args = Namespace(
        config="examples/pipeline.config.json",
        input="examples/input.json",
        run_id=None,
        from_step=None,
        force=True,
    )

    command = build_resume_command(
        args,
        "step-02-review-outline",
        run_id="run-20260725-120000",
    )

    assert "--run-id run-20260725-120000" in command
    assert command.endswith("--from-step step-02-review-outline --force")
