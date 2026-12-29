"""Langfuse observability wrapper with graceful no-op fallback."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

from app.config import Settings
from app.logging_setup import get_logger

logger = get_logger(__name__)


@dataclass
class TurnTrace:
    """Tracks per-stage latency spans and token counts for a single conversational turn."""

    call_id: str
    turn_id: str
    model: str
    _trace: Any = None
    stages_ms: dict[str, float] = field(default_factory=dict)
    prompt_tokens: int = 0
    completion_tokens: int = 0

    def record_stage(
        self,
        stage: str,
        duration_ms: float,
        metadata: dict[str, Any] | None = None,
    ) -> None:
        """Record a latency span (`vad`, `stt`, `llm_ttft`, `tts_ttfa`, `total_e2e`)."""
        rounded = round(float(duration_ms), 2)
        self.stages_ms[stage] = rounded
        if self._trace is not None:
            try:
                end = datetime.now(UTC)
                self._trace.span(
                    name=stage,
                    end_time=end,
                    metadata={"duration_ms": rounded, **(metadata or {})},
                )
            except Exception as exc:  # pragma: no cover - external SDK safety
                logger.debug("Langfuse span error: %s", exc)

    def record_generation(
        self,
        model: str,
        prompt_tokens: int,
        completion_tokens: int,
        output_text: str,
    ) -> None:
        """Record LLM token usage on the trace."""
        self.prompt_tokens += int(prompt_tokens)
        self.completion_tokens += int(completion_tokens)
        if self._trace is not None:
            try:
                self._trace.generation(
                    name="llm_turn",
                    model=model,
                    output=output_text,
                    usage={
                        "input": prompt_tokens,
                        "output": completion_tokens,
                        "total": prompt_tokens + completion_tokens,
                    },
                )
            except Exception as exc:  # pragma: no cover
                logger.debug("Langfuse generation error: %s", exc)

    def finish(self, output: str = "") -> None:
        """Update trace output when turn completes."""
        if self._trace is not None:
            try:
                self._trace.update(
                    output=output,
                    metadata={
                        "stages_ms": self.stages_ms,
                        "prompt_tokens": self.prompt_tokens,
                        "completion_tokens": self.completion_tokens,
                    },
                )
            except Exception as exc:  # pragma: no cover
                logger.debug("Langfuse trace finish error: %s", exc)


class LangfuseObserver:
    """Thin Langfuse client wrapper that becomes a silent no-op if keys are missing."""

    def __init__(self, settings: Settings) -> None:
        self._client = None
        if settings.langfuse_public_key and settings.langfuse_secret_key:
            try:
                from langfuse import Langfuse

                self._client = Langfuse(
                    public_key=settings.langfuse_public_key,
                    secret_key=settings.langfuse_secret_key,
                    host=settings.langfuse_host,
                )
                logger.info("Langfuse observability enabled")
            except Exception as exc:  # pragma: no cover
                logger.warning("Langfuse init failed; running in no-op mode: %s", exc)
                self._client = None

    @property
    def enabled(self) -> bool:
        return self._client is not None

    def start_turn(
        self,
        call_id: str,
        turn_id: str,
        model: str,
        user_text: str = "",
    ) -> TurnTrace:
        """Create a TurnTrace bound to Langfuse if configured."""
        trace_obj = None
        if self._client is not None:
            try:
                trace_obj = self._client.trace(
                    name="voicebook_turn",
                    session_id=call_id,
                    id=f"{call_id}_{turn_id}",
                    input=user_text,
                    metadata={"call_id": call_id, "turn_id": turn_id, "model": model},
                )
            except Exception as exc:  # pragma: no cover
                logger.debug("Langfuse trace start error: %s", exc)
        return TurnTrace(call_id=call_id, turn_id=turn_id, model=model, _trace=trace_obj)

    def flush(self) -> None:
        """Flush buffered Langfuse events."""
        if self._client is not None:
            try:
                self._client.flush()
            except Exception as exc:  # pragma: no cover
                logger.debug("Langfuse flush error: %s", exc)
