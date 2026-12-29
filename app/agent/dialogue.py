"""Tool-calling dialogue loop via LiteLLM with schema retry and streaming."""

from __future__ import annotations

import asyncio
import json
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.agent.prompts import build_system_prompt
from app.agent.streaming import SentenceChunker
from app.agent.tools import OPENAI_TOOL_SCHEMAS, execute_tool
from app.config import Settings
from app.logging_setup import get_logger

logger = get_logger(__name__)

CompletionCallable = Callable[..., Awaitable[Any]]


@dataclass(slots=True)
class ToolInvocationRecord:
    """Captured record of a tool execution during a turn."""

    name: str
    arguments: dict[str, Any]
    result: dict[str, Any]


@dataclass(slots=True)
class DialogueTurnResult:
    """Result returned by DialogueManager.run_turn."""

    assistant_text: str
    tool_calls: list[ToolInvocationRecord] = field(default_factory=list)
    llm_ttft_ms: float | None = None
    llm_total_ms: float = 0.0
    prompt_tokens: int = 0
    completion_tokens: int = 0
    model_used: str = ""
    cancelled: bool = False


async def _default_litellm_completion(**kwargs: Any) -> Any:
    import litellm

    return await litellm.acompletion(**kwargs)


def _extract_attr(obj: Any, key: str, default: Any = None) -> Any:
    if isinstance(obj, dict):
        return obj.get(key, default)
    return getattr(obj, key, default)


def _parse_tool_calls(message: Any) -> list[dict[str, Any]]:
    raw_calls = _extract_attr(message, "tool_calls", None) or []
    parsed: list[dict[str, Any]] = []
    for idx, tc in enumerate(raw_calls):
        fn = _extract_attr(tc, "function", {})
        parsed.append(
            {
                "id": _extract_attr(tc, "id", f"call_{idx}"),
                "name": _extract_attr(fn, "name", ""),
                "arguments_raw": _extract_attr(fn, "arguments", "{}"),
            }
        )
    return parsed


class DialogueManager:
    """Manages multi-turn conversation state, LiteLLM tool-calling, and retries."""

    def __init__(
        self,
        settings: Settings,
        completion_fn: CompletionCallable | None = None,
        system_prompt: str | None = None,
    ) -> None:
        self.settings = settings
        self.completion_fn = completion_fn or _default_litellm_completion
        self.system_prompt = system_prompt or build_system_prompt()

    def new_history(self) -> list[dict[str, Any]]:
        """Create a fresh conversation message list with the system prompt."""
        return [{"role": "system", "content": self.system_prompt}]

    async def _consume_stream(
        self,
        response_stream: Any,
        call_start: float,
        cancel_event: asyncio.Event | None,
        on_sentence: Callable[[str], Awaitable[None]] | None,
    ) -> tuple[str, list[dict[str, Any]], float | None, int, int, bool]:
        """Consume an async streaming response and emit sentences as they complete."""
        content_parts: list[str] = []
        tool_buffers: dict[int, dict[str, str]] = {}
        ttft_ms: float | None = None
        prompt_tokens = 0
        completion_tokens = 0
        chunker = SentenceChunker()
        streamed_sentences = False

        async for chunk in response_stream:
            if cancel_event is not None and cancel_event.is_set():
                return "".join(content_parts), [], ttft_ms, prompt_tokens, completion_tokens, True

            usage = _extract_attr(chunk, "usage", None)
            if usage is not None:
                prompt_tokens = int(_extract_attr(usage, "prompt_tokens", prompt_tokens) or 0)
                completion_tokens = int(
                    _extract_attr(usage, "completion_tokens", completion_tokens) or 0
                )

            choices = _extract_attr(chunk, "choices", []) or []
            if not choices:
                continue
            delta = _extract_attr(choices[0], "delta", None) or _extract_attr(
                choices[0], "message", {}
            )

            delta_content = _extract_attr(delta, "content", None)
            if delta_content:
                if ttft_ms is None:
                    ttft_ms = round((time.perf_counter() - call_start) * 1000.0, 2)
                content_parts.append(delta_content)
                if on_sentence is not None and not tool_buffers:
                    for sentence in chunker.feed(delta_content):
                        streamed_sentences = True
                        await on_sentence(sentence)

            delta_tools = _extract_attr(delta, "tool_calls", None) or []
            for tc_delta in delta_tools:
                if ttft_ms is None:
                    ttft_ms = round((time.perf_counter() - call_start) * 1000.0, 2)
                idx = int(_extract_attr(tc_delta, "index", 0) or 0)
                entry = tool_buffers.setdefault(idx, {"id": f"call_{idx}", "name": "", "args": ""})
                tc_id = _extract_attr(tc_delta, "id", None)
                if tc_id:
                    entry["id"] = tc_id
                fn = _extract_attr(tc_delta, "function", None)
                if fn is not None:
                    fn_name = _extract_attr(fn, "name", None)
                    fn_args = _extract_attr(fn, "arguments", None)
                    if fn_name:
                        entry["name"] += fn_name
                    if fn_args:
                        entry["args"] += fn_args

        parsed_tools = [
            {
                "id": entry["id"],
                "name": entry["name"],
                "arguments_raw": entry["args"] or "{}",
            }
            for _, entry in sorted(tool_buffers.items())
        ]

        full_text = "".join(content_parts).strip()
        if not parsed_tools and on_sentence is not None:
            remainder = chunker.flush()
            if remainder and (cancel_event is None or not cancel_event.is_set()):
                await on_sentence(remainder)
            elif full_text and not streamed_sentences and (
                cancel_event is None or not cancel_event.is_set()
            ):
                await on_sentence(full_text)

        return full_text, parsed_tools, ttft_ms, prompt_tokens, completion_tokens, False

    async def run_turn(
        self,
        history: list[dict[str, Any]],
        user_text: str,
        session: AsyncSession,
        model_override: str | None = None,
        cancel_event: asyncio.Event | None = None,
        on_sentence: Callable[[str], Awaitable[None]] | None = None,
        stream: bool = False,
        max_tool_rounds: int = 5,
    ) -> DialogueTurnResult:
        """Process one user utterance through tool-calling and return the assistant reply."""
        history.append({"role": "user", "content": user_text})
        model = model_override or self.settings.llm_model
        turn_start = time.perf_counter()

        recorded_tools: list[ToolInvocationRecord] = []
        total_prompt_tokens = 0
        total_completion_tokens = 0
        first_token_ms: float | None = None
        final_text = ""

        for _round in range(max_tool_rounds):
            if cancel_event is not None and cancel_event.is_set():
                return DialogueTurnResult(
                    assistant_text="",
                    tool_calls=recorded_tools,
                    llm_ttft_ms=first_token_ms,
                    llm_total_ms=round((time.perf_counter() - turn_start) * 1000.0, 2),
                    prompt_tokens=total_prompt_tokens,
                    completion_tokens=total_completion_tokens,
                    model_used=model,
                    cancelled=True,
                )

            call_start = time.perf_counter()
            kwargs: dict[str, Any] = {
                "model": model,
                "messages": history,
                "tools": OPENAI_TOOL_SCHEMAS,
                "tool_choice": "auto",
                "temperature": self.settings.llm_temperature,
                "max_tokens": self.settings.llm_max_tokens,
            }
            if "gemini" in model.lower():
                kwargs["reasoning_effort"] = "none"
            if stream:
                kwargs["stream"] = True

            response = await self.completion_fn(**kwargs)

            if hasattr(response, "__aiter__"):
                (
                    content,
                    tool_calls,
                    stream_ttft,
                    p_tok,
                    c_tok,
                    was_cancelled,
                ) = await self._consume_stream(
                    response_stream=response,
                    call_start=call_start,
                    cancel_event=cancel_event,
                    on_sentence=on_sentence,
                )
                total_prompt_tokens += p_tok
                total_completion_tokens += c_tok
                if first_token_ms is None and stream_ttft is not None:
                    first_token_ms = stream_ttft
                if was_cancelled:
                    return DialogueTurnResult(
                        assistant_text=content,
                        tool_calls=recorded_tools,
                        llm_ttft_ms=first_token_ms,
                        llm_total_ms=round((time.perf_counter() - turn_start) * 1000.0, 2),
                        prompt_tokens=total_prompt_tokens,
                        completion_tokens=total_completion_tokens,
                        model_used=model,
                        cancelled=True,
                    )
                already_streamed_sentences = True
            else:
                already_streamed_sentences = False
                call_elapsed_ms = (time.perf_counter() - call_start) * 1000.0
                if first_token_ms is None:
                    first_token_ms = round(call_elapsed_ms, 2)

                usage = _extract_attr(response, "usage", None)
                if usage is not None:
                    total_prompt_tokens += int(_extract_attr(usage, "prompt_tokens", 0) or 0)
                    total_completion_tokens += int(
                        _extract_attr(usage, "completion_tokens", 0) or 0
                    )

                choices = _extract_attr(response, "choices", [])
                if not choices:
                    break
                message = _extract_attr(choices[0], "message", {})
                content = (_extract_attr(message, "content", None) or "").strip()
                tool_calls = _parse_tool_calls(message)

            if tool_calls:
                assistant_msg: dict[str, Any] = {
                    "role": "assistant",
                    "content": content or None,
                    "tool_calls": [
                        {
                            "id": tc["id"],
                            "type": "function",
                            "function": {
                                "name": tc["name"],
                                "arguments": tc["arguments_raw"]
                                if isinstance(tc["arguments_raw"], str)
                                else json.dumps(tc["arguments_raw"]),
                            },
                        }
                        for tc in tool_calls
                    ],
                }
                history.append(assistant_msg)

                for tc in tool_calls:
                    if cancel_event is not None and cancel_event.is_set():
                        return DialogueTurnResult(
                            assistant_text="",
                            tool_calls=recorded_tools,
                            llm_ttft_ms=first_token_ms,
                            llm_total_ms=round((time.perf_counter() - turn_start) * 1000.0, 2),
                            prompt_tokens=total_prompt_tokens,
                            completion_tokens=total_completion_tokens,
                            model_used=model,
                            cancelled=True,
                        )

                    raw_args = tc["arguments_raw"]
                    if isinstance(raw_args, dict):
                        args_dict = raw_args
                        parse_error: str | None = None
                    else:
                        try:
                            args_dict = json.loads(raw_args or "{}")
                            if not isinstance(args_dict, dict):
                                raise ValueError("Tool arguments JSON must be an object.")
                            parse_error = None
                        except Exception as exc:
                            args_dict = {}
                            parse_error = f"INVALID_JSON: {exc}"

                    if parse_error is not None:
                        tool_result: dict[str, Any] = {
                            "ok": False,
                            "error": "VALIDATION_ERROR",
                            "message": parse_error,
                        }
                    else:
                        tool_result = await execute_tool(
                            name=tc["name"],
                            arguments=args_dict,
                            session=session,
                        )

                    recorded_tools.append(
                        ToolInvocationRecord(
                            name=tc["name"],
                            arguments=args_dict,
                            result=tool_result,
                        )
                    )
                    history.append(
                        {
                            "role": "tool",
                            "tool_call_id": tc["id"],
                            "name": tc["name"],
                            "content": json.dumps(tool_result),
                        }
                    )
                continue

            final_text = content.strip()
            history.append({"role": "assistant", "content": final_text})

            if not already_streamed_sentences and on_sentence is not None and final_text:
                chunker = SentenceChunker()
                for sentence in chunker.feed(final_text):
                    if cancel_event is not None and cancel_event.is_set():
                        return DialogueTurnResult(
                            assistant_text=final_text,
                            tool_calls=recorded_tools,
                            llm_ttft_ms=first_token_ms,
                            llm_total_ms=round((time.perf_counter() - turn_start) * 1000.0, 2),
                            prompt_tokens=total_prompt_tokens,
                            completion_tokens=total_completion_tokens,
                            model_used=model,
                            cancelled=True,
                        )
                    await on_sentence(sentence)
                remainder = chunker.flush()
                if remainder and (cancel_event is None or not cancel_event.is_set()):
                    await on_sentence(remainder)
            break

        return DialogueTurnResult(
            assistant_text=final_text,
            tool_calls=recorded_tools,
            llm_ttft_ms=first_token_ms,
            llm_total_ms=round((time.perf_counter() - turn_start) * 1000.0, 2),
            prompt_tokens=total_prompt_tokens,
            completion_tokens=total_completion_tokens,
            model_used=model,
            cancelled=bool(cancel_event and cancel_event.is_set()),
        )
