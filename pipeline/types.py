from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass(slots=True)
class StepResult:
    output: dict[str, Any]
    prompt: str | None = None
    prompt_version: str | None = None
    prompt_hash: str | None = None
    model: str | None = None
    temperature: float | None = None
    input_tokens: int | None = None
    output_tokens: int | None = None
    metadata: dict[str, Any] = field(default_factory=dict)


@dataclass(slots=True)
class StepContext:
    run_id: str
    config: "AppConfig"
    artifacts_dir: str
    state_store: "RunStateStore"
    trace_logger: "TraceLogger"
    shared_data: dict[str, Any]
    text_generation_provider: "TextGenerationProvider"
    image_generation_provider: "ImageGenerationProvider"
    force: bool = False
    paused_after_step: str | None = None


class Step:
    name: str
    schema_name: str | None = None
    input_keys: tuple[str, ...] = ()

    def artifact_filename(self) -> str:
        return f"{self.name}.json"

    def artifact_payload(self, output: dict[str, Any]) -> Any:
        return output

    def restore_artifact(self, payload: Any) -> dict[str, Any]:
        if not isinstance(payload, dict):
            raise ValueError(f"Artifact for {self.name} must be a JSON object")
        return payload

    def supplementary_artifacts(self, output: dict[str, Any]) -> dict[str, Any]:
        return {}

    def prepare_context(self, context: StepContext) -> None:
        """Restore or prepare inputs before schema validation when needed."""

    def run(self, context: StepContext) -> StepResult:
        raise NotImplementedError

    def run_with_prompt_revision(
        self, context: StepContext, failure_reason: str
    ) -> StepResult:
        """Retry with a corrected prompt. Override in model-backed steps."""
        return self.run(context)

    def run_fallback(self, context: StepContext, failure_reason: str) -> StepResult:
        """Produce the final fallback result. Override for deterministic fallback behavior."""
        return self.run(context)

    def retry_phase_for_error(self, error: Exception) -> str | None:
        """Optionally route an error directly to a compatible retry phase."""
        return None

    def requires_review_after_success(self, context: StepContext) -> bool:
        """Return whether the pipeline must stop for human review after this step."""
        return False


from .config import AppConfig  # noqa: E402
from .state import RunStateStore  # noqa: E402
from .trace import TraceLogger  # noqa: E402
from .text_generation import TextGenerationProvider  # noqa: E402
from .image_generation import ImageGenerationProvider  # noqa: E402
