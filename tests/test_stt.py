"""Unit tests for DeepgramSTT persistent HTTP client and raw PCM16 payload."""

from __future__ import annotations

import httpx

from app.voice.stt import DeepgramSTT


async def test_deepgram_stt_reuses_client_and_sends_raw_pcm_en_in():
    captured_requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        captured_requests.append(request)
        return httpx.Response(
            200,
            json={
                "results": {
                    "channels": [
                        {"alternatives": [{"transcript": "Book General Consultation", "confidence": 0.98}]}
                    ]
                }
            },
        )

    stt = DeepgramSTT(api_key="test-dg-key")
    stt._client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    import asyncio

    stt._client_loop = asyncio.get_running_loop()
    client_before = stt._client

    pcm_payload = b"\x01\x02" * 320
    res1 = await stt.transcribe(pcm_payload, sample_rate=16000)
    res2 = await stt.transcribe(pcm_payload, sample_rate=16000)

    assert stt._client is client_before
    assert len(captured_requests) == 2
    assert res1.text == "Book General Consultation"
    assert res1.language == "en-IN"
    assert res2.text == "Book General Consultation"

    req = captured_requests[0]
    assert req.headers["content-type"] == "audio/raw"
    assert req.headers["authorization"] == "Token test-dg-key"
    assert req.content == pcm_payload
    assert req.url.params["model"] == "nova-2"
    assert req.url.params["smart_format"] == "true"
    assert req.url.params["language"] == "en-IN"
    assert req.url.params["encoding"] == "linear16"
    assert req.url.params["sample_rate"] == "16000"
    assert req.url.params["channels"] == "1"

    await stt.aclose()
    assert stt._client is None
    assert client_before.is_closed
