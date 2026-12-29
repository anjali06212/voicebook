"""Unit tests for mocked LLM tool-calling, HITL confirmation guard, and barge-in."""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator
from types import SimpleNamespace

from app.agent.dialogue import DialogueManager
from app.agent.streaming import SentenceChunker, stream_sentences_to_tts
from app.agent.tools import check_slots
from app.config import Settings
from app.voice.tts import BaseTTS


def _mock_response(
    content: str = "",
    tool_calls: list[dict] | None = None,
    prompt_tokens: int = 120,
    completion_tokens: int = 30,
):
    formatted_tcs = []
    for idx, tc in enumerate(tool_calls or []):
        formatted_tcs.append(
            SimpleNamespace(
                id=tc.get("id", f"call_{idx}"),
                function=SimpleNamespace(
                    name=tc["name"],
                    arguments=json.dumps(tc["arguments"])
                    if isinstance(tc["arguments"], dict)
                    else tc["arguments"],
                ),
            )
        )
    return SimpleNamespace(
        choices=[
            SimpleNamespace(
                message=SimpleNamespace(
                    content=content,
                    tool_calls=formatted_tcs or None,
                )
            )
        ],
        usage=SimpleNamespace(
            prompt_tokens=prompt_tokens,
            completion_tokens=completion_tokens,
        ),
    )


async def test_dialogue_tool_calling_and_hitl_guard(db_session, open_day_str: str):
    slots_res = await check_slots(db_session, date=open_day_str, service="General Consultation")
    slot_id = slots_res["available_slots"][0]["slot_id"]

    scripted_responses = [
        _mock_response(
            tool_calls=[
                {
                    "id": "tc_1",
                    "name": "book_slot",
                    "arguments": {
                        "slot_id": slot_id,
                        "name": "Priya Nair",
                        "phone": "+91 98765 43223",
                        "user_confirmed": False,
                    },
                }
            ]
        ),
        _mock_response(
            content=(
                f"To confirm, I have Priya Nair for a General Consultation with Dr. Arun Nair "
                f"on {open_day_str} at 9:00 AM IST for five hundred rupees. Shall I confirm this booking?"
            )
        ),
        _mock_response(
            tool_calls=[
                {
                    "id": "tc_2",
                    "name": "book_slot",
                    "arguments": {
                        "slot_id": slot_id,
                        "name": "Priya Nair",
                        "phone": "+91 98765 43223",
                        "user_confirmed": True,
                    },
                }
            ]
        ),
        _mock_response(content="Your General Consultation with Dr. Arun Nair is booked!"),
    ]
    call_idx = 0

    async def fake_completion(**_kwargs):
        nonlocal call_idx
        resp = scripted_responses[call_idx]
        call_idx += 1
        return resp

    manager = DialogueManager(settings=Settings(), completion_fn=fake_completion)
    history = manager.new_history()

    turn1 = await manager.run_turn(
        history=history,
        user_text=f"Book General Consultation on {open_day_str} at 09:00 for Priya Nair +91 98765 43223",
        session=db_session,
    )
    assert turn1.tool_calls[0].result["error"] == "CONFIRMATION_REQUIRED"
    assert "confirm" in turn1.assistant_text.lower()

    turn2 = await manager.run_turn(
        history=history,
        user_text="Yes, please confirm.",
        session=db_session,
    )
    assert turn2.tool_calls[0].result["ok"] is True
    assert turn2.tool_calls[0].result["booking_id"].startswith("BK-")
    assert "booked" in turn2.assistant_text.lower()


async def test_dialogue_retries_on_schema_validation_error(db_session, open_day_str: str):
    scripted = [
        _mock_response(
            tool_calls=[
                {
                    "id": "bad_date",
                    "name": "check_slots",
                    "arguments": {"date": "next Friday", "service": "General Consultation"},
                }
            ]
        ),
        _mock_response(
            tool_calls=[
                {
                    "id": "good_date",
                    "name": "check_slots",
                    "arguments": {"date": open_day_str, "service": "General Consultation"},
                }
            ]
        ),
        _mock_response(
            content=f"Dr. Arun Nair has General Consultation slots on {open_day_str} starting at 9:00 AM IST."
        ),
    ]
    idx = 0

    async def fake_completion(**_kwargs):
        nonlocal idx
        r = scripted[idx]
        idx += 1
        return r

    manager = DialogueManager(settings=Settings(), completion_fn=fake_completion)
    history = manager.new_history()
    res = await manager.run_turn(
        history=history,
        user_text=f"Check General Consultation on {open_day_str}",
        session=db_session,
    )
    assert len(res.tool_calls) == 2
    assert res.tool_calls[0].result["error"] == "VALIDATION_ERROR"
    assert res.tool_calls[1].result["ok"] is True
    assert "9:00 AM IST" in res.assistant_text


def test_sentence_chunker_handles_abbreviations():
    chunker = SentenceChunker(min_chars=10)
    out1 = chunker.feed("Dr. Arun Nair is available at 10:00 AM IST. ")
    assert out1 == ["Dr. Arun Nair is available at 10:00 AM IST."]
    out2 = chunker.feed("Would you like to book that?")
    assert out2 == ["Would you like to book that?"]
    assert chunker.flush() is None


def test_sentence_chunker_flushes_first_long_comma_clause():
    chunker = SentenceChunker(min_chars=12, first_clause_chars=40)
    # Short comma <= 40 chars and numeric comma (1,000) should not flush prematurely
    out1 = chunker.feed("Sure, the Cardiology Consultation fee is ₹1,000, ")
    assert out1 == ["Sure, the Cardiology Consultation fee is ₹1,000,"]
    # After first clause is emitted, subsequent commas do not split mid-sentence
    out2 = chunker.feed("with Dr. Rajesh Iyer, at 10:00 AM IST.")
    assert out2 == ["with Dr. Rajesh Iyer, at 10:00 AM IST."]
    assert chunker.flush() is None


async def test_dialogue_disables_gemini_thinking_overhead(db_session):
    captured_kwargs: list[dict] = []

    async def fake_completion(**kwargs):
        captured_kwargs.append(kwargs)
        return _mock_response(content="Clinic hours are 9:00 AM to 8:00 PM IST.")

    gemini_mgr = DialogueManager(
        settings=Settings(llm_model="gemini/gemini-2.5-flash"),
        completion_fn=fake_completion,
    )
    await gemini_mgr.run_turn(
        history=gemini_mgr.new_history(),
        user_text="What are your hours?",
        session=db_session,
    )
    assert captured_kwargs[0]["reasoning_effort"] == "none"

    openai_mgr = DialogueManager(
        settings=Settings(llm_model="openai/gpt-4o-mini"),
        completion_fn=fake_completion,
    )
    await openai_mgr.run_turn(
        history=openai_mgr.new_history(),
        user_text="What are your hours?",
        session=db_session,
    )
    assert "reasoning_effort" not in captured_kwargs[1]


class _FakeSlowTTS(BaseTTS):
    async def synthesize_stream(
        self,
        text: str,
        cancel_event: asyncio.Event | None = None,
    ) -> AsyncIterator[bytes]:
        for i in range(5):
            if cancel_event is not None and cancel_event.is_set():
                return
            await asyncio.sleep(0.01)
            yield f"{text[:4]}-{i}".encode()


async def test_barge_in_cancels_tts_stream():
    cancel_event = asyncio.Event()
    received: list[bytes] = []

    async def sentences():
        yield "First sentence plays briefly."
        yield "Second sentence should never play."

    async def on_chunk(chunk: bytes) -> None:
        received.append(chunk)
        if len(received) == 2:
            cancel_event.set()

    stats = await stream_sentences_to_tts(
        sentence_stream=sentences(),
        tts=_FakeSlowTTS(),
        on_audio_chunk=on_chunk,
        cancel_event=cancel_event,
    )
    assert stats.cancelled is True
    assert len(received) == 2
    assert stats.sentences_spoken == 1
