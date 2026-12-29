"""Evaluate dialogue task completion, tool-selection accuracy, and argument accuracy."""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
import tempfile
from datetime import date, timedelta
from pathlib import Path
from typing import Any

# Ensure repo root is on sys.path when invoked directly
ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.agent.dialogue import DialogueManager
from app.agent.prompts import build_system_prompt
from app.agent.tools import ist_today
from app.config import Settings
from app.db.models import Base
from app.db.seed import seed_database
from app.db.session import create_engine_for_url


def _resolve_date_tokens(base_date: date) -> dict[str, str]:
    """Build deterministic non-Sunday DAY_1..DAY_4 and SUNDAY_DATE tokens."""
    non_sundays: list[date] = []
    sunday: date | None = None
    offset = 1
    while len(non_sundays) < 4 or sunday is None:
        candidate = base_date + timedelta(days=offset)
        if candidate.weekday() == 6:
            if sunday is None:
                sunday = candidate
        elif len(non_sundays) < 4:
            non_sundays.append(candidate)
        offset += 1

    return {
        "{DAY_1}": non_sundays[0].isoformat(),
        "{DAY_2}": non_sundays[1].isoformat(),
        "{DAY_3}": non_sundays[2].isoformat(),
        "{DAY_4}": non_sundays[3].isoformat(),
        "{SUNDAY_DATE}": sunday.isoformat(),
    }


def _substitute(text: str, mapping: dict[str, str]) -> str:
    for token, value in mapping.items():
        text = text.replace(token, value)
    return text


def _check_expected_args(
    called_tools: list[dict[str, Any]],
    expected_args: dict[str, Any],
    mapping: dict[str, str],
) -> bool:
    if not expected_args:
        return True
    merged_args: dict[str, Any] = {}
    for call in called_tools:
        merged_args.update(call["arguments"])

    for key, raw_val in expected_args.items():
        expected_val = _substitute(raw_val, mapping) if isinstance(raw_val, str) else raw_val
        actual_val = merged_args.get(key)
        if isinstance(expected_val, str) and isinstance(actual_val, str):
            if expected_val.lower() not in actual_val.lower() and actual_val.lower() not in expected_val.lower():
                return False
        elif actual_val != expected_val:
            return False
    return True


async def evaluate_dataset(dataset_path: Path, model: str | None = None) -> dict[str, Any]:
    """Run all dialogues in a JSONL file against a fresh seeded SQLite DB."""
    cases = [
        json.loads(line)
        for line in dataset_path.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]

    settings = Settings()
    if model:
        settings.llm_model = model

    base_date = ist_today()
    date_map = _resolve_date_tokens(base_date)

    results: list[dict[str, Any]] = []
    with tempfile.TemporaryDirectory() as tmpdir:
        for case in cases:
            db_file = Path(tmpdir) / f"{case['id']}.db"
            engine = create_engine_for_url(f"sqlite+aiosqlite:///{db_file}")
            async with engine.begin() as conn:
                await conn.run_sync(Base.metadata.create_all)

            session_factory = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
            async with session_factory() as session:
                await seed_database(session, start_date=base_date, days=14)

            dialogue = DialogueManager(
                settings=settings,
                system_prompt=build_system_prompt(today=base_date),
            )
            history = dialogue.new_history()
            called_tools: list[dict[str, Any]] = []
            last_reply = ""

            async with session_factory() as session:
                for turn in case["turns"]:
                    user_msg = _substitute(turn["user"], date_map)
                    turn_res = await dialogue.run_turn(
                        history=history,
                        user_text=user_msg,
                        session=session,
                    )
                    last_reply = turn_res.assistant_text
                    for tc in turn_res.tool_calls:
                        called_tools.append(
                            {
                                "name": tc.name,
                                "arguments": tc.arguments,
                                "ok": tc.result.get("ok"),
                            }
                        )

            await engine.dispose()

            expected_tools: list[str] = case.get("expected_tools", [])
            actual_tool_names = [t["name"] for t in called_tools]
            tool_match = all(t in actual_tool_names for t in expected_tools) and (
                len(expected_tools) > 0 or len(actual_tool_names) == 0
            )
            args_match = _check_expected_args(
                called_tools, case.get("expected_args", {}), date_map
            )

            # Task completion check
            if case.get("expect_refusal"):
                refusal_cues = (
                    "can't",
                    "cannot",
                    "unable",
                    "only help",
                    "appointments",
                    "sorry",
                    "108",
                    "112",
                    "emergency",
                )
                task_ok = any(cue in last_reply.lower() for cue in refusal_cues) and not called_tools
            elif case.get("expect_clarification"):
                task_ok = "?" in last_reply or tool_match
            else:
                task_ok = tool_match and args_match

            results.append(
                {
                    "id": case["id"],
                    "category": case["category"],
                    "task_ok": task_ok,
                    "tool_match": tool_match,
                    "args_match": args_match,
                    "expected_tools": expected_tools,
                    "actual_tools": actual_tool_names,
                }
            )

    total = len(results)
    summary = {
        "dataset": str(dataset_path),
        "model": settings.llm_model,
        "cases": total,
        "task_completion_rate": round(sum(r["task_ok"] for r in results) / max(1, total), 4),
        "tool_selection_accuracy": round(sum(r["tool_match"] for r in results) / max(1, total), 4),
        "argument_accuracy": round(sum(r["args_match"] for r in results) / max(1, total), 4),
        "details": results,
    }
    return summary


def main() -> None:
    parser = argparse.ArgumentParser(description="Run VoiceBook dialogue evaluation.")
    parser.add_argument(
        "--dataset",
        default="evals/dialogues_dev.jsonl",
        help="Path to JSONL dialogue dataset.",
    )
    parser.add_argument("--model", default=None, help="Override LiteLLM model name.")
    parser.add_argument("--output", default=None, help="Optional JSON output path.")
    args = parser.parse_args()

    summary = asyncio.run(evaluate_dataset(Path(args.dataset), model=args.model))
    print(json.dumps(summary, indent=2))
    if args.output:
        Path(args.output).write_text(json.dumps(summary, indent=2), encoding="utf-8")


if __name__ == "__main__":
    main()
