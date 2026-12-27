"""
Warm the chat model while the user types. On a 16 GB Mac a local model's weights get pushed out of
memory when it sits idle, and the first request then waits ~10-20 s before the first word. A tiny
request with the router's prompt (max one token) pages the model back in and leaves that prompt in
the server's cache, so pressing Enter starts work right away.

Only for models on this Mac (LM Studio, Ollama, the built-in engine), at most once a minute, and
never while a chat is already using the model. Sooner when a long prompt (an answer written from web pages,
a browser task step) has run since: the server's prompt cache is small (8k tokens on a 16 GB Mac), so those
push the router's prompt out, and re-reading it costs ~4-6 s on the next question. Also starts Xod's browser,
so the first search doesn't wait for it, and runs once more after each answer, while the model is idle.
"""
import asyncio
import logging
import time
from typing import Any, Dict

logger = logging.getLogger("xod.warmup")

EVERY = 60.0
BIG_PROMPT_CHARS = 2500       # a prompt this long can push the router's prompt out of the server's cache
_last = 0.0
_dirty = False
_suspended = {}
_task: "asyncio.Task | None" = None


def skip_reason() -> str:
    """Speculative work must never wake the browser or model in approvals-only mode."""
    from app.services import inference_control, run_mode, runtime_limits, soul
    if inference_control.paused():
        return "inference paused"
    if run_mode.background_active() or run_mode.lightweight_active():
        return "saving memory"
    if soul._busy or runtime_limits.local_inference_busy():
        return "foreground work"
    return ""


def note_prompt(messages: Any, task: "str | None" = None) -> None:
    """Called by llm_service for every request: a long one means the router's prompt may no longer be cached."""
    global _dirty
    if task == "router":
        return
    try:
        size = sum(len(m.get("content") if isinstance(m.get("content"), str) else str(m.get("content"))) for m in messages)
    except Exception:
        return
    if size > BIG_PROMPT_CHARS:
        _dirty = True


async def _warm(spoken: bool = False, delay: float = 0.0) -> None:
    from app.agent.researcher import AgenticResearcher
    from app.services.llm import llm_service
    from app.services import web_reader
    global _dirty, _last
    if delay:
        await asyncio.sleep(delay)
    # Closing the window or pausing inference during the post-answer delay
    # invalidates the pending warmup. Allow the next foreground request immediately.
    if skip_reason():
        _last = 0.0
        return
    asyncio.ensure_future(web_reader.warm())
    _dirty = False
    try:
        # Prefill ONLY the router prompt: on single-slot KV-cache servers like Underkeel,
        # sending a second prompt (such as UNDERSTAND_PROMPT) immediately evicts the
        # router prompt from the KV cache, turning the next chat turn into a cold prefill.
        await llm_service.prefill(AgenticResearcher.router_messages("hi", [], spoken=spoken))
    except Exception as e:
        logger.debug(f"warm-up skipped: {e}")


def after_turn(events, spoken=False, session_id=None):
    """Direct continuations do not use the router. Skip focus/typing warmup too."""
    now = time.monotonic()
    for key, until in list(_suspended.items()):
        if until <= now or key == session_id:
            _suspended.pop(key, None)
    for event in reversed(events):
        # A verified draft export can lead directly to ledger reconciliation.
        # On single-slot engines a router prefill here delays that review.
        draft_read = (event.get("type") == "tool_result" and event.get("name") == "computer_read_file"
                      and event.get("id") in ("draft_read", "draft_read_1", "draft_read_2")
                      and isinstance(event.get("data"), dict) and event["data"].get("success") is True)
        if draft_read or event.get("type") == "lookup_clarification" or (
                event.get("type") == "tool_result" and event.get("name") == "browser_run_mission"
                and (event.get("data") or {}).get("status") in ("needs_input", "needs_confirmation", "needs_steer")):
            if session_id:
                _suspended[session_id] = now + EVERY
            return
    warm(spoken=spoken, after_answer=True)


def warm(spoken: bool = False, after_answer: bool = False, session_id=None) -> Dict[str, Any]:
    """spoken: a conversation is starting, so warm the out-loud version of the router prompt. after_answer: an
    answer just finished; get ready for the next question while the person reads."""
    global _last, _task
    if session_id and _suspended.get(session_id, 0) > time.monotonic():
        return {"warmed": False, "reason": "task awaiting reply"}
    reason = skip_reason()
    if reason:
        return {"warmed": False, "reason": reason}
    from app.services.llm import llm_service, LOCAL_PROVIDERS
    info = llm_service.get_endpoint_info()
    if info.get("provider") not in LOCAL_PROVIDERS:
        return {"warmed": False, "reason": "not a local model"}
    now = time.time()
    if _task and not _task.done():
        return {"warmed": False, "reason": "warming"}
    if now - _last < EVERY and not spoken and not _dirty:
        return {"warmed": False, "reason": "recently warmed"}
    _last = now
    _task = asyncio.create_task(_warm(spoken, delay=1.5 if after_answer else 0.0))
    return {"warmed": True}
