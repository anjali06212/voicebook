"""Speech-to-Text (STT) provider abstraction with Faster-Whisper and Deepgram."""

from __future__ import annotations

import asyncio
import io
import time
import wave
from abc import ABC, abstractmethod
from dataclasses import dataclass

import httpx
import numpy as np

from app.config import Settings
from app.logging_setup import get_logger

logger = get_logger(__name__)


@dataclass(slots=True)
class STTResult:
    """Normalized transcription output."""

    text: str
    language: str = "en"
    confidence: float | None = None
    latency_ms: float = 0.0
    provider: str = "unknown"


class BaseSTT(ABC):
    """Abstract STT provider interface."""

    @abstractmethod
    async def transcribe(self, audio_pcm16: bytes, sample_rate: int = 16000) -> STTResult:
        """Transcribe raw 16-bit little-endian mono PCM audio."""

    async def aclose(self) -> None:
        """Release any underlying HTTP clients or resources."""
        return None


def pcm16_to_wav_bytes(audio_pcm16: bytes, sample_rate: int = 16000) -> bytes:
    """Wrap raw PCM16 mono bytes in a WAV container."""
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        wf.writeframes(audio_pcm16)
    return buf.getvalue()


class FasterWhisperSTT(BaseSTT):
    """Local CPU int8 faster-whisper STT provider."""

    def __init__(
        self,
        model_size: str = "base.en",
        compute_type: str = "int8",
        device: str = "cpu",
    ) -> None:
        self.model_size = model_size
        self.compute_type = compute_type
        self.device = device
        self._model = None

    def _get_model(self):
        if self._model is None:
            from faster_whisper import WhisperModel

            logger.info(
                "Loading faster-whisper model=%s compute_type=%s",
                self.model_size,
                self.compute_type,
            )
            self._model = WhisperModel(
                self.model_size,
                device=self.device,
                compute_type=self.compute_type,
            )
        return self._model

    def _transcribe_sync(self, audio_pcm16: bytes) -> tuple[str, str]:
        if not audio_pcm16:
            return "", "en"
        samples = np.frombuffer(audio_pcm16, dtype=np.int16).astype(np.float32) / 32768.0
        model = self._get_model()
        segments, info = model.transcribe(
            samples,
            beam_size=1,
            language="en",
            vad_filter=False,
        )
        text = " ".join(seg.text.strip() for seg in segments if seg.text.strip()).strip()
        lang = getattr(info, "language", "en") or "en"
        return text, lang

    async def transcribe(self, audio_pcm16: bytes, sample_rate: int = 16000) -> STTResult:
        start = time.perf_counter()
        text, lang = await asyncio.to_thread(self._transcribe_sync, audio_pcm16)
        elapsed_ms = (time.perf_counter() - start) * 1000.0
        return STTResult(
            text=text,
            language=lang,
            latency_ms=round(elapsed_ms, 2),
            provider="faster_whisper",
        )


class DeepgramSTT(BaseSTT):
    """Hosted Deepgram Nova-2 REST STT provider with persistent HTTP keep-alive client."""

    API_URL = "https://api.deepgram.com/v1/listen"

    def __init__(
        self,
        api_key: str,
        model: str = "nova-2",
        language: str = "en-IN",
    ) -> None:
        if not api_key:
            raise ValueError("DEEPGRAM_API_KEY is required when STT_PROVIDER=deepgram")
        self.api_key = api_key
        self.model = model
        self.language = language
        self._client: httpx.AsyncClient | None = None
        self._client_loop: asyncio.AbstractEventLoop | None = None

    def _get_client(self) -> httpx.AsyncClient:
        loop = asyncio.get_running_loop()
        if self._client is None or self._client.is_closed or self._client_loop is not loop:
            self._client = httpx.AsyncClient(
                timeout=httpx.Timeout(10.0, connect=3.0),
                limits=httpx.Limits(
                    max_keepalive_connections=5,
                    max_connections=10,
                    keepalive_expiry=60.0,
                ),
            )
            self._client_loop = loop
        return self._client

    async def aclose(self) -> None:
        """Close the persistent httpx.AsyncClient if open."""
        if self._client is not None and not self._client.is_closed:
            await self._client.aclose()
        self._client = None
        self._client_loop = None

    async def transcribe(self, audio_pcm16: bytes, sample_rate: int = 16000) -> STTResult:
        if not audio_pcm16:
            return STTResult(
                text="",
                language=self.language,
                latency_ms=0.0,
                provider="deepgram",
            )

        start = time.perf_counter()
        headers = {
            "Authorization": f"Token {self.api_key}",
            "Content-Type": "audio/raw",
        }
        params = {
            "model": self.model,
            "smart_format": "true",
            "language": self.language,
            "encoding": "linear16",
            "sample_rate": str(sample_rate),
            "channels": "1",
        }
        client = self._get_client()
        resp = await client.post(
            self.API_URL,
            params=params,
            headers=headers,
            content=audio_pcm16,
        )
        resp.raise_for_status()
        data = resp.json()

        alt = (
            data.get("results", {})
            .get("channels", [{}])[0]
            .get("alternatives", [{}])[0]
        )
        transcript = str(alt.get("transcript", "")).strip()
        confidence = alt.get("confidence")
        elapsed_ms = (time.perf_counter() - start) * 1000.0
        return STTResult(
            text=transcript,
            language=self.language,
            confidence=float(confidence) if confidence is not None else None,
            latency_ms=round(elapsed_ms, 2),
            provider="deepgram",
        )


def create_stt_provider(settings: Settings) -> BaseSTT:
    """Instantiate the configured STT provider."""
    if settings.stt_provider == "deepgram":
        return DeepgramSTT(
            api_key=settings.deepgram_api_key or "",
            language=settings.deepgram_language,
        )
    return FasterWhisperSTT(
        model_size=settings.whisper_model_size,
        compute_type=settings.whisper_compute_type,
    )
