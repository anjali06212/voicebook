"""Measure p50 and p95 latencies across 50+ turns (STT, LLM TTFT, TTS TTFA, Total E2E)."""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

import numpy as np
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from app.agent.dialogue import DialogueManager
from app.agent.prompts import build_system_prompt
from app.agent.streaming import stream_sentences_to_tts
from app.agent.tools import ist_today
from app.config import Settings
from app.db.models import Base
from app.db.seed import seed_database
from app.db.session import create_engine_for_url
from app.voice.stt import create_stt_provider
from app.voice.tts import create_tts_provider

SAMPLE_PROMPTS = [
    "What are your clinic hours?",
    "Where is CarePlus Clinic located and what payment methods do you accept?",
    "How much does a General Consultation cost?",
    "Can I check Dermatology Consultation availability tomorrow?",
    "Do you have Cardiology Consultation openings?",
]


def percentile(values: list[float], p: float) -> float | None:
    if not values:
        return None
    return round(float(np.percentile(values, p)), 2)


async def _measure_turn(
    prompt: str,
    dialogue: DialogueManager,
    factory: async_sessionmaker[AsyncSession],
    stt: Any,
    tts: Any,
    dummy_pcm16: bytes,
) -> tuple[float | None, float | None, float | None, float]:
    t0 = time.perf_counter()
    stt_ms: float | None = None

    if stt is not None:
        stt_res = await stt.transcribe(dummy_pcm16)
        stt_ms = stt_res.latency_ms

    history = dialogue.new_history()
    sentence_queue: asyncio.Queue[str | None] = asyncio.Queue()

    async def on_sentence(sentence: str) -> None:
        await sentence_queue.put(sentence)

    async def sentence_iter():
        while True:
            item = await sentence_queue.get()
            if item is None:
                break
            yield item

    async def discard_audio(_chunk: bytes) -> None:
        return None

    tts_task = None
    if tts is not None:
        tts_task = asyncio.create_task(
            stream_sentences_to_tts(
                sentence_stream=sentence_iter(),
                tts=tts,
                on_audio_chunk=discard_audio,
                turn_start_perf=t0,
            )
        )

    async with factory() as session:
        try:
            turn_res = await dialogue.run_turn(
                history=history,
                user_text=prompt,
                session=session,
                on_sentence=on_sentence if tts is not None else None,
                stream=True,
            )
        finally:
            await sentence_queue.put(None)

    tts_ttfa_ms: float | None = None
    if tts_task is not None:
        tts_stats = await tts_task
        tts_ttfa_ms = tts_stats.tts_ttfa_ms

    e2e_ms = round((time.perf_counter() - t0) * 1000.0, 2)
    return stt_ms, turn_res.llm_ttft_ms, tts_ttfa_ms, e2e_ms


async def run_latency_benchmark(
    num_turns: int = 50,
    with_stt: bool = False,
    with_tts: bool = True,
) -> dict[str, Any]:
    """Run N live turns against the configured pipeline and compute p50/p95 latencies."""
    settings = Settings()
    dialogue = DialogueManager(settings=settings, system_prompt=build_system_prompt())
    stt = create_stt_provider(settings) if with_stt else None
    tts = create_tts_provider(settings) if with_tts else None

    stt_latencies: list[float] = []
    llm_ttfts: list[float] = []
    tts_ttfas: list[float] = []
    e2e_latencies: list[float] = []

    # 1.5s silent 16kHz PCM16 sample only used if --with-stt is passed without audio files
    dummy_pcm16 = b"\x00\x00" * 24000

    with tempfile.TemporaryDirectory() as tmpdir:
        db_file = Path(tmpdir) / "latency_eval.db"
        engine = create_engine_for_url(f"sqlite+aiosqlite:///{db_file}")
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        factory = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
        async with factory() as session:
            await seed_database(session, start_date=ist_today(), days=14)

        for idx in range(num_turns):
            prompt = SAMPLE_PROMPTS[idx % len(SAMPLE_PROMPTS)]
            stt_ms, ttft_ms, ttfa_ms, e2e_ms = await _measure_turn(
                prompt=prompt,
                dialogue=dialogue,
                factory=factory,
                stt=stt,
                tts=tts,
                dummy_pcm16=dummy_pcm16,
            )
            if stt_ms is not None:
                stt_latencies.append(stt_ms)
            if ttft_ms is not None:
                llm_ttfts.append(ttft_ms)
            if ttfa_ms is not None:
                tts_ttfas.append(ttfa_ms)
            e2e_latencies.append(e2e_ms)

        await engine.dispose()

    return {
        "turns": num_turns,
        "llm_model": settings.llm_model,
        "stt_provider": settings.stt_provider if with_stt else "skipped",
        "tts_provider": settings.tts_provider if with_tts else "skipped",
        "metrics_ms": {
            "stt": {"p50": percentile(stt_latencies, 50), "p95": percentile(stt_latencies, 95)},
            "llm_ttft": {"p50": percentile(llm_ttfts, 50), "p95": percentile(llm_ttfts, 95)},
            "tts_ttfa": {"p50": percentile(tts_ttfas, 50), "p95": percentile(tts_ttfas, 95)},
            "total_e2e": {"p50": percentile(e2e_latencies, 50), "p95": percentile(e2e_latencies, 95)},
        },
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="Run VoiceBook latency benchmark (50+ turns).")
    parser.add_argument("--turns", type=int, default=50, help="Number of turns to measure.")
    parser.add_argument("--with-stt", action="store_true", help="Include STT stage timing.")
    parser.add_argument("--no-tts", action="store_true", help="Skip TTS synthesis timing.")
    args = parser.parse_args()

    report = asyncio.run(
        run_latency_benchmark(
            num_turns=args.turns,
            with_stt=args.with_stt,
            with_tts=not args.no_tts,
        )
    )
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
