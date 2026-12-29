"""Smoke and integration tests for /healthz, /api/catalog, /api/bookings, UI, and /ws/call."""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from app.agent.dialogue import DialogueManager
from app.config import Settings, get_settings
from app.db.session import reset_engine
from app.main import create_app


@pytest.fixture(autouse=True)
def _reset_db_engine():
    asyncio.run(reset_engine())
    get_settings.cache_clear()
    yield
    asyncio.run(reset_engine())
    get_settings.cache_clear()


def test_healthz_catalog_bookings_and_static_index(tmp_path, monkeypatch):
    db_file = tmp_path / "api_test.db"
    monkeypatch.setenv("DATABASE_URL", f"sqlite+aiosqlite:///{db_file}")
    get_settings.cache_clear()

    test_app = create_app()
    with TestClient(test_app) as client:
        resp = client.get("/healthz")
        assert resp.status_code == 200
        body = resp.json()
        assert body["status"] == "ok"
        assert body["clinic"] == "CarePlus Clinic"
        assert body["location"] == "Kollam, Kerala"
        assert body["timezone"] == "IST"
        assert body["db"] == "ok"

        catalog_resp = client.get("/api/catalog")
        assert catalog_resp.status_code == 200
        catalog = catalog_resp.json()
        assert catalog["clinic"] == "CarePlus Clinic"
        assert len(catalog["services"]) == 5
        assert catalog["services"][0]["price_display"].startswith("₹")

        bookings_resp = client.get("/api/bookings", params={"phone": "+91 98765 43210"})
        assert bookings_resp.status_code == 200
        bk_body = bookings_resp.json()
        assert bk_body["ok"] is True
        assert bk_body["count"] >= 1
        assert bk_body["bookings"][0]["booking_id"] == "BK-1001"

        index_resp = client.get("/")
        assert index_resp.status_code == 200
        assert "CarePlus Clinic" in index_resp.text
        assert "108 / 112" in index_resp.text


def test_websocket_handshake_catalog_ping_and_booking_confirmed(tmp_path, monkeypatch):
    db_file = tmp_path / "ws_test.db"
    monkeypatch.setenv("DATABASE_URL", f"sqlite+aiosqlite:///{db_file}")
    get_settings.cache_clear()

    test_app = create_app()

    # Mock LLM calling book_slot directly with user_confirmed=True to verify booking_confirmed event
    call_count = 0

    async def fake_completion(**_kwargs):
        nonlocal call_count
        call_count += 1
        if call_count == 1:
            return SimpleNamespace(
                choices=[
                    SimpleNamespace(
                        message=SimpleNamespace(
                            content="",
                            tool_calls=[
                                SimpleNamespace(
                                    id="tc_book",
                                    function=SimpleNamespace(
                                        name="book_slot",
                                        arguments=json.dumps(
                                            {
                                                "slot_id": 2,
                                                "name": "Rohan Nair",
                                                "phone": "+91 98765 43299",
                                                "user_confirmed": True,
                                            }
                                        ),
                                    ),
                                )
                            ],
                        )
                    )
                ],
                usage=SimpleNamespace(prompt_tokens=80, completion_tokens=20),
            )
        return SimpleNamespace(
            choices=[
                SimpleNamespace(
                    message=SimpleNamespace(
                        content="Your appointment is confirmed.",
                        tool_calls=None,
                    )
                )
            ],
            usage=SimpleNamespace(prompt_tokens=90, completion_tokens=10),
        )

    class _NoOpTTS:
        mime_type = "audio/mpeg"

        async def synthesize_stream(self, text: str, cancel_event=None):
            yield b"ID3-fake-audio"

    with TestClient(test_app) as client:
        test_app.state.dialogue = DialogueManager(
            settings=Settings(),
            completion_fn=fake_completion,
        )
        test_app.state.tts = _NoOpTTS()

        with client.websocket_connect("/ws/call") as ws:
            started = json.loads(ws.receive_text())
            assert started["type"] == "call_started"
            assert started["clinic"] == "CarePlus Clinic"

            welcome = json.loads(ws.receive_text())
            assert welcome["type"] == "welcome_catalog"
            assert len(welcome["services"]) == 5

            ws.send_text(json.dumps({"type": "ping"}))
            pong = json.loads(ws.receive_text())
            assert pong["type"] == "pong"

            ws.send_text(json.dumps({"type": "user_text", "text": "Yes, confirm slot 2."}))
            seen_types = []
            voice_states = []
            booking_event = None
            for _ in range(15):
                msg = ws.receive()
                if "text" in msg and msg["text"] is not None:
                    data = json.loads(msg["text"])
                    seen_types.append(data["type"])
                    if data["type"] == "voice_state":
                        voice_states.append(data["state"])
                    if data["type"] == "booking_confirmed":
                        booking_event = data["booking"]
                    if data["type"] == "metrics":
                        break

            assert "transcript" in seen_types
            assert "metrics" in seen_types
            assert "stop_audio" not in seen_types
            assert "tool_call" not in seen_types
            assert "thinking" in voice_states
            assert "speaking" in voice_states
            assert booking_event is not None
            assert booking_event["booking_id"].startswith("BK-")
            assert booking_event["price_display"].startswith("₹")


def test_websocket_barge_in_only_when_active_and_clean_disconnect(tmp_path, monkeypatch):
    db_file = tmp_path / "ws_bargein.db"
    monkeypatch.setenv("DATABASE_URL", f"sqlite+aiosqlite:///{db_file}")
    get_settings.cache_clear()

    test_app = create_app()

    async def slow_completion(**_kwargs):
        await asyncio.sleep(0.05)
        return SimpleNamespace(
            choices=[
                SimpleNamespace(
                    message=SimpleNamespace(
                        content="Sure, let me read back your details. Shall I confirm?",
                        tool_calls=None,
                    )
                )
            ],
            usage=SimpleNamespace(prompt_tokens=60, completion_tokens=15),
        )

    class _SlowTTS:
        mime_type = "audio/mpeg"

        async def synthesize_stream(self, text: str, cancel_event=None):
            for _ in range(10):
                if cancel_event is not None and cancel_event.is_set():
                    return
                await asyncio.sleep(0.05)
                yield b"ID3-chunk"

    with TestClient(test_app) as client:
        test_app.state.dialogue = DialogueManager(
            settings=Settings(),
            completion_fn=slow_completion,
        )
        test_app.state.tts = _SlowTTS()

        with client.websocket_connect("/ws/call") as ws:
            _ = json.loads(ws.receive_text())  # call_started
            _ = json.loads(ws.receive_text())  # welcome_catalog

            ws.send_text(json.dumps({"type": "user_text", "text": "Check General Consultation"}))
            for _ in range(6):
                msg = ws.receive()
                if msg.get("text"):
                    parsed = json.loads(msg["text"])
                    assert parsed["type"] != "stop_audio"
                    if parsed["type"] == "audio_start":
                        break

            # Wait for first TTS audio chunk so is_speaking == True
            for _ in range(6):
                msg = ws.receive()
                if msg.get("bytes"):
                    break

            ws.send_text(json.dumps({"type": "user_text", "text": "Wait, Pediatrics"}))
            saw_stop_audio = False
            for _ in range(15):
                msg = ws.receive()
                if msg.get("text"):
                    parsed = json.loads(msg["text"])
                    if parsed["type"] == "stop_audio":
                        saw_stop_audio = True
                        break
            assert saw_stop_audio is True


def test_websocket_no_barge_in_during_llm_thinking(tmp_path, monkeypatch):
    db_file = tmp_path / "ws_thinking.db"
    monkeypatch.setenv("DATABASE_URL", f"sqlite+aiosqlite:///{db_file}")
    get_settings.cache_clear()

    test_app = create_app()

    async def slow_thinking_completion(**_kwargs):
        await asyncio.sleep(0.15)
        return SimpleNamespace(
            choices=[
                SimpleNamespace(
                    message=SimpleNamespace(
                        content="Dr. Arun Nair has General Consultation slots available.",
                        tool_calls=None,
                    )
                )
            ],
            usage=SimpleNamespace(prompt_tokens=40, completion_tokens=10),
        )

    class _StubTTS:
        mime_type = "audio/mpeg"

        async def synthesize_stream(self, text: str, cancel_event=None):
            yield b"ID3-audio"

    class _LoudVAD:
        def reset_states(self):
            pass

        def speech_probability(self, pcm16_chunk: bytes) -> float:
            return 0.95

    with TestClient(test_app) as client:
        test_app.state.dialogue = DialogueManager(
            settings=Settings(),
            completion_fn=slow_thinking_completion,
        )
        test_app.state.tts = _StubTTS()
        test_app.state.vad_model = _LoudVAD()

        with client.websocket_connect("/ws/call") as ws:
            _ = json.loads(ws.receive_text())  # call_started
            _ = json.loads(ws.receive_text())  # welcome_catalog
            ws.send_text(json.dumps({"type": "user_text", "text": "Check slots"}))

            ws.send_bytes(b"\x10\x20" * 512)

            seen_types = []
            for _ in range(15):
                msg = ws.receive()
                if msg.get("text"):
                    parsed = json.loads(msg["text"])
                    seen_types.append(parsed["type"])
                    if parsed["type"] == "metrics":
                        break

            assert "vad_state" in seen_types
            assert "stop_audio" not in seen_types
            assert "metrics" in seen_types


def test_vad_segmenter_reads_config_defaults(monkeypatch):
    from app.voice.vad import SAMPLE_RATE, WINDOW_SAMPLES, VADSegmenter

    monkeypatch.setenv("VAD_MIN_SILENCE_MS", "960")
    monkeypatch.setenv("VAD_SPEECH_PAD_MS", "256")
    get_settings.cache_clear()

    seg = VADSegmenter()
    frame_ms = (WINDOW_SAMPLES * 1000) / SAMPLE_RATE
    assert seg.min_silence_frames == int(round(960 / frame_ms))
    assert seg.pad_frames == int(round(256 / frame_ms))
