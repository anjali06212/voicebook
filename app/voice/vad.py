"""Silero VAD wrapper and stateful streaming speech segmenter."""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass

import numpy as np

from app.config import get_settings
from app.logging_setup import get_logger

logger = get_logger(__name__)

SAMPLE_RATE = 16000
WINDOW_SAMPLES = 512  # 32ms at 16kHz (required by Silero VAD v5)


@dataclass(slots=True)
class VADEvent:
    """Speech boundary event produced by VADSegmenter."""

    kind: str  # "speech_start" | "speech_end"
    audio_pcm16: bytes | None = None
    probability: float = 0.0


class SileroVAD:
    """CPU-friendly Silero VAD wrapper with graceful energy fallback if offline."""

    def __init__(self, threshold: float | None = None) -> None:
        settings = get_settings()
        self.threshold = settings.vad_threshold if threshold is None else threshold
        self._model = None
        self._load_attempted = False

    def _ensure_model(self) -> None:
        if self._load_attempted:
            return
        self._load_attempted = True
        try:
            from silero_vad import load_silero_vad

            self._model = load_silero_vad()
            logger.info("Loaded Silero VAD model")
        except Exception as exc:  # pragma: no cover - depends on runtime environment
            logger.warning("Silero VAD unavailable, using RMS fallback: %s", exc)
            self._model = None

    def reset_states(self) -> None:
        """Reset internal recurrent state between calls."""
        if self._model is not None and hasattr(self._model, "reset_states"):
            self._model.reset_states()

    def speech_probability(self, pcm16_chunk: bytes) -> float:
        """Return speech probability in [0.0, 1.0] for a 512-sample 16kHz PCM16 chunk."""
        if not pcm16_chunk:
            return 0.0
        samples = np.frombuffer(pcm16_chunk, dtype=np.int16).astype(np.float32) / 32768.0
        if samples.size == 0:
            return 0.0

        self._ensure_model()
        if self._model is not None:
            import torch

            if samples.size < WINDOW_SAMPLES:
                samples = np.pad(samples, (0, WINDOW_SAMPLES - samples.size))
            elif samples.size > WINDOW_SAMPLES:
                samples = samples[:WINDOW_SAMPLES]
            tensor = torch.from_numpy(samples)
            with torch.no_grad():
                prob = float(self._model(tensor, SAMPLE_RATE).item())
            return prob

        # Lightweight RMS energy fallback when silero-vad package is absent
        rms = float(np.sqrt(np.mean(samples * samples)))
        return min(1.0, rms * 10.0)


class VADSegmenter:
    """Buffers 16kHz PCM16 frames and emits speech_start / speech_end events."""

    def __init__(
        self,
        vad: SileroVAD | None = None,
        threshold: float | None = None,
        min_silence_ms: int | None = None,
        speech_pad_ms: int | None = None,
        min_speech_ms: int = 200,
    ) -> None:
        settings = get_settings()
        resolved_threshold = settings.vad_threshold if threshold is None else threshold
        resolved_min_silence = (
            settings.vad_min_silence_ms if min_silence_ms is None else min_silence_ms
        )
        resolved_speech_pad = (
            settings.vad_speech_pad_ms if speech_pad_ms is None else speech_pad_ms
        )

        self.vad = vad or SileroVAD(threshold=resolved_threshold)
        self.threshold = resolved_threshold
        self.frame_ms = (WINDOW_SAMPLES * 1000) / SAMPLE_RATE  # 32.0 ms
        self.min_silence_frames = max(1, int(round(resolved_min_silence / self.frame_ms)))
        self.pad_frames = max(1, int(round(resolved_speech_pad / self.frame_ms)))
        self.min_speech_frames = max(1, int(round(min_speech_ms / self.frame_ms)))

        self._pre_roll: deque[bytes] = deque(maxlen=self.pad_frames)
        self._active_frames: list[bytes] = []
        self._in_speech = False
        self._silence_count = 0
        self._speech_count = 0
        self._remainder = bytearray()

    @property
    def is_speaking(self) -> bool:
        return self._in_speech

    def reset(self) -> None:
        """Reset segmenter and underlying VAD state."""
        self._pre_roll.clear()
        self._active_frames.clear()
        self._in_speech = False
        self._silence_count = 0
        self._speech_count = 0
        self._remainder.clear()
        self.vad.reset_states()

    def process_pcm16(self, pcm16_bytes: bytes) -> list[VADEvent]:
        """Consume arbitrary-length 16kHz PCM16 bytes and emit VAD boundary events."""
        events: list[VADEvent] = []
        self._remainder.extend(pcm16_bytes)
        frame_bytes = WINDOW_SAMPLES * 2  # 2 bytes per int16 sample

        while len(self._remainder) >= frame_bytes:
            frame = bytes(self._remainder[:frame_bytes])
            del self._remainder[:frame_bytes]
            prob = self.vad.speech_probability(frame)
            is_speech = prob >= self.threshold

            if not self._in_speech:
                self._pre_roll.append(frame)
                if is_speech:
                    self._in_speech = True
                    self._silence_count = 0
                    self._speech_count = 1
                    self._active_frames = list(self._pre_roll)
                    events.append(VADEvent(kind="speech_start", probability=prob))
            else:
                self._active_frames.append(frame)
                if is_speech:
                    self._silence_count = 0
                    self._speech_count += 1
                else:
                    self._silence_count += 1
                    if self._silence_count >= self.min_silence_frames:
                        utterance = b"".join(self._active_frames)
                        enough_speech = self._speech_count >= self.min_speech_frames
                        self._active_frames.clear()
                        self._in_speech = False
                        self._silence_count = 0
                        self._speech_count = 0
                        self._pre_roll.clear()
                        if enough_speech:
                            events.append(
                                VADEvent(
                                    kind="speech_end",
                                    audio_pcm16=utterance,
                                    probability=prob,
                                )
                            )
        return events

    def flush(self) -> list[VADEvent]:
        """Force-emit any active speech buffer (e.g., on disconnect)."""
        if not self._in_speech or self._speech_count < self.min_speech_frames:
            self.reset()
            return []
        utterance = b"".join(self._active_frames)
        self.reset()
        return [VADEvent(kind="speech_end", audio_pcm16=utterance, probability=1.0)]
