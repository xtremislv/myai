"""The one way the app calls the model, with metrics + tracing.

LLM_PROVIDER=vllm (default): the local vLLM server's OpenAI-compatible endpoint.
LLM_PROVIDER=anthropic: Claude through the Anthropic API (app/llm/anthropic_backend.py converts the same
messages and tools, so callers don't change)."""
from __future__ import annotations

import json
import logging
import os
import re
import sys
import threading
import time
from collections.abc import Callable
from contextvars import ContextVar
from typing import Any

from openai import OpenAI

from app.config import get_settings
from app.llm.governor import Paused
from app.observability import (
    llm_cost_usd_total,
    llm_latency_seconds,
    llm_requests_total,
    llm_task_tokens_total,
    llm_tier_calls_total,
    llm_tokens_total,
    tracer,
)
from app.orchestrator.clock import place_clock

logger = logging.getLogger(__name__)
_settings = get_settings()
_client = OpenAI(base_url=_settings.llm_base_url, api_key=_settings.llm_api_key)


def using_claude() -> bool:
    return _settings.llm_provider == "anthropic"

# Where the words of a streaming reply go as they arrive. Unset except during a streamed chat.
token_sink: ContextVar[Callable[[str], None] | None] = ContextVar("token_sink", default=None)


# Functions that only pass a call through: the task is whoever called them.
_PASS_THROUGH = {"chat", "_chat", "<lambda>", "ask", "_ask", "run", "call"}
_usage_lock = threading.Lock()


def caller_task(depth: int = 2) -> str:
    """The app function that asked for this model call ("scout.judge", "orchestrator.nodes.agent"), found on
    the stack, so every call is counted by task without tagging call sites. "other" outside the app."""
    frame = sys._getframe(depth)
    while frame is not None:
        module = frame.f_globals.get("__name__", "")
        name = frame.f_code.co_name
        if module.startswith("app.") and not module.startswith("app.llm") and name not in _PASS_THROUGH:
            return f"{module.removeprefix('app.')}.{name}"
        frame = frame.f_back
    return "other"


def _record_usage(model: str, usage, task: str = "other") -> None:
    if not usage:
        return
    llm_tokens_total.labels(model=model, kind="prompt").inc(usage.prompt_tokens)
    llm_tokens_total.labels(model=model, kind="completion").inc(usage.completion_tokens)
    llm_task_tokens_total.labels(task=task, kind="prompt").inc(usage.prompt_tokens)
    llm_task_tokens_total.labels(task=task, kind="completion").inc(usage.completion_tokens)
    path = _settings.llm_usage_log
    if not path:
        return
    details = getattr(usage, "prompt_tokens_details", None)
    line = json.dumps({"t": round(time.time(), 1), "task": task, "m": model, "in": usage.prompt_tokens,
                       "out": usage.completion_tokens, "cached": getattr(details, "cached_tokens", None),
                       "proc": os.path.basename(sys.argv[0] or "")[:40]})
    try:  # counts only, never content: private chats stay unlogged
        with _usage_lock, open(path, "a", encoding="utf-8") as f:
            f.write(line + "\n")
    except OSError:
        pass


# Gemma 4 sometimes emits its (empty) thinking channel as text: "<|channel>thought\n<channel|>".
# Sometimes the block is never closed: the whole reply is "<|channel>thought" and the model stops
# (seen 2026-11-04 mid-checkout, where it ended the run with that as the "answer").
_THOUGHT = re.compile(r"<\|channel\>.*?<channel\|>\s*", re.DOTALL)
_UNCLOSED = re.compile(r"<\|channel\>\s*(?:thought\b)?\s*", re.DOTALL)
_MARKER = re.compile(r"<\|channel\>|<channel\|>")
UNCLOSED_KEEP_CHARS = 40  # text after an unclosed marker longer than this is kept as the answer


def strip_thoughts(text: str) -> str:
    """The reply without Gemma's thinking-channel blocks or stray channel markers. An unclosed
    block counts as thinking unless real text follows it; an empty result makes the agent retry."""
    if "<|channel>" not in text and "<channel|>" not in text:
        return text
    text = _THOUGHT.sub("", text)
    match = _UNCLOSED.search(text)
    if match:
        after = text[match.end():]
        text = text[:match.start()] + (after if len(after.strip()) > UNCLOSED_KEEP_CHARS else "")
    return _MARKER.sub("", text).strip()


class _ThoughtFilter:
    """Passes streamed words on, holding back a leading thought-channel block until it ends."""

    def __init__(self, sink: Callable[[str], None]) -> None:
        self._sink = sink
        self._held = ""
        self._open = True  # still at the start, where a thought block can appear

    def feed(self, text: str) -> None:
        if not self._open:
            self._sink(text)
            return
        self._held += text
        if "<|channel>" in self._held:
            if "<channel|>" not in self._held:
                return
            self._held = strip_thoughts(self._held)
        elif len(self._held) < len("<|channel>") and "<|channel>".startswith(self._held.lstrip()):
            return
        self._open = False
        if self._held:
            self._sink(self._held)
        self._held = ""

    def flush(self) -> None:
        if self._held:
            self._sink(strip_thoughts(self._held))
            self._held = ""


def _assembled(streamed: dict[int, dict[str, str]]) -> list[dict[str, Any]]:
    calls = []
    for index in sorted(streamed):
        slot = streamed[index]
        if not slot["name"]:
            continue
        try:
            args: Any = json.loads(slot["args"] or "{}")
        except json.JSONDecodeError:
            args = slot["args"]
        calls.append({"id": slot["id"] or f"call_{index}", "name": slot["name"], "args": args})
    return calls


YIELD_POLL_SECONDS = 0.25  # how often a background call checks whether to give way


class _GaveWay(threading.Event):
    done: threading.Event


def _watch(chunks, stop_if: Callable[[], bool]) -> _GaveWay:
    """Close a background call's stream as soon as stop_if() says live work needs the room, even
    while the model is still reading the prompt (when no pieces arrive to check between). The
    model server cancels a request whose connection closes."""
    gave_way = _GaveWay()
    gave_way.done = threading.Event()

    def watch() -> None:
        while not gave_way.done.wait(YIELD_POLL_SECONDS):
            if stop_if():
                gave_way.set()
                try:
                    chunks.response.close()
                except Exception:  # noqa: BLE001 - already closed
                    pass
                return

    threading.Thread(target=watch, daemon=True, name="llm-yield").start()
    return gave_way


def _discard(_text: str) -> None:
    pass


class Reply(str):
    """The model's text. With tools offered, `tool_calls` holds the calls it asked for, each
    {"id", "name", "args"}; args is a dict, or the raw string if it wasn't valid JSON."""

    tool_calls: list[dict[str, Any]]

    def __new__(cls, text: str, tool_calls: list[dict[str, Any]] | None = None) -> Reply:
        obj = super().__new__(cls, text)
        obj.tool_calls = tool_calls or []
        return obj


# Prompts are measured roughly (no tokenizer here): Gemma averages ~4 characters per token on
# English, less on JSON and other scripts, so 3 keeps a margin.
CHARS_PER_TOKEN = 3
CONTEXT_MARGIN_TOKENS = 512
MIN_REPLY_TOKENS = 256


IMAGE_TOKENS = 1600  # what one picture costs the model (Claude: ~(width x height) / 750, capped ~1.6k)


def _without_images(message: dict) -> tuple[dict, int]:
    """(the message with its pictures taken out, how many there were): a base64 picture is ~100k
    characters but ~1.6k tokens, so it is counted by IMAGE_TOKENS, not by its length."""
    content = message.get("content")
    if not isinstance(content, list):
        return message, 0
    kept = [p for p in content if not (isinstance(p, dict) and p.get("type") == "image_url")]
    return {**message, "content": kept}, len(content) - len(kept)


def _estimate_tokens(messages: list[dict], tools: list | None = None) -> int:
    size, images = 0, 0
    for m in messages:
        bare, n = _without_images(m)
        size += len(json.dumps(bare, ensure_ascii=False, default=str))
        images += n
    size += images * IMAGE_TOKENS * CHARS_PER_TOKEN
    if tools:
        size += len(json.dumps(tools, ensure_ascii=False, default=str))
    return size // CHARS_PER_TOKEN


def fit_to_context(messages: list[dict], tools: list | None, max_tokens: int,
                   context: int | None = None) -> tuple[list[dict], int]:
    """The messages and reply length that fit the model's context window. Oldest turns go
    first; system messages and the latest turn always stay, and what's left starts on a user
    turn so no tool result is cut off from its call. The reply length shrinks only if dropping
    turns isn't enough."""
    context = context or _settings.llm_context_tokens
    budget = context - max_tokens - CONTEXT_MARGIN_TOKENS
    if _estimate_tokens(messages, tools) <= budget:
        return messages, max_tokens
    system = [m for m in messages if m.get("role") == "system"]
    rest = [m for m in messages if m.get("role") != "system"]
    users = [i for i, m in enumerate(rest) if m.get("role") == "user"]
    for start in users[1:]:  # drop whole turns, oldest first, never the last one
        rest_now = rest[start:]
        if _estimate_tokens(system + rest_now, tools) <= budget:
            return [*system, *rest_now], max_tokens
    kept = [*system, *(rest[users[-1]:] if users else rest)]
    room = context - CONTEXT_MARGIN_TOKENS - _estimate_tokens(kept, tools)
    return kept, max(MIN_REPLY_TOKENS, min(max_tokens, room))


def _for_model(message: dict) -> dict:
    """One stored message in the shape the API wants. Native tool calls keep their ids so the
    chat template can pair each result with its call. Older tool results with no id are sent
    as a labelled user turn: Gemma's template silently drops a tool message it can't pair."""
    if message["role"] == "tool":
        if message.get("tool_call_id"):
            return {
                "role": "tool", "tool_call_id": message["tool_call_id"],
                "name": message.get("name", ""), "content": message["content"],
            }
        return {"role": "user", "content": f"Tool result:\n{message['content']}"}
    out = {"role": message["role"], "content": message.get("content") or ""}
    if message["role"] == "assistant" and message.get("tool_calls"):
        out["tool_calls"] = message["tool_calls"]
    return out


def _calls(message) -> list[dict[str, Any]]:
    calls = []
    for tc in getattr(message, "tool_calls", None) or []:
        raw = tc.function.arguments or "{}"
        try:
            args: Any = json.loads(raw)
        except json.JSONDecodeError:
            args = raw  # reported back to the model as invalid arguments
        calls.append({"id": tc.id, "name": tc.function.name, "args": args})
    return calls


def chat(
    messages: list[dict],
    *,
    model: str | None = None,
    stream: bool = False,
    tools: list[dict] | None = None,
    tool_choice: str | None = None,
    **kwargs,
) -> Reply:
    """One model call. Background work waits for a slot that shrinks while people are chatting
    (app/llm/governor.py); everything else counts as live load."""
    from app.llm.governor import background, governor

    kwargs.setdefault("task", caller_task())
    if using_claude():  # no shared GPU to give way on: background work only takes a few of the slots
        from app.llm import anthropic_backend

        if background.get():
            with anthropic_backend.background_slot():
                return _claude(messages, model=model, stream=stream, tools=tools, tool_choice=tool_choice, **kwargs)
        return _claude(messages, model=model, stream=stream, tools=tools, tool_choice=tool_choice, **kwargs)
    if background.get():
        return governor.run(lambda should_yield: _chat(
            messages, model=model, stream=stream, tools=tools, tool_choice=tool_choice, stop_if=should_yield, **kwargs))
    with governor.live():
        return _chat(messages, model=model, stream=stream, tools=tools, tool_choice=tool_choice, **kwargs)


def _chat(
    messages: list[dict],
    *,
    model: str | None = None,
    stream: bool = False,
    tools: list[dict] | None = None,
    tool_choice: str | None = None,
    stop_if: Callable[[], bool] | None = None,
    **kwargs,
) -> Reply:
    """Single completion. messages = [{"role": "...", "content": "..."}].

    stream=True marks this call as the one producing the user-visible reply: if a streamed
    chat is in progress its words also go to token_sink as they arrive. The full text is
    returned either way, so the graph behaves the same.

    tools offers native function calling (vLLM needs --enable-auto-tool-choice and a
    --tool-call-parser); the calls come back on Reply.tool_calls. With tools and stream=True
    (private chat), words still stream; if the turn ends in tool calls, those words were only
    a preamble, and the chat replaces everything streamed with the final reply when it's done.
    """
    sink = token_sink.get() if stream else None
    if stop_if is not None and sink is None:
        sink = _discard  # stream, so the call can be stopped part-way
    model = model or _settings.llm_model
    params = {
        "model": model,
        "temperature": kwargs.get("temperature", _settings.llm_temperature),
    }
    params["messages"], params["max_tokens"] = fit_to_context(
        [_for_model(m) for m in place_clock(messages)], tools, kwargs.get("max_tokens", _settings.llm_max_tokens))
    if tools:
        params["tools"] = tools
        params["tool_choice"] = tool_choice or "auto"
    if kwargs.get("timeout"):  # seconds for this call (the client's default is 10 minutes, retried twice)
        params["timeout"] = kwargs["timeout"]
    with tracer.start_as_current_span("llm.chat") as span:
        span.set_attribute("llm.model", model)
        start = time.perf_counter()
        try:
            if sink is None:
                resp = _client.chat.completions.create(**params)
            else:
                parts = []
                usage = None
                streamed_calls: dict[int, dict[str, str]] = {}
                out = _ThoughtFilter(sink)
                chunks = _client.chat.completions.create(
                    **params, stream=True, stream_options={"include_usage": True}
                )
                gave_way = _watch(chunks, stop_if) if stop_if is not None else None
                try:
                    for chunk in chunks:
                        usage = getattr(chunk, "usage", None) or usage
                        if not chunk.choices:
                            continue
                        delta = chunk.choices[0].delta
                        if delta.content:
                            parts.append(delta.content)
                            out.feed(delta.content)
                        for tc in getattr(delta, "tool_calls", None) or []:
                            slot = streamed_calls.setdefault(tc.index, {"id": "", "name": "", "args": ""})
                            slot["id"] = tc.id or slot["id"]
                            if tc.function is not None:
                                slot["name"] += tc.function.name or ""
                                slot["args"] += tc.function.arguments or ""
                except Exception:
                    if gave_way is not None and gave_way.is_set():
                        raise Paused from None
                    raise
                finally:
                    if gave_way is not None:
                        gave_way.done.set()
                if gave_way is not None and gave_way.is_set():
                    raise Paused  # closed just as it ended: the reply may be cut short
                out.flush()
            llm_requests_total.labels(model=model, status="ok").inc()
        except Paused:
            llm_requests_total.labels(model=model, status="paused").inc()
            raise
        except Exception:
            llm_requests_total.labels(model=model, status="error").inc()
            raise
        finally:
            llm_latency_seconds.labels(model=model).observe(time.perf_counter() - start)

        if sink is not None:
            _record_usage(model, usage, kwargs.get("task", "other"))
            return Reply(strip_thoughts("".join(parts)), _assembled(streamed_calls))
        _record_usage(model, resp.usage, kwargs.get("task", "other"))
        message = resp.choices[0].message
        span.set_attribute("llm.tool_calls", len(getattr(message, "tool_calls", None) or []))
        return Reply(strip_thoughts(message.content or ""), _calls(message))


# Failures worth one try on another model: overloaded (529), server errors, rate limits (they are per model),
# timeouts and dropped connections. Never a bad request, a refused key or an empty credit balance.
_SWITCH_STATUSES = (408, 429, 500, 502, 503, 504, 529)


def _fallback(exc: Exception, choice, said: list[bool]):
    """The model to try once after an API failure, or None (owner, 2026-11-18: switch models when stuck).
    Not once words were streamed to the person (they'd see the answer twice), and not for a model the
    caller asked for by name."""
    from app.llm import credit, model_manager

    if said or choice.reason == "asked for by the caller" or credit.is_out_of_credit(exc):
        return None
    status = getattr(exc, "status_code", None)
    name = type(exc).__name__
    if status not in _SWITCH_STATUSES and name not in ("APITimeoutError", "APIConnectionError", "OverloadedError",
                                                       "InternalServerError", "RateLimitError"):
        return None
    tier = model_manager.FALLBACK_TIER.get(choice.tier)
    if tier in ("complex", "deep") and choice.tier in ("light", "standard") \
            and model_manager.month_summary()["mode"] != "normal":
        tier = "light"  # over, or on course to pass, the month's budget: an outage doesn't switch to a dearer model
    model = model_manager.models().get(tier or "")
    if not model or model == choice.model:
        return None
    return model_manager.Choice(tier, model, f"{choice.reason}; switched after {name}")


def _claude(
    messages: list[dict],
    *,
    model: str | None = None,
    stream: bool = False,
    tools: list[dict] | None = None,
    tool_choice: str | None = None,
    **kwargs,
) -> Reply:
    """_chat for LLM_PROVIDER=anthropic: same arguments, same Reply (temperature is not sent)."""
    from app.llm import anthropic_backend as claude
    from app.llm import model_manager
    from app.llm.governor import background

    task = kwargs.get("task", "other")
    choice = model_manager.choose(task, messages, tools, requested=model, background=background.get())
    model = choice.model
    sink = token_sink.get() if stream else None
    said: list[bool] = []
    if sink is not None:
        outer = sink

        def sink(text: str) -> None:  # noqa: F811 - the same sink, noting that words reached the person
            said.append(True)
            outer(text)
    convo, max_tokens = fit_to_context(
        [_for_model(m) for m in place_clock(messages)], tools, kwargs.get("max_tokens", _settings.llm_max_tokens))
    request = claude.params(convo, model=model, max_tokens=max_tokens, tools=tools, tool_choice=tool_choice)
    with tracer.start_as_current_span("llm.chat") as span:
        span.set_attribute("llm.model", model)
        span.set_attribute("llm.tier", choice.tier)
        start = time.perf_counter()
        try:
            try:
                text, calls, usage, raw = claude.call(request, sink, timeout=kwargs.get("timeout"))
            except Exception as exc:
                fallback = _fallback(exc, choice, said)
                if fallback is None:
                    raise
                llm_requests_total.labels(model=model, status="error").inc()
                logger.warning("model switch after an API error: %s -> %s (%s)", choice.tier, fallback.tier,
                               type(exc).__name__)
                choice, model = fallback, fallback.model
                span.set_attribute("llm.model", model)
                request = claude.params(convo, model=model, max_tokens=max_tokens, tools=tools, tool_choice=tool_choice)
                text, calls, usage, raw = claude.call(request, sink, timeout=kwargs.get("timeout"))
            llm_requests_total.labels(model=model, status="ok").inc()
        except Exception as exc:
            llm_requests_total.labels(model=model, status="error").inc()
            from app.llm import credit

            if credit.is_out_of_credit(exc):
                credit.mark_empty()  # the scheduler alerts the admins (credit.check)
            raise
        finally:
            llm_latency_seconds.labels(model=model).observe(time.perf_counter() - start)
        _record_usage(model, usage, task)
        usd = model_manager.record(choice.tier, model, raw)
        llm_tier_calls_total.labels(tier=choice.tier, model=model).inc()
        llm_cost_usd_total.labels(tier=choice.tier, model=model).inc(usd)
        span.set_attribute("llm.tool_calls", len(calls))
        return Reply(text, calls)
