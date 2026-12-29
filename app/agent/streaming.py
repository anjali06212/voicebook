"""Sentence-level LLM -> TTS streaming chunker and barge-in cancellation."""

from __future__ import annotations

import asyncio
import re
import time
from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import dataclass

from app.voice.tts import BaseTTS

# Split on sentence-ending punctuation followed by whitespace, avoiding common honorifics.
_ABBREVIATIONS = ("dr.", "mr.", "mrs.", "ms.", "st.", "etc.", "e.g.", "i.e.")
_SENTENCE_END_RE = re.compile(r"([.!?]+)(?=\s|$)")
_FIRST_CLAUSE_RE = re.compile(r"([.!?]+|[,;:])(?=\s|$)")


def _ends_with_abbreviation(text: str) -> bool:
    if not text:
        return False
    last_word = text.rsplit(maxsplit=1)[-1].lower()
    return last_word in _ABBREVIATIONS


class SentenceChunker:
    """Buffers streaming text tokens and emits speakable sentence/clause chunks."""

    def __init__(self, min_chars: int = 12, first_clause_chars: int = 40) -> None:
        self.min_chars = min_chars
        self.first_clause_chars = first_clause_chars
        self._buffer = ""
        self._emitted_first = False

    def feed(self, delta: str) -> list[str]:
        """Append a text delta and return any complete sentences or initial clause ready for TTS."""
        if not delta:
            return []
        self._buffer += delta
        sentences: list[str] = []
        search_pos = 0

        while True:
            pattern = _SENTENCE_END_RE if self._emitted_first else _FIRST_CLAUSE_RE
            match = pattern.search(self._buffer, pos=search_pos)
            if match is None:
                break
            end_idx = match.end()
            punct = match.group(1)
            candidate = self._buffer[:end_idx].strip()

            if punct in (",", ";", ":"):
                if len(candidate) <= self.first_clause_chars or _ends_with_abbreviation(
                    candidate.rstrip(",;:")
                ):
                    search_pos = end_idx
                    continue
            elif len(candidate) < self.min_chars or _ends_with_abbreviation(candidate):
                search_pos = end_idx
                continue

            sentences.append(candidate)
            self._emitted_first = True
            self._buffer = self._buffer[end_idx:].lstrip()
            search_pos = 0

        return sentences

    def flush(self) -> str | None:
        """Flush any remaining buffered text at the end of the LLM response."""
        remaining = self._buffer.strip()
        self._buffer = ""
        if remaining:
            self._emitted_first = True
        return remaining or None


@dataclass(slots=True)
class StreamingSynthesisStats:
    """Metrics from streaming sentences to TTS."""

    tts_ttfa_ms: float | None = None
    total_audio_bytes: int = 0
    sentences_spoken: int = 0
    cancelled: bool = False


async def stream_sentences_to_tts(
    sentence_stream: AsyncIterator[str],
    tts: BaseTTS,
    on_audio_chunk: Callable[[bytes], Awaitable[None]],
    cancel_event: asyncio.Event | None = None,
    turn_start_perf: float | None = None,
    on_sentence_start: Callable[[str], Awaitable[None]] | None = None,
    on_sentence_end: Callable[[str, bool], Awaitable[None]] | None = None,
) -> StreamingSynthesisStats:
    """Stream each sentence through TTS and forward audio bytes until done or cancelled."""
    stats = StreamingSynthesisStats()
    t0 = turn_start_perf if turn_start_perf is not None else time.perf_counter()

    async for sentence in sentence_stream:
        if cancel_event is not None and cancel_event.is_set():
            stats.cancelled = True
            break

        cleaned = sentence.strip()
        if not cleaned:
            continue

        stats.sentences_spoken += 1
        if on_sentence_start is not None:
            await on_sentence_start(cleaned)

        sentence_cancelled = False
        async for audio_chunk in tts.synthesize_stream(cleaned, cancel_event=cancel_event):
            if cancel_event is not None and cancel_event.is_set():
                stats.cancelled = True
                sentence_cancelled = True
                break
            if audio_chunk:
                if stats.tts_ttfa_ms is None:
                    stats.tts_ttfa_ms = round((time.perf_counter() - t0) * 1000.0, 2)
                stats.total_audio_bytes += len(audio_chunk)
                await on_audio_chunk(audio_chunk)

        if on_sentence_end is not None:
            await on_sentence_end(cleaned, sentence_cancelled)
        if sentence_cancelled:
            return stats

    return stats
