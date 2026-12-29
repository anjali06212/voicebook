"""Evaluate STT Word Error Rate (WER) and slot extraction accuracy on audio clips."""

from __future__ import annotations

import argparse
import asyncio
import json
import re
import sys
import wave
from pathlib import Path
from typing import Any

import numpy as np

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from app.config import Settings
from app.voice.stt import create_stt_provider

SERVICE_SYNONYMS = {
    "general consultation": "General Consultation",
    "general": "General Consultation",
    "dermatology consultation": "Dermatology Consultation",
    "dermatology": "Dermatology Consultation",
    "pediatrics consultation": "Pediatrics Consultation",
    "pediatrics": "Pediatrics Consultation",
    "cardiology consultation": "Cardiology Consultation",
    "cardiology": "Cardiology Consultation",
    "routine health checkup": "Routine Health Checkup",
    "health checkup": "Routine Health Checkup",
}


def compute_wer(reference: str, hypothesis: str) -> float:
    """Compute Word Error Rate via Levenshtein word edit distance."""
    ref_words = re.findall(r"[a-z0-9']+", reference.lower())
    hyp_words = re.findall(r"[a-z0-9']+", hypothesis.lower())
    if not ref_words:
        return 0.0 if not hyp_words else 1.0

    dp = [[0] * (len(hyp_words) + 1) for _ in range(len(ref_words) + 1)]
    for i in range(len(ref_words) + 1):
        dp[i][0] = i
    for j in range(len(hyp_words) + 1):
        dp[0][j] = j

    for i in range(1, len(ref_words) + 1):
        for j in range(1, len(hyp_words) + 1):
            cost = 0 if ref_words[i - 1] == hyp_words[j - 1] else 1
            dp[i][j] = min(
                dp[i - 1][j] + 1,
                dp[i][j - 1] + 1,
                dp[i - 1][j - 1] + cost,
            )
    return dp[-1][-1] / len(ref_words)


def extract_slots(transcript: str) -> dict[str, str | None]:
    """Extract canonical service and time slots from transcribed speech."""
    lower = transcript.lower()
    found_service = None
    for key, canonical in SERVICE_SYNONYMS.items():
        if key in lower:
            found_service = canonical
            break

    time_match = re.search(r"\b(\d{1,2}(?::\d{2})?\s*(?:am|pm)?)\b", lower)
    found_time = time_match.group(1).strip() if time_match else None
    return {"service": found_service, "time": found_time}


def _read_wav_pcm16(path: Path) -> tuple[bytes, int]:
    with wave.open(str(path), "rb") as wf:
        rate = wf.getframerate()
        channels = wf.getnchannels()
        frames = wf.readframes(wf.getnframes())
    if channels > 1:
        arr = np.frombuffer(frames, dtype=np.int16).reshape(-1, channels)
        frames = arr.mean(axis=1).astype(np.int16).tobytes()
    return frames, rate


async def run_speech_eval(manifest_path: Path, provider: str | None = None) -> dict[str, Any]:
    """Evaluate STT accuracy against a JSONL manifest of audio clips."""
    settings = Settings()
    if provider:
        settings.stt_provider = provider  # type: ignore[assignment]
    stt = create_stt_provider(settings)

    entries = [
        json.loads(line)
        for line in manifest_path.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]

    wers: list[float] = []
    slot_hits = 0
    slot_total = 0
    details: list[dict[str, Any]] = []

    for item in entries:
        audio_path = Path(item["audio_path"])
        pcm16, sample_rate = _read_wav_pcm16(audio_path)
        res = await stt.transcribe(pcm16, sample_rate=sample_rate)
        wer = compute_wer(item["reference_text"], res.text)
        wers.append(wer)

        extracted = extract_slots(res.text)
        expected_service = item.get("expected_service")
        if expected_service:
            slot_total += 1
            if extracted["service"] == expected_service:
                slot_hits += 1

        details.append(
            {
                "audio_path": str(audio_path),
                "reference": item["reference_text"],
                "hypothesis": res.text,
                "wer": round(wer, 4),
                "latency_ms": res.latency_ms,
                "extracted_slots": extracted,
            }
        )

    return {
        "provider": settings.stt_provider,
        "clips_evaluated": len(details),
        "avg_wer": round(sum(wers) / max(1, len(wers)), 4),
        "slot_extraction_accuracy": round(slot_hits / max(1, slot_total), 4) if slot_total else None,
        "details": details,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="Run VoiceBook speech WER and slot eval.")
    parser.add_argument(
        "--manifest",
        required=True,
        help="Path to JSONL manifest with {audio_path, reference_text, expected_service}.",
    )
    parser.add_argument("--provider", choices=["faster_whisper", "deepgram"], default=None)
    args = parser.parse_args()

    report = asyncio.run(run_speech_eval(Path(args.manifest), provider=args.provider))
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
