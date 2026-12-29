"""FastAPI application: /healthz, /api/catalog, /api/bookings, /ws/call, and static UI."""

from __future__ import annotations

import asyncio
import json
import logging
import time
import uuid
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from fastapi import FastAPI, Query, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import ValidationError
from sqlalchemy import text

from app.agent.dialogue import DialogueManager
from app.agent.streaming import stream_sentences_to_tts
from app.agent.tools import get_welcome_catalog, lookup_bookings
from app.config import Settings, get_settings
from app.db.seed import seed_database
from app.db.session import get_async_session, init_db
from app.logging_setup import call_id_var, configure_logging, get_logger, log_event, turn_id_var
from app.observability import LangfuseObserver
from app.voice.stt import BaseSTT, create_stt_provider
from app.voice.tts import BaseTTS, create_tts_provider
from app.voice.vad import SileroVAD, VADSegmenter

logger = get_logger(__name__)
STATIC_DIR = Path(__file__).resolve().parent.parent / "static"


@asynccontextmanager
async def lifespan(app: FastAPI):
    """Initialize DB, synthetic seed data, logging, and voice/agent services."""
    settings: Settings = get_settings()
    configure_logging(settings.log_level)

    await init_db()
    async with get_async_session() as session:
        await seed_database(session)

    app.state.settings = settings
    app.state.stt = create_stt_provider(settings)
    app.state.tts = create_tts_provider(settings)
    app.state.observer = LangfuseObserver(settings)
    app.state.dialogue = DialogueManager(settings=settings)
    app.state.vad_model = SileroVAD(threshold=settings.vad_threshold)

    log_event(
        logger,
        logging.INFO,
        "VoiceBook server started",
        clinic=settings.clinic_name,
        stt_provider=settings.stt_provider,
        tts_provider=settings.tts_provider,
        llm_model=settings.llm_model,
        langfuse_enabled=app.state.observer.enabled,
    )
    yield
    app.state.observer.flush()
    stt_close = getattr(app.state.stt, "aclose", None)
    if callable(stt_close):
        await stt_close()
    tts_close = getattr(app.state.tts, "aclose", None)
    if callable(tts_close):
        await tts_close()


def create_app() -> FastAPI:
    """Construct the FastAPI application."""
    application = FastAPI(
        title="VoiceBook - CarePlus Clinic",
        version="0.2.0",
        lifespan=lifespan,
    )

    if STATIC_DIR.exists():
        application.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")

    @application.get("/", include_in_schema=False)
    async def index() -> FileResponse:
        return FileResponse(str(STATIC_DIR / "index.html"))

    @application.get("/healthz")
    async def healthz() -> JSONResponse:
        settings: Settings = getattr(application.state, "settings", get_settings())
        db_ok = True
        try:
            async with get_async_session() as session:
                await session.execute(text("SELECT 1"))
        except Exception as exc:  # pragma: no cover
            logger.error("Healthcheck DB probe failed: %s", exc)
            db_ok = False

        status_code = 200 if db_ok else 503
        return JSONResponse(
            status_code=status_code,
            content={
                "status": "ok" if db_ok else "degraded",
                "clinic": settings.clinic_name,
                "location": settings.clinic_location,
                "timezone": settings.timezone_label,
                "db": "ok" if db_ok else "error",
                "stt_provider": settings.stt_provider,
                "tts_provider": settings.tts_provider,
                "llm_model": settings.llm_model,
            },
        )

    @application.get("/api/catalog")
    async def api_catalog() -> JSONResponse:
        async with get_async_session() as session:
            catalog = await get_welcome_catalog(session)
        return JSONResponse(content=catalog)

    @application.get("/api/bookings")
    async def api_bookings(phone: str = Query(..., min_length=7, max_length=32)) -> JSONResponse:
        try:
            async with get_async_session() as session:
                result = await lookup_bookings(session, phone=phone)
            return JSONResponse(content=result)
        except ValidationError as exc:
            return JSONResponse(
                status_code=400,
                content={"ok": False, "error": "VALIDATION_ERROR", "message": str(exc)},
            )

    @application.websocket("/ws/call")
    async def ws_call(websocket: WebSocket) -> None:
        await websocket.accept()
        call_id = f"call-{uuid.uuid4().hex[:8]}"
        call_token = call_id_var.set(call_id)

        settings: Settings = application.state.settings
        stt: BaseSTT = application.state.stt
        tts: BaseTTS = application.state.tts
        observer: LangfuseObserver = application.state.observer
        dialogue: DialogueManager = application.state.dialogue
        vad_model: SileroVAD = application.state.vad_model

        segmenter = VADSegmenter(
            vad=vad_model,
            threshold=settings.vad_threshold,
            min_silence_ms=settings.vad_min_silence_ms,
            speech_pad_ms=settings.vad_speech_pad_ms,
        )
        history = dialogue.new_history()
        send_lock = asyncio.Lock()

        active_turn_task: asyncio.Task[None] | None = None
        active_cancel_event: asyncio.Event | None = None
        is_speaking = False
        turn_seq = 0

        async def send_json(payload: dict[str, Any]) -> None:
            async with send_lock:
                try:
                    await websocket.send_text(json.dumps(payload))
                except (WebSocketDisconnect, RuntimeError):
                    pass

        async def send_bytes(data: bytes) -> None:
            async with send_lock:
                try:
                    await websocket.send_bytes(data)
                except (WebSocketDisconnect, RuntimeError):
                    pass

        async def trigger_barge_in(
            reason: str = "barge_in",
            notify_client: bool = True,
            only_if_speaking: bool = False,
        ) -> bool:
            nonlocal active_turn_task, active_cancel_event, is_speaking
            was_speaking = is_speaking
            if only_if_speaking and not was_speaking:
                return False

            was_active = active_turn_task is not None and not active_turn_task.done()
            if not was_active:
                active_turn_task = None
                active_cancel_event = None
                is_speaking = False
                return False

            if active_cancel_event is not None and not active_cancel_event.is_set():
                active_cancel_event.set()
            assert active_turn_task is not None
            active_turn_task.cancel()
            try:
                await active_turn_task
            except (asyncio.CancelledError, Exception):
                pass
            active_turn_task = None
            active_cancel_event = None
            is_speaking = False

            if notify_client and was_speaking:
                await send_json({"type": "stop_audio", "reason": reason})
                log_event(logger, logging.INFO, "Barge-in triggered", reason=reason)
            return True

        async def run_turn(
            turn_id: str,
            cancel_event: asyncio.Event,
            audio_pcm16: bytes | None = None,
            direct_text: str | None = None,
            vad_ms: float = 0.0,
        ) -> None:
            t_token = turn_id_var.set(turn_id)
            turn_start = time.perf_counter()
            trace = observer.start_turn(call_id=call_id, turn_id=turn_id, model=settings.llm_model)
            trace.record_stage("vad", vad_ms)

            try:
                await send_json({"type": "voice_state", "state": "thinking"})

                if audio_pcm16 is not None:
                    stt_res = await stt.transcribe(audio_pcm16)
                    stt_ms = stt_res.latency_ms
                    user_text = stt_res.text.strip()
                else:
                    stt_ms = 0.0
                    user_text = (direct_text or "").strip()

                trace.record_stage("stt", stt_ms)

                # Silently ignore empty/whitespace STT transcripts without UI noise
                if not user_text:
                    return

                if cancel_event.is_set():
                    return

                await send_json(
                    {
                        "type": "transcript",
                        "role": "user",
                        "text": user_text,
                        "turn_id": turn_id,
                    }
                )

                sentence_queue: asyncio.Queue[str | None] = asyncio.Queue()

                async def on_sentence(sentence: str) -> None:
                    await sentence_queue.put(sentence)

                async def sentence_iter():
                    while True:
                        item = await sentence_queue.get()
                        if item is None:
                            break
                        yield item

                async def tts_consumer() -> tuple[float | None, bool]:
                    nonlocal is_speaking

                    async def on_sentence_start(_sentence: str) -> None:
                        await send_json(
                            {
                                "type": "audio_start",
                                "mime_type": tts.mime_type,
                                "turn_id": turn_id,
                            }
                        )

                    async def send_tts_chunk(chunk: bytes) -> None:
                        nonlocal is_speaking
                        if not is_speaking:
                            is_speaking = True
                            await send_json({"type": "voice_state", "state": "speaking"})
                        await send_bytes(chunk)

                    async def on_sentence_end(_sentence: str, cancelled: bool) -> None:
                        await send_json(
                            {
                                "type": "audio_end",
                                "turn_id": turn_id,
                                "cancelled": cancelled,
                            }
                        )

                    try:
                        stats = await stream_sentences_to_tts(
                            sentence_stream=sentence_iter(),
                            tts=tts,
                            on_audio_chunk=send_tts_chunk,
                            cancel_event=cancel_event,
                            turn_start_perf=turn_start,
                            on_sentence_start=on_sentence_start,
                            on_sentence_end=on_sentence_end,
                        )
                        return stats.tts_ttfa_ms, stats.cancelled
                    finally:
                        is_speaking = False

                tts_task = asyncio.create_task(tts_consumer())

                async with get_async_session() as session:
                    try:
                        turn_result = await dialogue.run_turn(
                            history=history,
                            user_text=user_text,
                            session=session,
                            cancel_event=cancel_event,
                            on_sentence=on_sentence,
                            stream=True,
                        )
                    finally:
                        await sentence_queue.put(None)

                tts_ttfa_ms, tts_cancelled = await tts_task

                for tc in turn_result.tool_calls:
                    log_event(
                        logger,
                        logging.INFO,
                        "Tool executed",
                        tool_name=tc.name,
                        ok=bool(tc.result.get("ok")),
                        error=tc.result.get("error"),
                    )
                    if tc.name == "book_slot" and tc.result.get("ok") is True:
                        slot_info = tc.result.get("slot", {})
                        await send_json(
                            {
                                "type": "booking_confirmed",
                                "turn_id": turn_id,
                                "booking": {
                                    "booking_id": tc.result.get("booking_id"),
                                    "consultation": slot_info.get("service"),
                                    "doctor": slot_info.get("doctor") or slot_info.get("staff"),
                                    "languages": slot_info.get("languages"),
                                    "date": slot_info.get("date"),
                                    "time_ist": slot_info.get("time_ist"),
                                    "price_display": slot_info.get("price_display"),
                                    "clinic_location": tc.result.get(
                                        "clinic_location", "CarePlus Clinic, Kollam, Kerala"
                                    ),
                                    "patient_name": tc.result.get("name"),
                                    "patient_phone": tc.result.get("phone"),
                                },
                            }
                        )

                if turn_result.cancelled or tts_cancelled or cancel_event.is_set():
                    return

                await send_json(
                    {
                        "type": "transcript",
                        "role": "assistant",
                        "text": turn_result.assistant_text,
                        "turn_id": turn_id,
                    }
                )

                total_e2e_ms = round((time.perf_counter() - turn_start) * 1000.0, 2)
                if turn_result.llm_ttft_ms is not None:
                    trace.record_stage("llm_ttft", turn_result.llm_ttft_ms)
                if tts_ttfa_ms is not None:
                    trace.record_stage("tts_ttfa", tts_ttfa_ms)
                trace.record_stage("total_e2e", total_e2e_ms)
                trace.record_generation(
                    model=turn_result.model_used,
                    prompt_tokens=turn_result.prompt_tokens,
                    completion_tokens=turn_result.completion_tokens,
                    output_text=turn_result.assistant_text,
                )
                trace.finish(output=turn_result.assistant_text)

                metrics_payload = {
                    "type": "metrics",
                    "turn_id": turn_id,
                    "vad_ms": round(vad_ms, 2),
                    "stt_ms": round(stt_ms, 2),
                    "llm_ttft_ms": turn_result.llm_ttft_ms,
                    "tts_ttfa_ms": tts_ttfa_ms,
                    "total_e2e_ms": total_e2e_ms,
                }
                await send_json(metrics_payload)
                log_event(
                    logger,
                    logging.INFO,
                    "Turn completed",
                    model=turn_result.model_used,
                    prompt_tokens=turn_result.prompt_tokens,
                    completion_tokens=turn_result.completion_tokens,
                    **metrics_payload,
                )
            except asyncio.CancelledError:
                trace.finish(output="[cancelled by barge-in]")
                raise
            except (WebSocketDisconnect, RuntimeError):
                trace.finish(output="[disconnected]")
            except Exception as exc:
                logger.exception("Error in voice turn %s: %s", turn_id, exc)
                await send_json(
                    {
                        "type": "error",
                        "turn_id": turn_id,
                        "message": "Sorry, I ran into a temporary issue processing that.",
                    }
                )
            finally:
                await send_json({"type": "voice_state", "state": "idle"})
                turn_id_var.reset(t_token)

        try:
            await send_json(
                {
                    "type": "call_started",
                    "call_id": call_id,
                    "clinic": settings.clinic_name,
                }
            )
            async with get_async_session() as session:
                catalog = await get_welcome_catalog(session)
            await send_json({"type": "welcome_catalog", **catalog})
            log_event(logger, logging.INFO, "WebSocket call connected")

            while True:
                msg = await websocket.receive()
                if msg["type"] == "websocket.disconnect":
                    break

                if msg.get("bytes") is not None:
                    vad_t0 = time.perf_counter()
                    events = segmenter.process_pcm16(msg["bytes"])
                    vad_elapsed = (time.perf_counter() - vad_t0) * 1000.0
                    for ev in events:
                        if ev.kind == "speech_start":
                            await send_json({"type": "vad_state", "speaking": True})
                            await send_json({"type": "voice_state", "state": "listening"})
                            await trigger_barge_in(reason="caller_speech", only_if_speaking=True)
                        elif ev.kind == "speech_end" and ev.audio_pcm16:
                            await send_json({"type": "vad_state", "speaking": False})
                            turn_seq += 1
                            tid = f"turn-{turn_seq}"
                            active_cancel_event = asyncio.Event()
                            active_turn_task = asyncio.create_task(
                                run_turn(
                                    turn_id=tid,
                                    cancel_event=active_cancel_event,
                                    audio_pcm16=ev.audio_pcm16,
                                    vad_ms=vad_elapsed,
                                )
                            )

                elif msg.get("text") is not None:
                    try:
                        payload = json.loads(msg["text"])
                    except json.JSONDecodeError:
                        continue
                    msg_type = payload.get("type")
                    if msg_type == "ping":
                        await send_json({"type": "pong"})
                    elif msg_type == "user_text":
                        text_input = str(payload.get("text", "")).strip()
                        if text_input:
                            await trigger_barge_in(reason="text_override")
                            turn_seq += 1
                            tid = f"turn-{turn_seq}"
                            active_cancel_event = asyncio.Event()
                            active_turn_task = asyncio.create_task(
                                run_turn(
                                    turn_id=tid,
                                    cancel_event=active_cancel_event,
                                    direct_text=text_input,
                                )
                            )
                    elif msg_type == "end_call":
                        await trigger_barge_in(reason="end_call", notify_client=False)
                        await websocket.close()
                        break

        except (WebSocketDisconnect, RuntimeError):
            pass
        finally:
            await trigger_barge_in(reason="disconnect", notify_client=False)
            segmenter.reset()
            observer.flush()
            log_event(logger, logging.INFO, "WebSocket call disconnected")
            call_id_var.reset(call_token)

    return application


app = create_app()
