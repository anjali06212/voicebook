"""Text-to-Speech (TTS) provider abstraction with Edge-TTS and optional Piper."""

from __future__ import annotations

import asyncio
from abc import ABC, abstractmethod
from collections.abc import AsyncIterator

from app.config import Settings
from app.logging_setup import get_logger

logger = get_logger(__name__)


class BaseTTS(ABC):
    """Abstract streaming TTS provider interface."""

    mime_type: str = "audio/mpeg"

    @abstractmethod
    async def synthesize_stream(
        self,
        text: str,
        cancel_event: asyncio.Event | None = None,
    ) -> AsyncIterator[bytes]:
        """Yield audio bytes for the given sentence or utterance."""
        if False:  # pragma: no cover
            yield b""

    async def synthesize(self, text: str) -> bytes:
        """Synthesize full audio bytes into a single buffer."""
        chunks: list[bytes] = []
        async for chunk in self.synthesize_stream(text):
            chunks.append(chunk)
        return b"".join(chunks)

    async def aclose(self) -> None:
        """Release any underlying HTTP/WebSocket resources."""
        return None


class EdgeTTS(BaseTTS):
    """Default free Microsoft Edge TTS streaming provider (outputs MP3 chunks)."""

    mime_type: str = "audio/mpeg"

    def __init__(self, voice: str = "en-US-JennyNeural") -> None:
        self.voice = voice
        self._connector = None
        self._connector_loop: asyncio.AbstractEventLoop | None = None

    def _get_connector(self):
        import aiohttp

        loop = asyncio.get_running_loop()
        if (
            self._connector is None
            or self._connector.closed
            or self._connector_loop is not loop
        ):
            self._connector = aiohttp.TCPConnector(limit=10, keepalive_timeout=30)
            self._connector_loop = loop
        return self._connector

    async def aclose(self) -> None:
        """Close the shared aiohttp connector if open."""
        if self._connector is not None and not self._connector.closed:
            await self._connector.close()
        self._connector = None
        self._connector_loop = None

    async def synthesize_stream(
        self,
        text: str,
        cancel_event: asyncio.Event | None = None,
    ) -> AsyncIterator[bytes]:
        cleaned = text.strip()
        if not cleaned:
            return
        if cancel_event is not None and cancel_event.is_set():
            return

        import edge_tts

        communicate = edge_tts.Communicate(
            cleaned,
            self.voice,
            connector=self._get_connector(),
        )
        async for chunk in communicate.stream():
            if cancel_event is not None and cancel_event.is_set():
                break
            if chunk.get("type") == "audio" and chunk.get("data"):
                yield chunk["data"]


class PiperTTS(BaseTTS):
    """Optional local Piper TTS CLI provider (outputs WAV)."""

    mime_type: str = "audio/wav"

    def __init__(self, model_path: str) -> None:
        if not model_path:
            raise ValueError("PIPER_MODEL_PATH is required when TTS_PROVIDER=piper")
        self.model_path = model_path

    async def synthesize_stream(
        self,
        text: str,
        cancel_event: asyncio.Event | None = None,
    ) -> AsyncIterator[bytes]:
        cleaned = text.strip()
        if not cleaned:
            return
        if cancel_event is not None and cancel_event.is_set():
            return

        proc = await asyncio.create_subprocess_exec(
            "piper",
            "--model",
            self.model_path,
            "--output-file",
            "-",
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        assert proc.stdin is not None and proc.stdout is not None
        proc.stdin.write(cleaned.encode("utf-8"))
        await proc.stdin.drain()
        proc.stdin.close()

        while True:
            if cancel_event is not None and cancel_event.is_set():
                proc.kill()
                break
            chunk = await proc.stdout.read(4096)
            if not chunk:
                break
            yield chunk
        await proc.wait()


def create_tts_provider(settings: Settings) -> BaseTTS:
    """Instantiate the configured TTS provider."""
    if settings.tts_provider == "piper":
        return PiperTTS(model_path=settings.piper_model_path or "")
    return EdgeTTS(voice=settings.edge_tts_voice)
