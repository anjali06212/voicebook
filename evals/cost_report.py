"""Compute estimated cost per 100 calls from structured JSON logs or Langfuse exports."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any

# Published reference USD rates per 1M tokens (override via CLI flags if needed)
DEFAULT_PRICING_PER_1M: dict[str, tuple[float, float]] = {
    "gemini/gemini-2.5-flash": (0.15, 0.60),
    "openai/gpt-4o-mini": (0.15, 0.60),
    "anthropic/claude-3-5-haiku-latest": (0.80, 4.00),
}


def compute_cost_from_logs(
    log_path: Path,
    input_price_per_1m: float | None = None,
    output_price_per_1m: float | None = None,
    stt_cost_per_min: float = 0.0,
    avg_audio_sec_per_turn: float = 4.0,
) -> dict[str, Any]:
    """Parse JSON log lines containing token usage and project cost per 100 calls."""
    calls: set[str] = set()
    turns = 0
    total_prompt_tokens = 0
    total_completion_tokens = 0
    model_seen = "gemini/gemini-2.5-flash"

    for raw_line in log_path.read_text(encoding="utf-8").splitlines():
        raw_line = raw_line.strip()
        if not raw_line:
            continue
        try:
            record = json.loads(raw_line)
        except json.JSONDecodeError:
            continue

        if "prompt_tokens" in record or "completion_tokens" in record:
            turns += 1
            if record.get("call_id"):
                calls.add(str(record["call_id"]))
            total_prompt_tokens += int(record.get("prompt_tokens", 0) or 0)
            total_completion_tokens += int(record.get("completion_tokens", 0) or 0)
            if record.get("model"):
                model_seen = str(record["model"])

    in_rate, out_rate = DEFAULT_PRICING_PER_1M.get(model_seen, (0.15, 0.60))
    if input_price_per_1m is not None:
        in_rate = input_price_per_1m
    if output_price_per_1m is not None:
        out_rate = output_price_per_1m

    llm_cost_usd = (
        (total_prompt_tokens / 1_000_000.0) * in_rate
        + (total_completion_tokens / 1_000_000.0) * out_rate
    )
    audio_minutes = (turns * avg_audio_sec_per_turn) / 60.0
    stt_cost_usd = audio_minutes * stt_cost_per_min
    total_cost_usd = llm_cost_usd + stt_cost_usd

    num_calls = max(1, len(calls)) if calls else max(1, turns // 4 or 1)
    cost_per_100_calls = (total_cost_usd / num_calls) * 100.0

    return {
        "log_file": str(log_path),
        "model": model_seen,
        "observed_calls": len(calls),
        "observed_turns": turns,
        "prompt_tokens": total_prompt_tokens,
        "completion_tokens": total_completion_tokens,
        "observed_total_cost_usd": round(total_cost_usd, 6),
        "estimated_cost_per_100_calls_usd": round(cost_per_100_calls, 4),
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="Compute VoiceBook cost per 100 calls from logs.")
    parser.add_argument("--log-file", required=True, help="Path to structured JSON log file.")
    parser.add_argument("--in-per-1m", type=float, default=None, help="Input USD per 1M tokens.")
    parser.add_argument("--out-per-1m", type=float, default=None, help="Output USD per 1M tokens.")
    parser.add_argument(
        "--stt-per-min",
        type=float,
        default=0.0,
        help="Optional hosted STT cost in USD/min (0.0 for local faster-whisper).",
    )
    args = parser.parse_args()

    report = compute_cost_from_logs(
        Path(args.log_file),
        input_price_per_1m=args.in_per_1m,
        output_price_per_1m=args.out_per_1m,
        stt_cost_per_min=args.stt_per_min,
    )
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
