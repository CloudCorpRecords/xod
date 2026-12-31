import re
import time
import os
import asyncio
import contextlib
import contextvars
import json
import httpx
import logging
from typing import List, Dict, Any, Optional, AsyncGenerator, Tuple, Callable
from app.config import settings
from app.services import ollama_context
from app.services.runtime_limits import inference, slot
from app.services.model_hub import CLOUD_DEFAULTS, cloud_base_url
from app.services import run_observability as run_obs

logger = logging.getLogger("llm")

# Local models are slow to produce the first token on big prompts; only the
# connect step should fail fast.
LLM_TIMEOUT = httpx.Timeout(connect=10.0, read=300.0, write=30.0, pool=10.0)
RETRYABLE_STATUS = {408, 429, 500, 502, 503, 504}
MAX_ATTEMPTS = 3


def _valid_tool_batch(calls):
    """Do not release any sibling call if one is incomplete or ambiguous."""
    def unique_object(pairs):
        data = dict(pairs)
        if len(data) != len(pairs):
            raise ValueError("duplicate argument key")
        return data

    def invalid_number(value):
        raise ValueError("non-finite argument")

    seen = set()
    try:
        for call in calls:
            ident = call["id"]
            fn = call["function"]
            if not isinstance(ident, str) or ident in seen or not fn["name"].strip():
                return False
            seen.add(ident)
            args = json.loads(fn["arguments"], object_pairs_hook=unique_object, parse_constant=invalid_number)
            if not isinstance(args, dict):
                return False
    except (ValueError, TypeError, KeyError, AttributeError, RecursionError):
        return False
    return True


def _account_error(body: str) -> Optional[str]:
    try:
        error = json.loads(body).get("error")
    except (AttributeError, TypeError, ValueError):
        return None
    if isinstance(error, dict):
        for code in ("billing_not_active", "insufficient_quota", "billing_hard_limit_reached"):
            if code in (error.get("code"), error.get("type")):
                return code
    return None


def _retry_delay(response: httpx.Response, attempt: int) -> Optional[float]:
    """Honor a provider's backoff without leaving an agent hanging for minutes."""
    from email.utils import parsedate_to_datetime
    import math
    if response.status_code == 429 and _account_error(response.text):
        return None
    raw = response.headers.get("retry-after", "")
    delay = 1.5 * attempt
    if raw:
        try:
            delay = float(raw)
        except ValueError:
            try:
                delay = parsedate_to_datetime(raw).timestamp() - time.time()
            except (ValueError, TypeError, OverflowError, OSError):
                pass
    if not math.isfinite(delay):
        delay = 1.5 * attempt
    return max(0.25, delay) if delay <= 30 else None


# Reasoning models (Gemma 4, Qwen 3, DeepSeek R1...) spend part of max_tokens
# thinking before they answer. Structured JSON steps need room for both.
JSON_MIN_TOKENS = 1500


def parse_llm_json(text: str, *, salvage: bool = True) -> Dict[str, Any]:
    """
    Best-effort extraction of a JSON object from model output.
    Handles ```json fences, prose before/after the object, trailing commas,
    and output that was cut off mid-object (salvages every complete field).
    Returns {} if nothing usable is found.
    """
    if not text:
        return {}
    start = text.find("{")
    if start == -1:
        return {}
    body = text[start:]

    # 1. First balanced object, ignoring braces inside strings.
    depth, in_str, esc = 0, False, False
    for i, ch in enumerate(body):
        if in_str:
            if esc:
                esc = False
            elif ch == "\\":
                esc = True
            elif ch == '"':
                in_str = False
            continue
        if ch == '"':
            in_str = True
        elif ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                candidate = re.sub(r",\s*([}\]])", r"\1", body[: i + 1])
                try:
                    return json.loads(candidate)
                except json.JSONDecodeError:
                    break

    if not salvage:
        return {}

    # 2. Truncated output: walk back to the last cleanly finished value and
    #    close whatever brackets are still open.
    for cut in range(len(body), 0, -1):
        if body[cut - 1] not in '}]"0123456789eluf':  # ends of values: } ] " digits true/false/null
            continue
        snippet = body[:cut]
        stack, in_str, esc = [], False, False
        for ch in snippet:
            if in_str:
                if esc:
                    esc = False
                elif ch == "\\":
                    esc = True
                elif ch == '"':
                    in_str = False
                continue
            if ch == '"':
                in_str = True
            elif ch in "{[":
                stack.append("}" if ch == "{" else "]")
            elif ch in "}]" and stack:
                stack.pop()
        if in_str:
            continue
        candidate = re.sub(r",\s*$", "", snippet) + "".join(reversed(stack))
        candidate = re.sub(r",\s*([}\]])", r"\1", candidate)
        try:
            parsed = json.loads(candidate)
            if isinstance(parsed, dict):
                logger.warning("Recovered truncated JSON from model output (%d chars dropped)", len(body) - cut)
                return parsed
        except json.JSONDecodeError:
            continue
    return {}


CLOUD_PROVIDERS = ("openai", "gemini", "groq", "openrouter", "fireworks", "anthropic", "custom")   # custom: an online server you added
# Models on this computer. "underkeel": the Underkeel engine, Xod's own first choice, supervised by
# services/underkeel_engine.py. "local": any other OpenAI-compatible server here (llama.cpp, Jan, KoboldCpp,
# GPT4All…), found by services/autoconnect.py.
LOCAL_PROVIDERS = ("underkeel", "xod", "lm_studio", "ollama", "local")
ENDS_WITH_DONE = ("ollama", "lm_studio", "underkeel")   # local servers that always finish a stream with [DONE]
PROVIDER_NAMES = {"underkeel": "Underkeel", "ollama": "Ollama", "lm_studio": "LM Studio", "xod": "The built-in model", "local": "The local model server", "openai": "OpenAI",
                  "gemini": "Gemini", "groq": "Groq", "openrouter": "OpenRouter", "fireworks": "Fireworks", "anthropic": "Claude",
                  "custom": "Your model server"}

# A split GGUF is ONE model stored as several files ("Name-00001-of-00003",
# "Name-00002-of-00003", ...). Underkeel's catalog lists every file, so the raw
# list shows each part as if it were a model of its own — and the same model
# again when two of the engine's stores hold a copy. Every Xod surface reads
# the normalized list instead: parts grouped under the model's name (the first
# part kept as load_key, the name the engine itself loads by), duplicates
# merged, sizes summed across parts. One naming everywhere: a split model is
# its base name, picked or loaded.
_UK_SHARD_RE = re.compile(r"^(?P<base>.+)-(?P<idx>\d{5})-of-(?P<total>\d{5})$")


def underkeel_base_name(name: str) -> str:
    """The model a name belongs to: a split-GGUF part maps to its base name."""
    m = _UK_SHARD_RE.match(name or "")
    return m.group("base") if m else (name or "")


def _normalize_underkeel_models(models: List[Dict[str, Any]], loaded: Optional[str]) -> List[Dict[str, Any]]:
    """Groups split GGUFs and merges duplicates in the engine's raw model list."""
    out: List[Dict[str, Any]] = []
    by_key: Dict[str, Dict[str, Any]] = {}
    loaded_base = underkeel_base_name(loaded) if loaded else None
    for m in models:
        raw_key = m.get("key") or ""
        key = underkeel_base_name(raw_key)
        if not key:
            continue
        shard = _UK_SHARD_RE.match(raw_key)
        row = by_key.get(key)
        if row is None:
            row = dict(m)
            row["key"] = key
            row["display_name"] = key
            row["is_loaded"] = bool(m.get("is_loaded")) or key == loaded_base
            if shard:
                row["parts"] = int(shard.group("total"))
                row["load_key"] = raw_key
            by_key[key] = row
            out.append(row)
            continue
        # A later part of a split model, or a second copy of one already
        # listed: fold it into the one row. Parts add their size; a duplicate
        # copy does not (it is the same bytes in another store).
        if shard:
            if m.get("size_gb"):
                row["size_gb"] = round((row.get("size_gb") or 0) + m["size_gb"], 2)
            if int(shard.group("idx")) == 1:
                row["load_key"] = raw_key
        row["is_loaded"] = bool(row.get("is_loaded")) or bool(m.get("is_loaded")) or key == loaded_base
        if m.get("context_length") and (not row.get("context_length") or m["context_length"] > row["context_length"]):
            row["context_length"] = m["context_length"]
    return out


CLOUD_THINK_HEADROOM = 2048      # tokens a cloud reasoning model may spend thinking before the answer even starts
_no_effort: set = set()          # (provider, model) that rejected reasoning_effort


# The built-in engine (mlx_lm.server) is never quiet for long while it works: it sends a keep-alive line every few
# seconds while it reads the prompt, then the answer as it writes it. After this long with nothing at all, Xod checks
# whether it's still at work (local_engine.responsive) and restarts it if not, instead of waiting out LLM_TIMEOUT.
XOD_QUIET = 45.0
XOD_TIMEOUT = httpx.Timeout(connect=10.0, read=None, write=30.0, pool=10.0)   # waits are timed by _watched instead
ENGINE_RESTARTING = "The built-in model stopped answering, so I'm restarting it…"
ENGINE_RESTARTED = "The built-in model stopped answering, so I restarted it."
# Whoever runs a task can listen for those (the browser mission shows them): a function taking the text.
engine_notice: contextvars.ContextVar[Optional[Callable[[str], None]]] = contextvars.ContextVar("engine_notice", default=None)


class EngineStuck(Exception):
    """The built-in engine went quiet and isn't working on anything (internal: the caller restarts it)."""


class EngineUnresponsive(Exception):
    """The built-in engine stopped answering and a restart didn't help."""


class StreamStalled(Exception):
    """A local model server (LM Studio, Ollama, ...) sent no output for too long. Before this,
    only the built-in engine had a quiet watchdog (_watched); every other local provider's
    stream waited out the raw httpx read timeout of 300 s, so one wedged generation burned
    five minutes before the step could fail and retry (long-form Run 4, 2026-11-08)."""

    def __init__(self, quiet: float):
        super().__init__(f"no output for {quiet:.0f}s")
        self.quiet = quiet


def _local_stall_limits() -> Tuple[float, float]:
    """(first-output, between-output) quiet limits in seconds for local providers other than
    the built-in engine. First output gets the longer window: a local model reading a big
    prompt (prefill) is quiet legitimately, while a generation that has started and then
    goes quiet is wedged. Env-overridable for tests and weak hardware."""
    import os
    try:
        first = float(os.environ.get("XOD_LOCAL_STALL_FIRST_SEC", "180"))
    except ValueError:
        first = 180.0
    try:
        between = float(os.environ.get("XOD_LOCAL_STALL_SEC", "90"))
    except ValueError:
        between = 90.0
    return first, between


def _notice(text: str) -> None:
    cb = engine_notice.get()
    if cb:
        try:
            cb(text)
        except Exception:
            pass


class UnderkeelBusyTimeout(Exception):
    """Do not enqueue a duplicate when a CPU request may still be running."""


async def _wait_underkeel(aw, info, quiet, *, ceiling=900.0):
    """Keep a single in-flight request alive only while the selected CPU backend is busy."""
    pending = asyncio.ensure_future(aw)
    deadline = time.monotonic() + max(quiet, ceiling)
    delay = quiet
    extended = False
    try:
        while True:
            done, _ = await asyncio.wait({pending}, timeout=delay)
            if done:
                return pending.result()
            root = str(info.get("base_url") or "").rstrip("/")
            state = None
            if root.endswith("/v1") and time.monotonic() < deadline:
                state = await llm_service._underkeel_status_json(root[:-3], force=True)
            if pending.done():
                return pending.result()
            if (not state or state.get("engine") != "underkeel" or state.get("execution_path") != "cpu"
                    or state.get("busy") is not True or time.monotonic() >= deadline):
                if extended:
                    raise UnderkeelBusyTimeout("Underkeel stopped responding during CPU inference. No duplicate request was sent.")
                raise httpx.ReadTimeout("Underkeel did not respond before the local timeout.")
            if not extended:
                _notice("Underkeel is processing the request on CPU. Waiting for the same request…")
                extended = True
            delay = min(30.0, max(0.0, deadline - time.monotonic()))
    finally:
        if not pending.done():
            pending.cancel()
        await asyncio.gather(pending, return_exceptions=True)


class ProviderAccountError(RuntimeError):
    """A provider account problem that retrying the same plan cannot fix."""


class BrowserPlanExpired(TimeoutError):
    """No plan returned within the lifetime of this browser observation."""


async def _planner_response(client, url, payload, headers, info, task, think):
    # A browser step describes one observation. A late plan should not be
    # replayed against a changed page. Let the mission observe again instead.
    if task == "browser_step" and info["provider"] == "fireworks":
        async with asyncio.timeout(30 if think is False else 60):
            return await _watched(client.post(url, json=payload, headers=headers), info)
    return await _watched(client.post(url, json=payload, headers=headers), info)


def _client_timeout(info):
    if info["provider"] == "xod":
        return XOD_TIMEOUT
    if info["provider"] == "underkeel":
        # The shorter application deadlines still apply. Allow the CPU watchdog
        # to extend a busy request without httpx dropping its socket first.
        return httpx.Timeout(connect=LLM_TIMEOUT.connect, read=910.0, write=LLM_TIMEOUT.write, pool=LLM_TIMEOUT.pool)
    return LLM_TIMEOUT


async def _watched(aw: Any, info: Dict[str, Any]) -> Any:
    """Awaits one wait of a request: the whole answer, a stream's first reply, or its next line. For the built-in
    engine, a quiet stretch of XOD_QUIET seconds raises EngineStuck unless the engine is visibly still at work
    (a long tool call, which it sends all at once, or another request it's serving first)."""
    if info["provider"] == "underkeel":
        return await _wait_underkeel(aw, info, LLM_TIMEOUT.read)
    if info["provider"] != "xod":
        return await aw
    from app.services.local_engine import local_engine
    task = asyncio.ensure_future(aw)
    quiet = 0.0
    try:
        while True:
            done, _ = await asyncio.wait({task}, timeout=XOD_QUIET)
            if done:
                return task.result()
            quiet += XOD_QUIET
            if quiet >= LLM_TIMEOUT.read or not await local_engine.responsive():
                raise EngineStuck(f"no output for {quiet:.0f}s")
            logger.info(f"Built-in engine quiet for {quiet:.0f}s but still working; waiting")
    finally:
        if not task.done():
            task.cancel()
        await asyncio.gather(task, return_exceptions=True)


@contextlib.asynccontextmanager
async def _open_stream(client: httpx.AsyncClient, url: str, payload: Dict[str, Any], headers: Dict[str, str], info: Dict[str, Any], *, guard=None):
    """client.stream("POST", ...), with the wait for the first reply watched (see _watched)."""
    queued = time.monotonic()
    async with inference(info):
        if guard:
            guard(info)
        run_obs.request_started(info, payload, (time.monotonic() - queued) * 1000)
        response = await _watched(client.send(client.build_request("POST", url, json=payload, headers=headers), stream=True), info)
        run_obs.response_received(response)
        try:
            yield response
        finally:
            await response.aclose()


async def _lines(response: httpx.Response, info: Dict[str, Any]) -> AsyncGenerator[str, None]:
    """response.aiter_lines(), with each wait watched (see _watched). For local providers
    other than the built-in engine (which _watched already guards), a quiet wait past the
    local stall limit raises StreamStalled instead of waiting out the 300 s httpx read
    timeout: the caller ends the stream as a stall, and whatever the step already landed
    on disk stays landed for the retry to build on."""
    it = response.aiter_lines()
    watched_local = info["provider"] in LOCAL_PROVIDERS and info["provider"] != "xod"
    first_limit, between_limit = _local_stall_limits()
    seen = False
    while True:
        try:
            if (not seen and info["provider"] == "underkeel"
                    and "XOD_LOCAL_STALL_FIRST_SEC" not in os.environ):
                try:
                    line = await _wait_underkeel(it.__anext__(), info, first_limit)
                except httpx.ReadTimeout:
                    raise StreamStalled(first_limit)
            elif watched_local:
                try:
                    line = await asyncio.wait_for(it.__anext__(),
                                                  timeout=between_limit if seen else first_limit)
                except asyncio.TimeoutError:
                    raise StreamStalled(between_limit if seen else first_limit)
            else:
                line = await _watched(it.__anext__(), info)
        except StopAsyncIteration:
            return
        seen = True
        yield line


async def _restart_engine(info: Dict[str, Any], why: str, seen_start: Optional[float]) -> None:
    """Restarts the built-in engine after it stopped answering; EngineUnresponsive if it won't come back."""
    from app.services.local_engine import local_engine
    _notice(ENGINE_RESTARTING)
    try:
        await local_engine.restart(info["model"], why, seen_start)
    except Exception as e:
        raise EngineUnresponsive(f"The built-in model stopped answering, and restarting it didn't work ({e}).")
    _notice(ENGINE_RESTARTED)


def _gave_up() -> EngineUnresponsive:
    return EngineUnresponsive("The built-in model stopped answering, and it still didn't answer after I restarted it. "
                              "Quitting other apps to free memory, or picking a smaller model in Settings, may help.")


async def _recover_underkeel(info, started, *, attempted, partial):
    """Recover a dead owned child once, before any answer or tool call escapes."""
    if attempted or partial or started is None or info.get("provider") != "underkeel":
        return False
    from app.services.underkeel_engine import underkeel_engine as engine, user_off, native_base
    from app.services import inference_policy

    def selected():
        return (not settings.inference_paused and settings.llm_provider == "underkeel"
                and settings.llm_model == info.get("model") and not user_off()
                and inference_policy.allowed() and not engine.adopted
                and (info.get("base_url") or "").rstrip("/") == native_base().rstrip("/") + "/v1")

    if engine.proc is None or not selected():
        return False
    # A broken stream can be observed just before Windows signals process exit.
    if engine.started_at == started and engine.proc.poll() is None:
        await asyncio.sleep(.25)
    if not selected() or engine.proc is None or engine.started_at is None:
        return False
    if engine.started_at == started and engine.proc.poll() is None:
        return False
    try:
        # ensure_running serializes simultaneous recoveries and probes before spawn.
        status = await engine.ensure_running(info["model"])
        return (selected() and engine.ours_running() and engine.started_at != started
                and status.get("engine") == "underkeel"
                and underkeel_base_name(status.get("loaded_model") or "").lower()
                == underkeel_base_name(info["model"]).lower())
    except Exception as exc:
        logger.warning("Underkeel recovery unavailable: %s", type(exc).__name__)
        return False


async def _after_stall(info: Dict[str, Any], e: Exception, engine_start: Optional[float], restarted: bool, said: bool) -> Optional[str]:
    """A stream from the built-in engine stalled. Returns None after restarting it (retry the request), or the error
    to show: it was already restarted once, it won't restart, or half an answer is out (a retry would repeat it)."""
    if restarted:
        return str(_gave_up())
    try:
        await _restart_engine(info, str(e), engine_start)
    except EngineUnresponsive as gone:
        return str(gone)
    if said:
        return "The built-in model stopped answering in the middle of the answer, so I restarted it. Ask again for the rest."
    return None


def _quiet_thinking(payload: Dict[str, Any], info: Dict[str, Any], think: Optional[bool]) -> None:
    """think=False: as little thinking as the model allows, so the answer comes quickly and fits its budget.
    When think is not False, honors the user's Thinking Level setting (low / medium / high)."""
    p = info["provider"]
    if think is not False:
        try:
            from app.services.storage import get_setting
            lvl = (get_setting("thinking_level", "medium") or "medium").strip().lower()
        except Exception:
            lvl = "medium"
        if lvl in ("low", "medium", "high") and p in ("fireworks", "custom", "openai", "openrouter", "ollama", "lm_studio"):
            if (p, info["model"]) not in _no_effort and "reasoning_effort" not in payload:
                payload["reasoning_effort"] = lvl
        return
    if p in ("lm_studio", "ollama"):
        payload["reasoning_effort"] = "none"
    elif p in ("xod", "local", "underkeel"):     # mlx_lm.server, llama.cpp, Underkeel and most other servers read the chat template's switch
        payload["chat_template_kwargs"] = {"enable_thinking": False}
        if p == "underkeel":
            payload["thinking"] = False
    elif p in CLOUD_PROVIDERS:
        if p in ("fireworks", "custom", "openai", "openrouter") and (p, info["model"]) not in _no_effort:
            payload["reasoning_effort"] = "low"
        _bk = "max_completion_tokens" if "max_completion_tokens" in payload else "max_tokens"
        requested = int(payload.get(_bk) or 1024)
        extra = CLOUD_THINK_HEADROOM
        from app.services.long_execution import active
        run = active.get()
        if run:
            # Optional thinking must fit inside the user's output reserve.
            # Leave an oversized explicit request intact so admission rejects it.
            extra = min(extra, max(0, run.cfg["output_tokens"] - requested))
        payload[_bk] = requested + extra


def _effort_rejected(payload: Dict[str, Any], info: Dict[str, Any], status: int, body: str) -> bool:
    """A model that doesn't take reasoning_effort: remember that, drop it, and the caller retries."""
    if status == 400 and "reasoning_effort" in payload and "reason" in (body or "").lower():
        _no_effort.add((info["provider"], info["model"]))
        payload.pop("reasoning_effort", None)
        return True
    return False


# Reasoning effort with function tools (fix round 1, 2026-10-31). OpenAI
# refused a chat/completions request for gpt-6.1-sol that carried function
# tools together with a reasoning effort, HTTP 400: "Function tools with
# reasoning_effort are not supported for gpt-6.1-sol in /v1/chat/completions.
# To use function tools, use /v1/responses or set reasoning_effort to
# 'none'." An Auto-mode subtask died on exactly this and its work was lost.
# Two shapes meet here:
# - _quiet_thinking (think=False) can attach a thinking effort ("low" on
#   Fireworks) to a payload that also carries tools: that effort must not
#   reach a model that refuses the combination.
# - deliberate_stream, the agent/tool stream, attaches no reasoning_effort
#   at all, and the evidenced call still died, so dropping a parameter
#   cannot be the only remedy: the API's own instruction for that shape is
#   an explicit reasoning_effort of "none".
# The refusal names the model, so the one up-front rule follows the model
# id on any route. No other model is named up front: there is no error-text
# evidence for the other rows of the pricing table (gpt-6-astra,
# gpt-6.1-terra, gpt-6-luna, gpt-6-sol, the 5.6, 5.5 and 5.4 rows); the
# reactive handler below covers a model if an endpoint ever teaches it.
#
# Round 3 (2026-10-31): the match is on the BASE model id, not the raw
# string. Model ids reach this layer in routed forms: _build_endpoint
# prefixes a Fireworks model with "accounts/fireworks/models/", other
# routes carry "provider/model" ids, and the pricing table attests dated
# snapshot ids (lookup_price: "gpt-4o-2024-08-06" shares the "gpt-4o"
# row). The exact-string match silently missed every one of those forms,
# so a tools call for the evidenced model went out without the
# prescribed "none" and depended on the reactive handler to survive;
# on a path with no retry loop (model_scores._ask before round 3) it
# simply died, the re-run 2 mission subtask shape.
_TOOLS_EFFORT_NONE_MODELS = ("gpt-6.1-sol",)
_tools_effort_learned: Dict[Tuple[str, str], str] = {}   # (provider, model) -> "none" or "omit", tools calls only


def _base_model_id(model: Any) -> str:
    """The model id with any route prefix and dated snapshot suffix
    removed: "accounts/fireworks/models/gpt-6.1-sol", "openai/gpt-6.1-sol"
    and "gpt-6.1-sol-2026-10-31" are the same model as "gpt-6.1-sol"."""
    m = str(model or "").lower().rsplit("/", 1)[-1]
    return re.sub(r"-\d{4}-\d{2}-\d{2}$", "", m)


def _tools_effort_mode(info: Dict[str, Any], has_tools: bool) -> Optional[str]:
    """How a tools call for this pair must treat reasoning_effort: "none",
    "omit", or None (leave the payload as it is). Tools calls only: a call
    without tools keeps its current behaviour, and the learned remedies
    below are scoped the same way, unlike _no_effort above."""
    if not has_tools:
        return None
    pair = (info.get("provider"), info.get("model"))
    if pair in _tools_effort_learned:
        return _tools_effort_learned[pair]
    if _base_model_id(info.get("model")) in _TOOLS_EFFORT_NONE_MODELS:
        return "none"
    return None


def _apply_tools_effort(payload: Dict[str, Any], info: Dict[str, Any]) -> None:
    """Applies _tools_effort_mode to a built payload. Call after tools are
    attached and after _quiet_thinking, so a carried thinking effort is
    the thing being replaced or dropped."""
    mode = _tools_effort_mode(info, bool(payload.get("tools")))
    if mode == "none":
        payload["reasoning_effort"] = "none"
    elif mode == "omit":
        payload.pop("reasoning_effort", None)


def _tools_effort_rejected(payload: Dict[str, Any], info: Dict[str, Any], status: int, body: str) -> bool:
    """True when the endpoint refused this tools call over reasoning_effort:
    the remedy that fits the payload is applied (a carried thinking effort
    is dropped, the H2/H5 shape; a payload carrying no effort gets an
    explicit "none", the API's own instruction), the pair and the remedy
    are remembered for later tools calls, and the caller retries. A payload
    already sending "none" is not retried again on the same refusal."""
    if status != 400 or not payload.get("tools"):
        return False
    text = (body or "").lower()
    if "reasoning_effort" not in text or "function tools" not in text:
        return False
    current = payload.get("reasoning_effort")
    if current == "none":
        return False
    if current is None:
        payload["reasoning_effort"] = "none"
        remedy = "none"
    else:
        payload.pop("reasoning_effort", None)
        remedy = "omit"
    _tools_effort_learned[(info.get("provider"), info.get("model"))] = remedy
    logger.info("Endpoint refuses reasoning_effort with function tools for %s/%s; remedy %s, retrying.",
                info.get("provider"), info.get("model"), remedy)
    return True


# Models whose chat API refuses "max_tokens" and requires "max_completion_tokens"
# instead (the GPT-5 family and the o-series reasoning models at OpenAI). Found in
# the Brain v1 hardening round (2026-10-30): Auto mode picked gpt-5-nano and every
# call failed with HTTP 400 (Unsupported parameter: max_tokens... Use
# max_completion_tokens instead), which failed a mission in planning.
_BUDGET_KEY_MODELS = ("gpt-5", "o1", "o3", "o4")
_budget_key_learned: set = set()   # (provider, model) pairs a 400 taught us about


def _budget_key(info: Dict[str, Any]) -> str:
    """The payload key this endpoint accepts for the completion budget."""
    if (info.get("provider"), info.get("model")) in _budget_key_learned:
        return "max_completion_tokens"
    model = str(info.get("model") or "").lower()
    if info.get("provider") == "openai" and model.startswith(_BUDGET_KEY_MODELS):
        return "max_completion_tokens"
    return "max_tokens"


def _budget_param_rejected(payload: Dict[str, Any], info: Dict[str, Any], status: int, body: str) -> bool:
    """True when the endpoint refused "max_tokens" and named its replacement: the
    value moves to "max_completion_tokens", the pair is remembered for the rest of
    the process, and the caller retries. Same shape as _effort_rejected."""
    if status != 400 or "max_tokens" not in payload or "max_completion_tokens" not in (body or ""):
        return False
    payload["max_completion_tokens"] = payload.pop("max_tokens")
    _budget_key_learned.add((info.get("provider"), info.get("model")))
    logger.info("Endpoint wants max_completion_tokens for %s/%s; renamed the budget and retrying.",
                info.get("provider"), info.get("model"))
    return True


# The same families also refuse a set "temperature": OpenAI answers
# "Unsupported value: 'temperature' does not support 0.1 with this model. Only
# the default (1) value is supported." Found in the 0.9.13 promotion attempt
# (2026-10-31): the budget-key fix got a GPT-5 chat past max_tokens and into
# this second 400 (defect H5). Same handling as the budget key: omit the
# parameter up front for the families known to refuse it, and learn
# reactively from a 400 that names temperature.
_temperature_learned: set = set()   # (provider, model) pairs a 400 taught us about


def _temperature_ok(info: Dict[str, Any]) -> bool:
    """True when this endpoint accepts a caller-chosen temperature."""
    if (info.get("provider"), info.get("model")) in _temperature_learned:
        return False
    model = str(info.get("model") or "").lower()
    if info.get("provider") == "openai" and model.startswith(_BUDGET_KEY_MODELS):
        return False
    return True


def _temperature_rejected(payload: Dict[str, Any], info: Dict[str, Any], status: int, body: str) -> bool:
    """True when the endpoint refused the temperature we sent: the parameter is
    dropped, the pair is remembered for the rest of the process, and the caller
    retries. Same shape as _budget_param_rejected."""
    if status != 400 or "temperature" not in payload or "temperature" not in (body or "").lower():
        return False
    payload.pop("temperature", None)
    _temperature_learned.add((info.get("provider"), info.get("model")))
    logger.info("Endpoint refuses a set temperature for %s/%s; dropping it and retrying.",
                info.get("provider"), info.get("model"))
    return True


async def _adapt_request(payload, info, status, body):
    """Apply at most one provider compatibility adjustment per retry."""
    if ("response_format" in payload and status in (400, 422)
            and any(key in body.lower() for key in ("response_format", "json_object", "json mode"))):
        payload.pop("response_format")
        return True
    return (_tools_effort_rejected(payload, info, status, body)
            or _effort_rejected(payload, info, status, body)
            or _budget_param_rejected(payload, info, status, body)
            or _temperature_rejected(payload, info, status, body)
            or await ollama_context.retry_after_error(payload, info, status, body))


def plain_error(info: Dict[str, Any], status: Optional[int] = None, body: str = "") -> str:
    """What went wrong with the model, in words a person can act on (not "LLM error 401: {json}")."""
    who = PROVIDER_NAMES.get(info.get("provider", ""), info.get("provider") or "The model")
    if status is None:
        if info.get("provider") in CLOUD_PROVIDERS:
            return f"Xod couldn't reach {who}. Check the internet connection, or pick another model from the top bar."
        return f"{who} isn't running on this computer. Open it, or pick another model from the top bar."
    if status in (401, 403):
        return (f"{who} refused the API key (it may be wrong or expired). Paste a new one in Settings, or pick another "
                "model from the top bar.")
    if status in (402, 429) and _account_error(body) == "billing_not_active":
        return f"{who} reports inactive API billing. Check billing for this API account or choose another provider."
    if status in (402, 429):
        return f"{who} says the account is over its limit or out of credit right now. Try again later, or pick another model."
    try:
        said = json.loads(body).get("error")
        said = said.get("message") if isinstance(said, dict) else said
    except Exception:
        said = None
    detail = str(said or body).strip()
    key = info.get("api_key")
    if key and key not in ("missing", "local", "lm-studio", "ollama"):
        detail = detail.replace(key, "[redacted]")
    return f"{who} answered with an error ({status}): {detail[:200]}"


from app.services.execution_context import host_messages


def reconcile_tool_transcript(messages: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Ensure every assistant tool_call_id has exactly one following tool response
    and drop any orphaned/duplicate tool messages before sending to the model API."""
    if not messages:
        return []
    # Tool-call argument integrity (AGE-109): repair or neutralize malformed
    # tool_call arguments before this transcript is re-sent. One malformed
    # arguments string stored in history otherwise makes strict
    # OpenAI-compatible servers reject EVERY later request with HTTP 400
    # "`arguments` must be valid JSON" (the Ember code2-13 run-killer).
    # This function is the single choke point all send sites pass through.
    try:
        from app.agent.tool_args import sanitize_history_arguments
        sanitize_history_arguments(messages)
    except Exception:
        pass
    out: List[Dict[str, Any]] = []
    i = 0
    n = len(messages)
    while i < n:
        m = messages[i]
        role = m.get("role")
        tcs = m.get("tool_calls") if role == "assistant" else None
        if role == "assistant" and isinstance(tcs, list) and tcs:
            out.append(m)
            j = i + 1
            by_id: Dict[str, Dict[str, Any]] = {}
            while j < n and messages[j].get("role") == "tool":
                tm = messages[j]
                tid = tm.get("tool_call_id")
                if tid and tid not in by_id:
                    by_id[tid] = tm
                j += 1
            for tc in tcs:
                tid = tc.get("id") if isinstance(tc, dict) else None
                if not tid:
                    continue
                if tid in by_id:
                    out.append(by_id[tid])
                else:
                    fn = (tc.get("function") or {}).get("name") or ""
                    out.append({
                        "role": "tool",
                        "tool_call_id": tid,
                        "name": fn,
                        "content": json.dumps({
                            "success": False,
                            "error": "Tool call did not execute or its response was lost before the next turn.",
                        }),
                    })
            i = j
        elif role == "tool":
            # Orphaned tool message with no preceding assistant tool_calls turn.
            i += 1
        else:
            out.append(m)
            i += 1
    return out


def _is_repetition_loop(tail: str) -> bool:
    """Detects degenerate token repetition loops like '1 1 1 1 1 1...' or 'the the the...'."""
    if len(tail) < 64:
        return False
    s = tail[-96:]
    # Check 1..12 char repeating units covering at least 48 consecutive chars
    for unit_len in range(1, 13):
        unit = s[-unit_len:]
        if not unit.strip():
            continue
        repeats = 0
        pos = len(s)
        while pos >= unit_len and s[pos - unit_len:pos] == unit:
            repeats += 1
            pos -= unit_len
        if repeats >= 14 and (repeats * unit_len) >= 48:
            return True
    return False


class LLMService:
    def __init__(self):
        pass

    def _cloud_key(self, provider: str, key_profile_id: Optional[str] = None) -> Tuple[str, Optional[str]]:
        """The API key a cloud call should use, and the name of the key profile it belongs to.

        Key profiles (services/key_profiles.py): the chosen profile when one is named (Detect
        Models against a specific key), otherwise the active profile. A provider with no
        profile metadata resolves to its single saved key, which is the Default profile, so
        behavior is unchanged for anyone who never made a second profile."""
        try:
            from app.services import key_profiles
            if key_profile_id:
                name = next((p["name"] for p in key_profiles.list_profiles(provider)["profiles"]
                             if p["id"] == key_profile_id), None)
                return key_profiles.key_for_profile(provider, key_profile_id), name
            value, name = key_profiles.active_key(provider)
            if value:
                return value, name
            if key_profiles.has_metadata(provider):
                fallback = (getattr(settings, f"{provider}_api_key", "") or "").strip()
                return fallback, name
        except Exception:
            pass
        return (getattr(settings, f"{provider}_api_key", "") or ""), "Default"

    def _tier_key_ready(self, provider: str) -> bool:
        """A usable key for this provider: the single saved key, or any key profile holding one."""
        if (getattr(settings, f"{provider}_api_key", "") or "").strip():
            return True
        try:
            from app.services import key_profiles
            return key_profiles.provider_has_key(provider)
        except Exception:
            return False

    def _build_endpoint(self, provider: str, model: Optional[str] = None,
                        key_profile_id: Optional[str] = None) -> Dict[str, Any]:
        base_url = settings.llm_base_url or "http://localhost:1234/v1"
        api_key = "local"
        key_profile_name: Optional[str] = None
        m = model or settings.llm_model

        if provider == "lm_studio":
            base_url = settings.llm_base_url if settings.llm_provider == "lm_studio" and settings.llm_base_url else "http://localhost:1234/v1"
            api_key = "lm-studio"
            cand = model or settings.llm_model
            if not cand or cand.startswith("accounts/") or cand.startswith("gpt-") or cand.startswith("claude-") or "fireworks" in cand:
                m = "google/gemma-4-12b-qat"
            else:
                m = cand
        elif provider == "xod":
            from app.services.local_engine import local_engine, recommend
            base_url = local_engine.base_url
            api_key = "local"
            cand = model or settings.llm_model or ""
            m = cand if cand.startswith("mlx-community/") or "/" in cand else recommend()["repo"]
        elif provider == "underkeel":
            # LLM_BASE_URL is Underkeel's only when Underkeel is the provider (with Ollama it's Ollama's port).
            base_url = settings.llm_base_url if settings.llm_provider == "underkeel" and settings.llm_base_url else "http://127.0.0.1:11435/v1"
            api_key = "underkeel"
            cand = model or settings.llm_model
            if not cand or cand.startswith("accounts/") or cand.startswith("claude-") or "fireworks" in cand:
                m = "phi4:mini"          # a cloud model id left in the settings is not an Underkeel model
            else:
                m = cand
        elif provider == "ollama":
            base_url = settings.llm_base_url if settings.llm_provider == "ollama" and settings.llm_base_url else "http://localhost:11434/v1"
            api_key = "ollama"
            m = model or settings.llm_model or "llama3.1"
        elif provider in ("local", "custom"):
            # A server on this computer, or one you added (services/model_sources.py) with its key, if it has one.
            from app.services import model_sources
            base_url = settings.llm_base_url or "http://localhost:8080/v1"
            api_key = model_sources.key_for(base_url) or ("local" if provider == "local" else "missing")
            m = model or settings.llm_model or "default"
        elif provider == "openai":
            base_url = cloud_base_url("openai")
            api_key, key_profile_name = self._cloud_key("openai", key_profile_id)
            api_key = api_key or "missing"
            m = model or CLOUD_DEFAULTS["openai"]
        elif provider == "gemini":
            base_url = cloud_base_url("gemini")
            api_key, key_profile_name = self._cloud_key("gemini", key_profile_id)
            api_key = api_key or "missing"
            m = model or "gemini-2.5-flash"
        elif provider == "groq":
            base_url = cloud_base_url("groq")
            api_key, key_profile_name = self._cloud_key("groq", key_profile_id)
            api_key = api_key or "missing"
            m = model or "llama-3.3-70b-versatile"
        elif provider == "openrouter":
            base_url = cloud_base_url("openrouter")
            api_key, key_profile_name = self._cloud_key("openrouter", key_profile_id)
            api_key = api_key or "missing"
            m = model or "meta-llama/llama-3.3-70b-instruct"
        elif provider == "anthropic":
            # Anthropic's OpenAI-compatible endpoint (chat/completions with a Bearer key).
            base_url = cloud_base_url("anthropic")
            api_key, key_profile_name = self._cloud_key("anthropic", key_profile_id)
            api_key = api_key or "missing"
            m = model or "claude-opus-5-5"
        elif provider == "fireworks":
            base_url = cloud_base_url("fireworks", settings.llm_base_url)
            api_key, key_profile_name = self._cloud_key("fireworks", key_profile_id)
            api_key = api_key or "missing"
            m = model or (settings.llm_model if settings.llm_provider == "fireworks" else CLOUD_DEFAULTS["fireworks"])
            if not m or m == "google/gemma-4-12b-qat":
                m = "accounts/fireworks/models/glm-5p3-flash"
            elif not m.startswith("accounts/"):
                m = f"accounts/fireworks/models/{m}"

        info = {
            "provider": provider,
            "base_url": base_url.rstrip("/"),
            "model": m,
            "api_key": api_key
        }
        if key_profile_name:
            info["key_profile"] = key_profile_name
        return info

    def get_endpoint_info(self) -> Dict[str, Any]:
        from app.config import _model_lock
        with _model_lock:
            return self._build_endpoint(settings.llm_provider, settings.llm_model)

    async def _apply_auto_model(self, info: Dict[str, Any], endpoint_override, tier) -> Dict[str, Any]:
        """Auto model mode: on the plain send path (no explicit endpoint, tier, or
        routed turn), resolve the model through the benchmark + cost selector
        (services/auto_model.py) instead of the saved model name. Any failure
        leaves the resolved endpoint untouched."""
        from app.services.inference_control import require_enabled
        require_enabled()
        if settings.fixed_inference and not endpoint_override:
            return self.get_endpoint_info()
        if endpoint_override or tier or not info:
            return info
        try:
            from app.services import auto_model
            if not auto_model.auto_enabled():
                return info
            result = await auto_model.pick_for(self, info.get("provider") or settings.llm_provider)
            pick = result.get("pick")
            if pick and pick != info.get("model"):
                logger.info(f"Auto model pick: {pick} for {info.get('provider')} ({result.get('pick_reason')})")
                return {**info, "model": pick}
            if pick:
                logger.info(f"Auto model pick: {pick} for {info.get('provider')} (already the resolved model)")
        except Exception as e:
            logger.warning(f"Auto model pick failed, keeping {info.get('model')}: {e}")
        return info

    def get_available_tiers(self) -> Dict[str, Any]:
        """Returns readiness status for both local and cloud model tiers."""
        cloud_options = []
        if self._tier_key_ready("fireworks"):
            fw_model = settings.llm_model if (settings.llm_provider == "fireworks" and settings.llm_model) else "accounts/fireworks/models/glm-5p3-flash"
            cloud_options.append({"provider": "fireworks", "model": fw_model, "label": "Fireworks AI (GLM 5.3 Flash)"})
        if self._tier_key_ready("gemini"):
            cloud_options.append({"provider": "gemini", "model": "gemini-2.5-flash", "label": "Google Gemini"})
        if self._tier_key_ready("openai"):
            cloud_options.append({"provider": "openai", "model": CLOUD_DEFAULTS["openai"], "label": "OpenAI GPT-6.1 Terra"})
        if self._tier_key_ready("groq"):
            cloud_options.append({"provider": "groq", "model": "llama-3.3-70b-versatile", "label": "Groq Ultra-Fast"})
        if self._tier_key_ready("openrouter"):
            cloud_options.append({"provider": "openrouter", "model": "meta-llama/llama-3.3-70b-instruct", "label": "OpenRouter"})
        if self._tier_key_ready("anthropic"):
            cloud_options.append({"provider": "anthropic", "model": "claude-opus-5-5", "label": "Anthropic Claude Opus"})

        local_configured = settings.llm_provider in LOCAL_PROVIDERS
        return {
            "local_ready": True,
            "local_provider": settings.llm_provider if local_configured else "underkeel",
            "local_model": settings.llm_model,
            "cloud_ready": len(cloud_options) > 0,
            "cloud_options": cloud_options,
            "active_provider": settings.llm_provider,
            "active_model": settings.llm_model
        }

    def resolve_endpoint_for_tier(
        self,
        tier: str = "auto",
        model_override: Optional[str] = None,
        provider_override: Optional[str] = None
    ) -> Dict[str, Any]:
        """
        Dynamically resolves the optimal LLM endpoint based on requested tier.
        Tiers:
          - 'local' / 'local_fast': LM Studio or Ollama (localhost, zero token cost, private, low latency)
          - 'cloud' / 'cloud_reasoning': Cloud models via user-provided API keys
          - 'auto': Cloud if API keys are configured and available, otherwise Local.
        """
        if provider_override:
            return self._build_endpoint(provider_override, model_override)

        tiers_info = self.get_available_tiers()
        wants_cloud = tier in ("cloud", "cloud_reasoning")
        wants_local = tier in ("local", "local_fast")

        if wants_cloud:
            if tiers_info["cloud_ready"]:
                top_cloud = tiers_info["cloud_options"][0]
                ep = self._build_endpoint(top_cloud["provider"], model_override or top_cloud["model"])
                return {
                    **ep,
                    "tier_requested": "cloud",
                    "tier_resolved": "cloud",
                    "tier_display": f"Cloud ({top_cloud['label']})",
                    "is_cloud": True
                }
            else:
                # Graceful fallback: Cloud was requested but no API key configured yet
                local_prov = tiers_info["local_provider"]
                ep = self._build_endpoint(local_prov, model_override or settings.llm_model)
                return {
                    **ep,
                    "tier_requested": "cloud",
                    "tier_resolved": "local_fallback",
                    "tier_display": f"Local ({local_prov.replace('_', ' ').title()}) [Cloud Fallback]",
                    "is_cloud": False,
                    "notice": "No cloud API key configured; running on local model."
                }

        if wants_local:
            local_prov = tiers_info["local_provider"]
            ep = self._build_endpoint(local_prov, model_override or settings.llm_model)
            return {
                **ep,
                "tier_requested": "local",
                "tier_resolved": "local",
                "tier_display": f"Local Fast ({local_prov.replace('_', ' ').title()})",
                "is_cloud": False
            }

        # Auto tier
        if tiers_info["cloud_ready"] and settings.llm_provider in ("openai", "gemini", "groq", "openrouter", "fireworks"):
            top_cloud = tiers_info["cloud_options"][0]
            ep = self._build_endpoint(top_cloud["provider"], model_override or top_cloud["model"])
            return {
                **ep,
                "tier_requested": "auto",
                "tier_resolved": "cloud",
                "tier_display": f"Cloud ({top_cloud['label']})",
                "is_cloud": True
            }

        base_info = self.get_endpoint_info()
        is_cloud = base_info["provider"] in ("openai", "gemini", "groq", "openrouter", "fireworks")
        return {
            **base_info,
            "tier_requested": tier,
            "tier_resolved": "cloud" if is_cloud else "local",
            "tier_display": f"{'Cloud' if is_cloud else 'Local'} ({base_info['provider'].replace('_', ' ').title()})",
            "is_cloud": is_cloud
        }

    # ------------------------------------------------------------------
    # LM Studio v1 REST API Integration (/api/v1/*)
    # ------------------------------------------------------------------
    def get_lmstudio_native_base(self) -> str:
        """Derives root URL for LM Studio native /api/v1 endpoints."""
        # LLM_BASE_URL is LM Studio's only when LM Studio is the provider (with Ollama it's Ollama's port).
        url = (settings.llm_base_url if settings.llm_provider == "lm_studio" else "") or "http://localhost:1234/v1"
        return url.replace("/v1", "").rstrip("/")

    async def get_lmstudio_status(self) -> Dict[str, Any]:
        """Queries LM Studio native /api/v1/models for comprehensive status."""
        root_url = self.get_lmstudio_native_base()
        try:
            from app.services import engine_probe
            async with await asyncio.to_thread(httpx.AsyncClient, **engine_probe.options(root_url, 4.0)) as client:
                res = await client.get(f"{root_url}/api/v1/models")
                if res.status_code == 200:
                    data = res.json()
                    models_raw = data.get("models", [])
                    models = []
                    loaded_model = None

                    for m in models_raw:
                        m_type = m.get("type", "llm")
                        instances = m.get("loaded_instances", [])
                        is_loaded = len(instances) > 0
                        size_gb = round(m.get("size_bytes", 0) / (1024**3), 2)
                        ctx_len = instances[0].get("config", {}).get("context_length") if is_loaded else m.get("max_context_length", 8192)

                        model_info = {
                            "key": m.get("key"),
                            "display_name": m.get("display_name"),
                            "type": m_type,
                            "params": m.get("params_string"),
                            "architecture": m.get("architecture"),
                            "quantization": m.get("quantization", {}).get("name", "N/A"),
                            "format": m.get("format"),
                            "size_gb": size_gb,
                            "is_loaded": is_loaded,
                            "context_length": ctx_len,
                            "capabilities": m.get("capabilities", {}),
                            "instance_id": instances[0].get("id") if is_loaded else None
                        }
                        models.append(model_info)
                        if is_loaded and m_type != "embedding":
                            loaded_model = model_info

                    # Sort models so loaded LLMs come first, followed by unloaded LLMs, then embeddings
                    models.sort(key=lambda x: (
                        not x.get("is_loaded", False),
                        x.get("type") == "embedding",
                        x.get("display_name") or ""
                    ))

                    return {
                        "online": True,
                        "server_url": root_url,
                        "loaded_model": loaded_model,
                        "models": models,
                        "total_models": len(models)
                    }
        except Exception as e:
            logger.debug(f"LM Studio status check error: {e}")

        return {
            "online": False,
            "server_url": root_url,
            "loaded_model": None,
            "models": [],
            "total_models": 0
        }

    # ------------------------------------------------------------------
    # Underkeel server API Integration (/api/status, /api/models)
    # ------------------------------------------------------------------
    def get_underkeel_native_base(self) -> str:
        """Derives root URL for Underkeel's native /api/* endpoints (status, model load/unload)."""
        import os
        # An explicit address wins (XOD_UNDERKEEL_URL, the way OLLAMA_HOST relocates Ollama):
        # an Underkeel serving somewhere other than the default port is looked for there.
        env = os.environ.get("XOD_UNDERKEEL_URL", "").strip().rstrip("/")
        if env:
            return env.removesuffix("/v1")
        # LLM_BASE_URL is Underkeel's only when Underkeel is the provider (with Ollama it's Ollama's port).
        url = (settings.llm_base_url if settings.llm_provider == "underkeel" else "") or "http://127.0.0.1:11435/v1"
        return url.replace("/v1", "").rstrip("/")

    async def _underkeel_status_json(self, root_url: str, force: bool = False):
        # A poll already waiting for a fresh answer can use it even if draining
        # the queue takes longer than the normal cache TTL. Later arrivals and
        # explicit load verification must still check freshness as usual.
        previous = getattr(self, "_uk_status_cache", None)
        async with slot("underkeel-status", 1):
            current = getattr(self, "_uk_status_cache", None)
            if not force and current and current is not previous and current[0] == root_url:
                return current[2]
            return await self._read_underkeel_status(root_url, force)

    async def _read_underkeel_status(self, root_url: str, force: bool):
        """The engine's /api/status JSON, coalesced. Several UI surfaces poll status
        on their own timers and together they asked the engine every 1.6 seconds all
        day (2026-12-10); one answer now serves them all for a few seconds. Idle is
        cached longest, a busy or loading engine barely at all (that is when the
        numbers move), and force=True always asks: a load's read-back must be the
        server's word now, never a cached one. None when nothing answering counts."""
        import time as _time
        generation = getattr(self, "_uk_generation", 0)
        cache = getattr(self, "_uk_status_cache", None)
        if not force and cache and cache[0] == root_url:
            st = cache[2]
            ttl = 1.0 if st is None else (0.75 if (st.get("busy") or st.get("loading_model")) else 4.0)
            if _time.time() - cache[1] < ttl:
                return st
        st = None
        try:
            from app.services import engine_probe
            async with await asyncio.to_thread(httpx.AsyncClient, **engine_probe.options(root_url, 3.0)) as client:
                res = await client.get(f"{root_url}/api/status")
                if res.status_code == 200 and (res.json() or {}).get("engine") == "underkeel":
                    st = res.json()
        except Exception as e:
            logger.debug(f"Underkeel status check error: {e}")
        if generation == getattr(self, "_uk_generation", 0):
            self._uk_status_cache = (root_url, _time.time(), st)
        return st

    def forget_underkeel_status(self) -> None:
        """Xod just changed what the engine holds (a load or an unload, here or in
        local_servers / model_budget): the coalesced status is spent. Without this
        the chat path after an unload saw the cached resident model and never
        loaded the pick again -- the underkeel provider suite caught it."""
        self._uk_generation = getattr(self, "_uk_generation", 0) + 1
        self._uk_status_cache = None

    async def get_underkeel_status(self, with_models: bool = True, force: bool = False) -> Dict[str, Any]:
        """Queries Underkeel's /api/status: is it answering, and which model is resident.
        The answer only counts when the server names itself ("engine": "underkeel") — the
        port is Underkeel's by configuration, but adoption is by name, not by port alone.
        The model list (/api/models) can take seconds (the server scans its model stores),
        so callers that only need the resident model pass with_models=False."""
        root_url = self.get_underkeel_native_base()
        offline = {"online": False, "server_url": root_url, "loaded_model": None,
                   "models": [], "total_models": 0, "weight_gb": None}
        st = await self._underkeel_status_json(root_url, force=force)
        if st is None:
            return offline
        weight_gb = round((st.get("weight_bytes") or 0) / (1024 ** 3), 2) or None
        loaded = st.get("loaded_model")
        exec_path = st.get("execution_path") or None
        is_busy = bool(st.get("busy"))
        cached_models = (getattr(self, "_underkeel_models_cache", None) or []
                         if getattr(self, "_underkeel_models_root", None) == root_url else [])
        models: List[Dict[str, Any]] = []
        if with_models:
            if is_busy and cached_models:
                # /api/models blocks while Underkeel is actively generating; reuse the last
                # known model list and refresh its loaded flag from live /api/status.
                models = [dict(m, is_loaded=(m.get("key") == loaded or m.get("display_name") == loaded)) for m in cached_models]
            else:
                try:
                    # Keep timeout short when busy so the top bar never hangs on "Checking..."
                    async with httpx.AsyncClient(timeout=1.5 if is_busy else 3.0) as client:
                        res = await client.get(f"{root_url}/api/models")
                        if res.status_code == 200:
                            for m in res.json().get("models", []):
                                is_loaded = bool(m.get("loaded")) or m.get("name") == loaded
                                models.append({
                                    "key": m.get("name"),
                                    "display_name": m.get("name"),
                                    "type": "llm",
                                    "size_gb": round((m.get("size_bytes") or 0) / (1024 ** 3), 2),
                                    "is_loaded": is_loaded,
                                    "context_length": m.get("ctx_len"),
                                    "quant": m.get("quant"),
                                    "execution_path": (m.get("execution_path") or (exec_path if is_loaded else None)),
                                    # The engine's list is a unified scan across
                                    # stores; keep which store each file lives in
                                    # (consumers must not mistake an Ollama file
                                    # for an Underkeel-store model).
                                    "source": m.get("source"),
                                })
                            if models:
                                self._underkeel_models_root = root_url
                                self._underkeel_models_cache = [dict(m) for m in models]
                except Exception as e:
                    logger.debug(f"Underkeel model list error: {e}")
                    if cached_models:
                        models = [dict(m, is_loaded=(m.get("key") == loaded or m.get("display_name") == loaded)) for m in cached_models]
        models = _normalize_underkeel_models(models, loaded)
        loaded_base = underkeel_base_name(loaded) if loaded else None
        loaded_model = next((m for m in models if m.get("key") == loaded_base), None)
        if loaded and loaded_model is None:
            loaded_model = {"key": loaded_base, "display_name": loaded_base, "type": "llm",
                            "size_gb": weight_gb, "is_loaded": True, "context_length": st.get("max_ctx"),
                            "execution_path": exec_path}
            models.append(loaded_model)
        return {"online": True, "server_url": root_url, "loaded_model": loaded_model,
                "models": models, "total_models": len(models), "weight_gb": weight_gb,
                "max_ctx": st.get("max_ctx"), "tok_s": st.get("last_tok_s"),
                "execution_path": exec_path, "busy": is_busy}

    async def underkeel_live_stats(self) -> Dict[str, Any]:
        """Live inference stats, straight from the serving engine's own
        /api/status — the one source of truth for these numbers. Every value
        here is something the Underkeel server itself reports; anything it
        does not report is absent, never estimated. (Time-to-first-token,
        load time and per-run token totals are not in the server's status:
        the chat UI measures TTFT and tokens live from the reply stream
        instead, and the stats surface says so.)"""
        root_url = self.get_underkeel_native_base()
        try:
            from app.services import engine_probe
            async with await asyncio.to_thread(httpx.AsyncClient, **engine_probe.options(root_url, 3.0)) as client:
                res = await client.get(f"{root_url}/api/status")
                if res.status_code != 200:
                    return {"available": False,
                            "reason": "The Underkeel server is not answering."}
                st = res.json()
        except Exception:
            return {"available": False,
                    "reason": "The Underkeel server is not answering."}
        if st.get("engine") != "underkeel":
            return {"available": False,
                    "reason": "The server on this port is not Underkeel."}
        loaded = st.get("loaded_model") or ""
        ctx_pos, ctx_max = st.get("kv_pos"), st.get("max_ctx")
        return {
            "available": True,
            "engine": st.get("engine"),
            "engine_version": st.get("version"),
            "execution_path": st.get("execution_path") or None,
            "gpu": st.get("gpu_name") or st.get("gpu_backend"),
            "model": underkeel_base_name(loaded) if loaded else None,
            "loading_model": (underkeel_base_name(st["loading_model"])
                              if st.get("loading_model") else None),
            "arch": st.get("arch"),
            "quant": st.get("quant"),
            "weights_gb": (round(st["weight_bytes"] / (1024 ** 3), 2)
                           if st.get("weight_bytes") else None),
            "kv_format": st.get("kv_fmt"),
            "context_pos": ctx_pos,
            "context_max": ctx_max,
            "context_pct": (round(100.0 * ctx_pos / ctx_max, 1)
                            if ctx_pos is not None and ctx_max else None),
            "last_decode_tok_s": (round(st["last_tok_s"], 1)
                                  if st.get("last_tok_s") else None),
            "last_prefill_ms": (round(st["last_prefill_ms"])
                                if st.get("last_prefill_ms") else None),
            "busy": bool(st.get("busy")),
            "prefix_hits": st.get("prefix_hits"),
            "kv_shifts": st.get("kv_shifts"),
            "not_reported": ["time to first token", "model load time",
                             "per-run token totals"],
        }

    async def load_underkeel_model(self, model_key: str) -> Dict[str, Any]:
        from app.services.inference_control import require_enabled
        async with slot("underkeel-residency", 1):
            require_enabled()
            return await self._load_underkeel_model(model_key)

    async def _load_underkeel_model(self, model_key: str) -> Dict[str, Any]:
        """Loads a model into the Underkeel server through the server's own
        /api/models/load, gated by the memory budget (FIX C) at the model's real
        size. This is the explicit load the picker drives (feature #3): picking a
        model makes it resident, instead of leaving the load to the next chat
        request — where a budget refusal used to reroute the chat to a cloud
        model without saying so (the OFF -> ON gap in the 1.1.68 acceptance).
        An explicit load is a pick: it also turns Underkeel back on if it was
        turned off. Returns the LM Studio load shape ({success, message, ...});
        a budget refusal also carries the broker's decision, so the chat path
        can raise it verbatim instead of rerouting."""
        model_key = underkeel_base_name(model_key)   # a split GGUF is picked by its model's name
        # Cloud-first policy (R11): with local inference OFF, nothing loads a
        # local model — not even an explicit load request.
        from app.services import inference_policy
        if not inference_policy.allowed():
            return {"success": False, "local_inference_off": True,
                    "message": "Local inference is off. Turn on \"Allow local inference\" in "
                               "Settings → AI model to load models on this computer."}
        from app.services import model_budget, underkeel_engine
        if underkeel_engine.user_off():
            underkeel_engine.set_user_off(False)   # asking for a load is picking it again
        status = await self.get_underkeel_status(force=True)   # a load decision is never made on a cached status
        if not status.get("online"):
            # Not answering: the supervisor starts it, with this model loaded —
            # through the same budget gate as every other start.
            try:
                st = await underkeel_engine.underkeel_engine.ensure_running(model_key)
            except model_budget.ModelBudgetRefused as e:
                return {"success": False, "budget_refused": True, "route": e.decision.get("route"),
                        "queued": e.decision.get("queued"), "decision": e.decision,
                        "message": str(e)}
            except RuntimeError as e:
                return {"success": False, "message": str(e)}
            loaded = (st or {}).get("loaded_model")
            if loaded and underkeel_base_name(str(loaded)).lower() == model_key.lower():
                gb = round((st.get("weight_bytes") or 0) / (1024 ** 3), 2) or None
                model_budget.model_budget.note_loaded("underkeel", model_key, gb, "underkeel_load")
                return {"success": True, "message": f"Successfully loaded {model_key}!"}
            return {"success": False,
                    "message": f"Underkeel started, but {model_key} is not the loaded model."}
        loaded = status.get("loaded_model") or {}
        if loaded.get("key") and loaded["key"].lower() == model_key.lower():
            model_budget.model_budget.note_used("underkeel", model_key)
            return {"success": True, "message": f"{model_key} is already loaded in memory."}
        # FIX C budget gate (services/model_budget.py), BEFORE the load: the
        # projected total across all engines must fit, or this load does not
        # happen and the refusal says why. Underkeel holds one resident model,
        # so the one this load evicts stops counting against the projection.
        # The pick is priced at the model's REAL size — the on-disk GGUF size
        # the server's own list reports (its resident weight_bytes matches it
        # once loaded) — never the generic file+35% estimate: that estimate
        # priced Qwen4-35B-A3B-Q4_K_M at 41.4 GB against a real 30.63 GB
        # resident and refused a load the machine demonstrably holds. The
        # gate judges Underkeel picks on the free-memory floor with these
        # real numbers (model_budget's Underkeel judgment).
        row = next((m for m in status.get("models", [])
                    if (m.get("key") or "").lower() == model_key.lower()), None)
        est = row["size_gb"] if row and row.get("size_gb") \
            else underkeel_engine._estimate_gb(model_key)
        replace_gb = (loaded["size_gb"]
                      if loaded.get("key") and loaded.get("size_gb") else None)
        decision = await model_budget.model_budget.check_load(
            "underkeel", model_key, est, "underkeel_load", replace_gb=replace_gb)
        if not decision["allowed"]:
            return {"success": False, "budget_refused": True, "route": decision.get("route"),
                    "queued": decision.get("queued"), "decision": decision,
                    "message": str(model_budget.ModelBudgetRefused(decision))}
        root_url = self.get_underkeel_native_base()
        # The engine loads a split GGUF by its first part's name; Xod names the model.
        post_key = (row or {}).get("load_key") or model_key
        try:
            async with httpx.AsyncClient(timeout=300.0) as client:
                res = await client.post(f"{root_url}/api/models/load", json={"model": post_key})
            if res.status_code != 200:
                try:
                    err = res.json().get("error") or res.text
                except Exception:
                    err = res.text
                model_budget.model_budget.note_load_failed("underkeel", model_key, "underkeel_load")
                return {"success": False, "message": f"Load failed: {err}"}
        except Exception as e:
            model_budget.model_budget.note_load_failed("underkeel", model_key, "underkeel_load")
            return {"success": False, "message": f"Connection error loading model: {str(e)}"}
        # Read back, don't assume: the server's own status names the resident model.
        st = await self.get_underkeel_status(with_models=False, force=True)
        now = (st.get("loaded_model") or {}).get("key")
        if not now or now.lower() != model_key.lower():
            model_budget.model_budget.note_load_failed("underkeel", model_key, "underkeel_load")
            return {"success": False,
                    "message": f"Load did not land: the server is holding {now or 'no model'}."}
        model_budget.model_budget.note_loaded(
            "underkeel", model_key,
            row.get("size_gb") if row else st.get("weight_gb"), "underkeel_load")
        underkeel_engine.underkeel_engine.model = model_key
        # Residency is engine state. Only the settings writer owns the selected route.
        return {"success": True, "message": f"Successfully loaded {model_key}!"}

    async def unload_underkeel_model(self) -> Dict[str, Any]:
        async with slot("underkeel-residency", 1):
            return await self._unload_underkeel_model()

    async def _unload_underkeel_model(self) -> Dict[str, Any]:
        """Unloads the model resident in the Underkeel server, through its own
        /api/models/unload. The server itself keeps running (whoever owns it —
        Xod or the standalone service — keeps owning it)."""
        from app.services import model_budget
        status = await self.get_underkeel_status(with_models=False, force=True)
        if not status.get("online"):
            return {"success": False, "message": "Underkeel isn't running."}
        loaded = (status.get("loaded_model") or {}).get("key")
        if not loaded:
            return {"success": True, "message": "No model is loaded."}
        root_url = self.get_underkeel_native_base()
        try:
            async with httpx.AsyncClient(timeout=30.0) as client:
                res = await client.post(f"{root_url}/api/models/unload", json={})
            if res.status_code != 200:
                return {"success": False, "message": f"Unload failed: {res.text[:200]}"}
        except Exception as e:
            return {"success": False, "message": f"Connection error unloading model: {str(e)}"}
        self.forget_underkeel_status()
        model_budget.model_budget.note_unloaded("underkeel", loaded, "explicit", "underkeel_unload")
        from app.services import underkeel_engine
        if underkeel_engine.underkeel_engine.model == loaded:
            underkeel_engine.underkeel_engine.model = None
        return {"success": True, "message": f"Unloaded {loaded}."}

    async def load_lmstudio_model(self, model_key: str) -> Dict[str, Any]:
        """Loads a model into LM Studio memory, safely unloading others first."""
        # Cloud-first policy (R11): with local inference OFF, nothing loads a
        # local model — not even an explicit load request; the answer names
        # the setting that turns it on.
        from app.services import inference_policy
        if not inference_policy.allowed():
            return {"success": False, "local_inference_off": True,
                    "message": "Local inference is off. Turn on \"Allow local inference\" in "
                               "Settings → AI model to load models on this computer."}
        root_url = self.get_lmstudio_native_base()
        status = await self.get_lmstudio_status()

        # Check if already loaded
        if status.get("loaded_model") and status["loaded_model"]["key"] == model_key:
            return {"success": True, "message": f"{model_key} is already loaded in memory."}

        # FIX C budget gate (services/model_budget.py), BEFORE anything is unloaded:
        # the projected total across all engines must fit, or this load does not
        # happen and the refusal says why (and whether the work reroutes to cloud
        # or waits for memory). No partial load, no silent failure.
        from app.services import model_budget
        target = next((m for m in status.get("models", []) if m.get("key") == model_key), None)
        est = model_budget.estimate_gb(target["size_gb"]) if target and target.get("size_gb") else 7.0
        decision = await model_budget.model_budget.check_load("lm_studio", model_key, est, "lm_studio_load")
        if not decision["allowed"]:
            return {"success": False, "budget_refused": True, "route": decision["route"],
                    "queued": decision["queued"],
                    "message": str(model_budget.ModelBudgetRefused(decision))}

        async with httpx.AsyncClient(timeout=120.0) as client:
            # Safely unload any currently active model to protect system memory
            if status.get("loaded_model") and status["loaded_model"].get("instance_id"):
                active_id = status["loaded_model"]["instance_id"]
                try:
                    await client.post(
                        f"{root_url}/api/v1/models/unload",
                        json={"instance_id": active_id}
                    )
                except Exception as e:
                    logger.warning(f"Error unloading previous model {active_id}: {e}")

            # Now load the requested model
            try:
                res = await client.post(
                    f"{root_url}/api/v1/models/load",
                    json={"model": model_key}
                )
                if res.status_code == 200:
                    if settings.llm_provider == "lm_studio":
                        settings.llm_model = model_key
                    from app.services import model_budget
                    model_budget.model_budget.note_loaded(
                        "lm_studio", model_key,
                        target.get("size_gb") if target else None, "lm_studio_load")
                    return {"success": True, "message": f"Successfully loaded {model_key}!"}
                else:
                    err = res.json().get("error", {}).get("message", res.text)
                    model_budget.model_budget.note_load_failed("lm_studio", model_key, "lm_studio_load")
                    return {"success": False, "message": f"Load failed: {err}"}
            except Exception as e:
                model_budget.model_budget.note_load_failed("lm_studio", model_key, "lm_studio_load")
                return {"success": False, "message": f"Connection error loading model: {str(e)}"}

    async def unload_lmstudio_model(self, instance_id: Optional[str] = None) -> Dict[str, Any]:
        """Unloads model to free RAM/VRAM."""
        root_url = self.get_lmstudio_native_base()
        model_key = None
        if not instance_id:
            status = await self.get_lmstudio_status()
            if status.get("loaded_model"):
                instance_id = status["loaded_model"].get("instance_id")
                model_key = status["loaded_model"].get("key")

        if not instance_id:
            return {"success": False, "message": "No active model instance found to unload."}

        try:
            async with httpx.AsyncClient(timeout=30.0) as client:
                res = await client.post(
                    f"{root_url}/api/v1/models/unload",
                    json={"instance_id": instance_id}
                )
                if res.status_code == 200:
                    if model_key:
                        from app.services import model_budget
                        model_budget.model_budget.note_unloaded("lm_studio", model_key, "unload", "lm_studio_unload")
                    return {"success": True, "message": "Model unloaded successfully. System memory freed."}
                else:
                    return {"success": False, "message": f"Unload failed: {res.text}"}
        except Exception as e:
            return {"success": False, "message": f"Error: {str(e)}"}

    # ------------------------------------------------------------------
    # FIX C: local loads under the memory budget (services/model_budget.py)
    # ------------------------------------------------------------------
    def _budget_cloud_endpoint(self) -> Optional[Dict[str, Any]]:
        """The configured cloud endpoint a budget-refused local chat reroutes to, or None."""
        if settings.fixed_inference or settings.inference_paused:
            return None
        try:
            tiers = self.get_available_tiers()
            if tiers.get("cloud_ready") and tiers.get("cloud_options"):
                top = tiers["cloud_options"][0]
                return self._build_endpoint(top["provider"], top["model"])
        except Exception as e:
            logger.debug(f"budget cloud lookup failed: {e}")
        return None

    def _underkeel_is_users_pick(self, model: str) -> bool:
        """The saved selection is the person's own explicit Underkeel pick, as
        opposed to one Xod made by itself: the settings name Underkeel with this
        model, and the choice is recorded as theirs (setup_wizard.chosen_by)."""
        try:
            from app.services import setup_wizard
            return (settings.llm_provider == "underkeel" and settings.llm_model == model
                    and setup_wizard.chosen_by() == "you")
        except Exception:
            return False

    async def _gate_local_chat_or_cloud(self, info: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        """For LM Studio / Ollama / Underkeel chats: if sending this request would pull a model
        into memory, the FIX C gate decides first. Returns a cloud endpoint to
        reroute to, or None to proceed with the local request as planned. Raises
        ModelBudgetRefused when the load is refused and no cloud is configured."""
        from app.services import model_budget
        engine, model = info["provider"], info["model"]
        if engine == "lm_studio":
            st = await self.get_lmstudio_status()
            if not st.get("online"):
                return None                      # server down: no load can happen
            loaded = st.get("loaded_model") or {}
            if loaded.get("key") == model:
                model_budget.model_budget.note_used(engine, model)
                return None
            row = next((m for m in st.get("models", []) if m.get("key") == model), None)
            est = model_budget.estimate_gb(row["size_gb"]) if row and row.get("size_gb") else 7.0
        elif engine == "ollama":  # a request for a model that is not resident IS a load
            import httpx
            from app.services import ollama_context
            from app.services.ollama_hub import root
            try:
                async with httpx.AsyncClient(timeout=3) as c:
                    ps = (await c.get(f"{root()}/api/ps")).json().get("models", [])
                    names = [m.get("name") or "" for m in ps]
                    variant = ollama_context._variants.get(model)
                    if any(ollama_context._same(model, {"name": n}) or (variant and n == variant)
                           for n in names):
                        model_budget.model_budget.note_used(engine, model)
                        return None
                    tags = (await c.get(f"{root()}/api/tags")).json().get("models", [])
                    size = next((t.get("size", 0) for t in tags if ollama_context._same(model, t)), 0)
            except Exception:
                return None                      # Ollama unreachable: no load can happen
            est = model_budget.estimate_gb(size / 1024 ** 3) if size else 6.5
        else:  # underkeel: like Ollama, a request for a model that is not resident IS a load
            st = await self.get_underkeel_status(with_models=False)
            if not st.get("online"):
                return None                      # server down: no load can happen (the supervisor starts it, gated there)
            loaded = st.get("loaded_model") or {}
            if loaded.get("key") == model:
                model_budget.model_budget.note_used(engine, model)
                return None
            full = await self.get_underkeel_status()
            row = next((m for m in full.get("models", []) if m.get("key") == model), None)
            # Real size, as in load_underkeel_model: the generic estimate
            # inflates a big GGUF past the free floor the gate judges
            # Underkeel picks on (a 30.64 GB file -> 41.4 GB estimated).
            est = row["size_gb"] if row and row.get("size_gb") else 7.0
        decision = await model_budget.model_budget.check_load(engine, model, est, "chat")
        if decision["allowed"]:
            return None
        if engine == "underkeel" and self._underkeel_is_users_pick(model):
            # The person picked this engine and model themselves. A budget
            # refusal is stated to them (the caller raises it as the chat's
            # answer), never answered by silently sending their chat to a
            # cloud model instead — the 1.1.68 OFF -> ON acceptance gap was
            # exactly that reroute. A pick Xod made by itself keeps the
            # designed reroute below.
            raise model_budget.ModelBudgetRefused(decision)
        cloud = self._budget_cloud_endpoint()
        if cloud is not None:
            logger.warning(f"{engine} model {model} refused by the memory budget; "
                           f"routing this chat to {cloud['provider']}")
            return cloud
        raise model_budget.ModelBudgetRefused(decision)

    async def _ensure_local_or_route(self, info: Dict[str, Any]):
        """Starts whatever a local chat needs before the request goes out, under the
        FIX C budget gate: reloads a broker-paused teacher, starts the built-in
        engine, makes sure the Underkeel server is there (adopting one that is
        already running, starting one that isn't), and gates any load a request
        to LM Studio / Ollama / Underkeel would trigger.
        On a refusal with a cloud model configured, returns the cloud endpoint
        instead (the chat runs there); with no cloud, the refusal raises so the
        caller sees the honest reason. Returns (info, engine_start)."""
        from app.services.inference_control import require_enabled
        require_enabled()
        engine_start: Optional[float] = None
        provider = info["provider"]
        # Cloud-first policy (services/inference_policy.py, R11): with local
        # inference OFF, no chat path may start or load anything local — the
        # chat reroutes to the configured cloud provider, or fails with the
        # honest setup reason. This runs before the broker/engine, so a
        # refused chat can never cause a load on its way to failing.
        if provider in LOCAL_PROVIDERS:
            from app.services import inference_policy
            if not inference_policy.allowed():
                cloud = self._budget_cloud_endpoint()
                if cloud is not None:
                    logger.warning(f"Local inference is off; routing this chat to {cloud['provider']} "
                                   f"instead of {provider}.")
                    return cloud, None
                raise inference_policy.LocalInferenceOff(inference_policy.OFF_MESSAGE)
        if provider in ("lm_studio", "xod"):
            from app.services.memory_broker import memory_broker
            await memory_broker.ensure_teacher()  # reloads the chat model if it was paused for an image/video job
        if provider == "xod":
            from app.services import model_budget
            from app.services.local_engine import local_engine
            try:
                await local_engine.ensure_running(info["model"])   # built-in engine starts on first use
            except model_budget.ModelBudgetRefused:
                cloud = self._budget_cloud_endpoint()
                if cloud is None:
                    raise
                logger.warning(f"Built-in model {info['model']} refused by the memory budget; "
                               f"routing this chat to {cloud['provider']}")
                return cloud, None
            engine_start = local_engine.started_at
        elif provider == "underkeel":
            from app.services import model_budget, underkeel_engine
            if underkeel_engine.user_off():
                raise RuntimeError(underkeel_engine.OFF_MESSAGE)   # turned off on purpose: it stays off
            rerouted = await self._gate_local_chat_or_cloud(info)
            if rerouted is not None:
                return rerouted, None
            try:
                st = await underkeel_engine.underkeel_engine.ensure_running(info["model"])
            except model_budget.ModelBudgetRefused:
                if self._underkeel_is_users_pick(info["model"]):
                    raise   # their own pick: the refusal is the answer (see the gate)
                cloud = self._budget_cloud_endpoint()
                if cloud is None:
                    raise
                logger.warning(f"Underkeel model {info['model']} refused by the memory budget; "
                               f"routing this chat to {cloud['provider']}")
                return cloud, None
            engine_start = underkeel_engine.underkeel_engine.started_at
            resident = (st or {}).get("loaded_model")
            if not resident or underkeel_base_name(str(resident)).lower() != underkeel_base_name(str(info["model"])).lower():
                # The answering server (an adopted one, usually) holds another
                # model — or none, the state a deliberate OFF leaves behind.
                # Load the picked model explicitly through the server's own
                # route instead of leaving the load to the chat request, where
                # its failure could only surface as a reroute or a server error.
                res = await self.load_underkeel_model(info["model"])
                if not res.get("success"):
                    if res.get("budget_refused") and res.get("decision"):
                        raise model_budget.ModelBudgetRefused(res["decision"])
                    raise RuntimeError(res.get("message")
                                       or f"Underkeel could not load {info['model']}.")
        elif provider in ("lm_studio", "ollama"):
            rerouted = await self._gate_local_chat_or_cloud(info)
            if rerouted is not None:
                return rerouted, None
        return info, engine_start

    # ------------------------------------------------------------------
    # Universal Inference with Custom Tools Support
    # ------------------------------------------------------------------
    async def list_models(self, provider_override: Optional[str] = None,
                          key_profile_id: Optional[str] = None) -> List[Dict[str, Any]]:
        active_provider = provider_override or settings.llm_provider
        if active_provider == "xod":
            from app.services.local_engine import CATALOG, is_downloaded
            return [{"id": m["repo"], "name": f"{m['label']} (built-in){'' if is_downloaded(m['repo']) else ' (not downloaded)'}",
                     "is_loaded": False, "context_length": None} for m in CATALOG]
        # If LM Studio, use the enhanced native v1 API
        if active_provider == "lm_studio":
            status = await self.get_lmstudio_status()
            if status.get("online"):
                # Exclude embedding models for chat completions
                llm_models = [
                    m for m in status.get("models", [])
                    if m.get("type") != "embedding" and "embed" not in (m.get("key") or "").lower()
                ]
                # Ensure active loaded model is always at index 0
                llm_models.sort(key=lambda x: (not x.get("is_loaded", False), x.get("display_name") or ""))
                return [
                    {
                        "id": m["key"],
                        "name": f"{m['display_name']} ({m['params']}, {m['quantization']}){' ✓ Loaded in RAM' if m['is_loaded'] else ''}",
                        "is_loaded": m["is_loaded"],
                        "context_length": m["context_length"]
                    }
                    for m in llm_models
                ]

        if active_provider == "fireworks":
            info = self._build_endpoint("fireworks", key_profile_id=key_profile_id)
            if info["api_key"] != "missing":
                headers = {
                    "Authorization": f"Bearer {info['api_key']}",
                    "Content-Type": "application/json"
                }
                url = f"{info['base_url']}/models"
                try:
                    async with httpx.AsyncClient(timeout=6.0) as client:
                        res = await client.get(url, headers=headers)
                        if res.status_code == 200:
                            data = res.json()
                            models = data.get("data", [])
                            if models:
                                pinned = _fireworks_presets()
                                pinned_ids = {p["id"] for p in pinned}
                                rest = [{"id": m.get("id"), "name": str(m.get("id")) + " · price and uncensored status unverified", "is_loaded": True} for m in models if m.get("id") not in pinned_ids]
                                return pinned + rest
                except Exception as e:
                    logger.warning(f"Could not fetch Fireworks models: {e}")

            # Return curated serverless catalog if offline or pre-key
            return _fireworks_presets()

        info = self._build_endpoint(active_provider, key_profile_id=key_profile_id)
        headers = {
            "Authorization": f"Bearer {info['api_key']}",
            "Content-Type": "application/json"
        }
        url = f"{info['base_url']}/models"
        try:
            async with httpx.AsyncClient(timeout=5.0) as client:
                res = await client.get(url, headers=headers)
                if res.status_code == 200:
                    data = res.json()
                    models = data.get("data", [])
                    chat_models = [m for m in models if "embed" not in (m.get("id") or "").lower()]
                    return [{"id": m.get("id"), "name": m.get("id"), "is_loaded": True} for m in (chat_models or models)]
        except Exception as e:
            logger.warning(f"Could not fetch models from {url}: {e}")
        return [{"id": info["model"], "name": info["model"], "is_loaded": True}]

    @run_obs.observed_model("answer")
    async def chat_completion(
        self,
        messages: List[Dict[str, Any]],
        tools: Optional[List[Dict[str, Any]]] = None,
        tool_choice: str = "auto",
        temperature: float = 0.2,
        max_tokens: int = 4096,
        tier: Optional[str] = None,
        endpoint_override: Optional[Dict[str, Any]] = None,
        think: Optional[bool] = None,
        task: Optional[str] = None,
        group_id: Optional[str] = None,
        meta: Optional[Dict[str, Any]] = None,
        _backup_check: bool = False,
        _export_guard=None,
        _draft_recovery: bool = False,
        _draft_guard=None,
        json_object: bool = False,
    ) -> Dict[str, Any]:
        """
        think=False asks local reasoning models (Gemma 4, Qwen 3...) to answer without a
        thinking phase: several times faster for small, routine decisions.

        task tags the call for the training data flywheel (see dataset_recorder): the
        exchange is stored and its id returned as msg["_example_id"] so the caller can
        label it once the outcome is known. If a trained specialist is active for this
        task, fast (think=False) calls go to it instead of the big model.
        """
        if not endpoint_override and not tier:
            from app.services import llm_routing
            route = llm_routing.current()
            if route and route.endpoint:   # this turn runs on the stronger (cloud) model
                endpoint_override = route.endpoint
        try:
            from app.services import warmup
            warmup.note_prompt(messages, task)
        except Exception:
            pass
        info = endpoint_override or (self.resolve_endpoint_for_tier(tier) if tier else self.get_endpoint_info())
        info = await self._apply_auto_model(info, endpoint_override, tier)
        if task and think is False and not endpoint_override and not settings.fixed_inference:
            from app.services.specialists import active_endpoint_for
            specialist_ep = active_endpoint_for(task)
            if specialist_ep:
                # Students are text models trained on text-only prompts: send exactly that format.
                from app.services.dataset_recorder import _text_only
                try:
                    return await self.chat_completion(
                        messages=_text_only(messages), tools=tools, tool_choice=tool_choice,
                        temperature=temperature, max_tokens=max_tokens, endpoint_override=specialist_ep,
                        think=False, task=task, group_id=group_id, meta=meta,
                    )
                except Exception as e:
                    # A broken or stalled student must never block Xod: fall back to the teacher.
                    logger.warning(f"Specialist for '{task}' failed ({e}); using the main model instead.")
        if info["provider"] in ("openai", "gemini", "groq", "openrouter", "fireworks", "anthropic") and info["api_key"] == "missing":
            raise Exception(f"No API key configured for {info['provider'].upper()}. Please configure your {info['provider'].replace('_', ' ').title()} API key in Settings!")

        from app.services import verification_backup
        if _draft_guard:
            if task not in ("browser_step", "browser_draft_check") or tools or not endpoint_override:
                raise RuntimeError("Invalid recovery request for a browser draft.")
            _draft_guard(info)
        if _export_guard and not _backup_check:
            raise RuntimeError("An export guard requires a backup check.")
        if _backup_check:
            if task != "work_check" or tools or not endpoint_override:
                raise RuntimeError("Only an independent tool-free check may use the backup.")
            verification_backup.require_current(info)
            if _export_guard:
                _export_guard(info)
        info, engine_start = await self._ensure_local_or_route(info)
        if _backup_check:
            verification_backup.require_current(info)
            if _export_guard:
                _export_guard(info)
        if _draft_guard:
            _draft_guard(info)
        eligible_task = task == "work_check" or (_draft_recovery and task in ("browser_step", "browser_draft_check"))
        can_fail_over = (eligible_task and not tools and not endpoint_override
                         and not tier and info["provider"] in CLOUD_PROVIDERS)
        url = f"{info['base_url']}/chat/completions"
        headers = {
            "Authorization": f"Bearer {info['api_key']}",
            "Content-Type": "application/json"
        }
        payload: Dict[str, Any] = {
            "model": info["model"],
            "messages": host_messages(reconcile_tool_transcript(messages)),
            **({"temperature": temperature} if _temperature_ok(info) else {}),
            _budget_key(info): max_tokens
        }
        if info["provider"] == "ollama":
            payload["model"] = await ollama_context.long_context_model(info["base_url"], info["model"])
        if tools:
            payload["tools"] = tools
            payload["tool_choice"] = tool_choice
        try:
            from app.services import harness_turbo
            harness_turbo.optimize_payload(payload, info)
        except Exception:
            pass
        _quiet_thinking(payload, info, think)
        _apply_tools_effort(payload, info)

        # Numeric action menus and normal chat must keep their own formats.
        if json_object and info["provider"] in {"fireworks", "underkeel"} and not tools:
            payload["response_format"] = {"type": "json_object"}

        # Our HTTP client keeps both directions open until the reply. On
        # cancellation its socket closes, letting Underkeel end buffered decode.
        if info["provider"] == "underkeel":
            payload["cancel_on_disconnect"] = True

        last_err: Optional[Exception] = None
        grown = False
        started = time.time()
        is_specialist = info["provider"] == "specialist"
        timeout = (httpx.Timeout(connect=5.0, read=60.0, write=30.0, pool=5.0) if is_specialist
                   else _client_timeout(info))
        restarted = False
        async with httpx.AsyncClient(timeout=timeout, **({"trust_env": False} if _backup_check or _draft_guard else {})) as client:
            for attempt in range(1, (1 if is_specialist else MAX_ATTEMPTS) + 1):
                try:
                    queued = time.monotonic()
                    async with inference(info):
                        run_obs.request_started(info, payload, (time.monotonic() - queued) * 1000)
                        if _draft_guard:
                            _draft_guard(info)
                        if _backup_check:
                            verification_backup.require_current(info)
                            if _export_guard:
                                _export_guard(info)
                        try:
                            res = await _planner_response(client, url, payload, headers, info, task, think)
                        except TimeoutError as err:
                            if task != "browser_step" or info["provider"] != "fireworks":
                                raise
                            if can_fail_over:
                                raise verification_backup.Unavailable(info, "Browser planning timed out.") from err
                            raise BrowserPlanExpired("Fireworks browser plan expired. Read the page again.") from err
                    run_obs.response_received(res)
                    if res.status_code in RETRYABLE_STATUS and attempt < MAX_ATTEMPTS and not is_specialist:
                        logger.warning(f"LLM HTTP {res.status_code}, retrying ({attempt}/{MAX_ATTEMPTS})")
                        delay = _retry_delay(res, attempt)
                        if delay is not None:
                            await asyncio.sleep(delay)
                            continue
                    if (res.status_code != 200 and attempt < MAX_ATTEMPTS and not is_specialist
                            and await _adapt_request(payload, info, res.status_code, res.text)):
                        continue
                    if res.status_code != 200:
                        error = ollama_context.friendly_error(info, res.status_code, res.text) or plain_error(info, res.status_code, res.text)
                        if info["api_key"] not in ("missing", "local", "lm-studio", "ollama"):
                            error = error.replace(info["api_key"], "[redacted]")
                        if (can_fail_over and res.status_code in RETRYABLE_STATUS and attempt == MAX_ATTEMPTS
                                and not (res.status_code == 429 and _account_error(res.text))):
                            raise verification_backup.Unavailable(info, error)
                        if res.status_code in (402, 429) and _account_error(res.text):
                            raise ProviderAccountError(error)
                        raise Exception(error)
                    data = res.json()
                    run_obs.output_received(data)
                    from app.services import llm_routing
                    llm_routing.record(info["provider"], info["model"], data.get("usage"),
                                       prompt_chars=len(json.dumps(messages)), completion_chars=len(str(data)),
                                       kind="answer", task=task, started=started, key_profile=info.get("key_profile"))
                    choice = data["choices"][0]
                    msg = choice.get("message", {})
                    answered = bool(msg.get("content"))
                    if msg.get("reasoning") and not msg.get("reasoning_content"):
                        msg["reasoning_content"] = msg["reasoning"]   # mlx_lm.server's name for it
                    if (not msg.get("content") and msg.get("reasoning_content") and choice.get("finish_reason") == "length"
                            and not grown and info["provider"] in CLOUD_PROVIDERS):
                        grown = True              # all thinking, no answer: it ran out of room; once more with plenty
                        _bk = "max_completion_tokens" if "max_completion_tokens" in payload else "max_tokens"
                        payload[_bk] = int(payload[_bk]) * 3
                        continue
                    if not msg.get("content") and msg.get("reasoning_content"):
                        if choice.get("finish_reason") == "length":
                            logger.warning(
                                f"Model ran out of tokens while thinking (max_tokens={max_tokens}); "
                                "no answer was produced."
                            )
                        msg["content"] = msg["reasoning_content"]
                    msg["_provider"] = info["provider"]
                    msg["_model"] = info["model"]
                    msg["_response_model"] = data.get("model")
                    msg["_request_id"] = run_obs.metadata().get("request_id")
                    msg["_usage"] = run_obs.metadata().get("usage")
                    msg["_finish_reason"] = run_obs.metadata().get("finish_reason")
                    if task and answered and not tools:
                        from app.services import dataset_recorder
                        msg["_example_id"] = dataset_recorder.capture(
                            task=task, messages=messages, response=msg["content"],
                            model=info["model"], provider=info["provider"], think=think is not False,
                            latency_ms=int((time.time() - started) * 1000), group_id=group_id, meta=meta,
                        )
                    return msg
                except EngineStuck as e:
                    last_err = e
                    if restarted:
                        raise _gave_up()
                    restarted = True
                    await _restart_engine(info, str(e), engine_start)
                    from app.services.local_engine import local_engine
                    engine_start = local_engine.started_at
                    continue
                except (httpx.ConnectError, httpx.ConnectTimeout, httpx.ReadTimeout, httpx.RemoteProtocolError, httpx.ReadError) as e:
                    last_err = e
                    if attempt < MAX_ATTEMPTS and not is_specialist:
                        if await _recover_underkeel(info, engine_start, attempted=restarted, partial=False):
                            restarted = True
                            continue
                        logger.warning(f"LLM {type(e).__name__}, retrying ({attempt}/{MAX_ATTEMPTS})")
                        await asyncio.sleep(1.5 * attempt)
                        continue
            if isinstance(last_err, EngineStuck):
                raise _gave_up()
            if can_fail_over and isinstance(last_err, httpx.TransportError):
                raise verification_backup.Unavailable(info, f"Cloud verification unavailable after {MAX_ATTEMPTS} attempts.")
            if isinstance(last_err, httpx.ConnectError) and ollama_context.friendly_error(info):
                raise Exception(ollama_context.friendly_error(info))
            if isinstance(last_err, httpx.ReadTimeout):
                raise Exception(
                    f"{info['provider']} at {info['base_url']} is running, but timed out after "
                    f"{MAX_ATTEMPTS} tries ({type(last_err).__name__}) — the model server is busy "
                    "or under memory pressure, not offline."
                )
            raise Exception(
                f"Could not get a response from {info['provider']} at {info['base_url']} "
                f"after {MAX_ATTEMPTS} tries ({type(last_err).__name__}). "
                "Make sure your connection or local LLM is running!"
            )

    async def prefill(self, messages: List[Dict[str, Any]]) -> bool:
        """Has the local model read these messages ahead of time, without answering (one token, thrown away).
        The model server keeps what it read, so a later request that starts with the same messages only has
        to read what's new: reading the prompt is most of the wait on a Mac (~120 tokens/s for a 12B model).
        Local servers only; never recorded as training data. Returns False if it didn't happen."""
        if settings.inference_paused:
            return False
        from app.services import llm_routing
        route = llm_routing.current()
        if route and route.endpoint:
            return False                       # this turn runs on a cloud model: nothing to warm
        info = self.get_endpoint_info()
        if info["provider"] not in LOCAL_PROVIDERS:
            return False
        try:
            from app.services.memory_broker import memory_broker
            if memory_broker.teacher_paused:
                return False                   # unloaded for an image/video job: don't load it just to warm it
        except Exception:
            pass
        if info["provider"] in ("lm_studio", "ollama", "underkeel"):
            # Same doctrine, one level down: a warm-up must never CAUSE a load. If the
            # FIX C ledger does not show the model resident, there is nothing to warm.
            try:
                from app.services import model_budget
                resident = {e["model"] for e in model_budget.model_budget.resident()
                            if e["engine"] == info["provider"]}
                variant = ollama_context._variants.get(info["model"])
                if info["model"] not in resident and variant not in resident:
                    return False
            except Exception:
                pass
        payload: Dict[str, Any] = {"model": info["model"], "messages": host_messages(messages), "temperature": 0.0, "max_tokens": 1}
        if info["provider"] == "ollama":
            payload["model"] = await ollama_context.long_context_model(info["base_url"], info["model"])
        if info["provider"] in ("lm_studio", "ollama"):
            payload["reasoning_effort"] = "none"
        else:
            payload["chat_template_kwargs"] = {"enable_thinking": False}
        try:
            async with httpx.AsyncClient(timeout=httpx.Timeout(connect=3.0, read=90.0, write=10.0, pool=3.0)) as client:
                async with inference(info):
                    res = await client.post(f"{info['base_url']}/chat/completions", json=payload,
                                            headers={"Authorization": f"Bearer {info['api_key']}", "Content-Type": "application/json"})
            return res.status_code == 200
        except Exception:
            return False

    @run_obs.observed_model("stream")
    async def stream_chat_completion(
        self,
        messages: List[Dict[str, Any]],
        temperature: float = 0.3,
        max_tokens: int = 4096,
        tier: Optional[str] = None,
        endpoint_override: Optional[Dict[str, Any]] = None,
        task: Optional[str] = None,
        group_id: Optional[str] = None,
        think: Optional[bool] = None,
        tools: Optional[List[Dict[str, Any]]] = None,
        tool_choice: str = "auto",
        _rescue: bool = False,
    ) -> AsyncGenerator[Dict[str, Any], None]:
        """Streams text chunks and reasoning tokens directly. task: see chat_completion.
        think=False skips a local reasoning model's thinking phase (much faster first word).

        Telemetry (services/telemetry.py): every call that finishes or fails
        leaves one per-request record, built from the endpoint the call
        actually used and the usage the provider actually returned, so the
        served-by line under an answer names what really served it."""
        from app.services import telemetry
        scope: Dict[str, Any] = {}
        started = time.time()
        first_token_at: Optional[float] = None
        error_text: Optional[str] = None
        cancelled = False
        try:
            async for event in self._stream_chat_completion_impl(
                    messages, temperature=temperature, max_tokens=max_tokens, tier=tier,
                    endpoint_override=endpoint_override, task=task, group_id=group_id,
                    think=think, tools=tools, tool_choice=tool_choice, _rescue=_rescue,
                    _telemetry_scope=scope):
                if first_token_at is None and event.get("type") in ("content", "reasoning") and event.get("content"):
                    first_token_at = time.time()
                if event.get("type") == "error" and error_text is None:
                    error_text = str(event.get("content") or "error")
                yield event
        except (GeneratorExit, asyncio.CancelledError):
            cancelled = True
            raise
        except Exception as e:
            if error_text is None:
                error_text = f"{type(e).__name__}: {e}"
            raise
        finally:
            try:
                info = scope.get("info") or {}
                if error_text is not None and scope.get("usage") is None:
                    finish_reason = "error"
                elif cancelled:
                    finish_reason = "cancelled"
                else:
                    finish_reason = scope.get("finish_reason") or "stop"
                if cancelled:
                    meta = telemetry.cached_engine_meta(info)
                else:
                    try:
                        meta = await telemetry.engine_meta(info)
                    except Exception:
                        meta = telemetry.cached_engine_meta(info)
                record = telemetry.build_record(
                    info=info, usage=scope.get("usage"), started=started,
                    first_token_at=first_token_at, ended=time.time(),
                    finish_reason=finish_reason, error=error_text,
                    engine_meta=meta, client=telemetry.current_client())
                telemetry.record_call(record)
            except Exception:
                pass

    async def _stream_chat_completion_impl(
        self,
        messages: List[Dict[str, Any]],
        temperature: float = 0.3,
        max_tokens: int = 4096,
        tier: Optional[str] = None,
        endpoint_override: Optional[Dict[str, Any]] = None,
        task: Optional[str] = None,
        group_id: Optional[str] = None,
        think: Optional[bool] = None,
        tools: Optional[List[Dict[str, Any]]] = None,
        tool_choice: str = "auto",
        _rescue: bool = False,
        _telemetry_scope: Optional[Dict[str, Any]] = None,
    ) -> AsyncGenerator[Dict[str, Any], None]:
        """Streams text chunks and reasoning tokens directly. task: see chat_completion.
        think=False skips a local reasoning model's thinking phase (much faster first word)."""
        streamed: List[str] = []
        reasoned = 0
        started = time.time()
        if not endpoint_override and not tier:
            from app.services import llm_routing
            route = llm_routing.current()
            if route and route.endpoint:   # this turn runs on the stronger (cloud) model
                endpoint_override = route.endpoint
        try:
            from app.services import warmup
            warmup.note_prompt(messages, task)
        except Exception:
            pass
        info = endpoint_override or (self.resolve_endpoint_for_tier(tier) if tier else self.get_endpoint_info())
        info = await self._apply_auto_model(info, endpoint_override, tier)
        if _telemetry_scope is not None:
            _telemetry_scope["info"] = info
        if info["provider"] in ("openai", "gemini", "groq", "openrouter", "fireworks", "anthropic") and info["api_key"] == "missing":
            yield {"type": "error", "content": f"Missing API key for {info['provider'].upper()}. Please open Settings (⚙️) and enter your {info['provider'].replace('_', ' ').title()} API key."}
            return

        from app.services import model_budget
        try:
            info, engine_start = await self._ensure_local_or_route(info)
            if _telemetry_scope is not None:
                _telemetry_scope["info"] = info
        except model_budget.ModelBudgetRefused as e:
            yield {"type": "error", "content": str(e)}
            return
        url = f"{info['base_url']}/chat/completions"
        headers = {
            "Authorization": f"Bearer {info['api_key']}",
            "Content-Type": "application/json"
        }
        if max_tokens is None:
            max_tokens = 4096
        payload = {
            "model": info["model"],
            "messages": host_messages(reconcile_tool_transcript(messages)),
            **({"temperature": temperature} if _temperature_ok(info) else {}),
            _budget_key(info): max_tokens,
            "stream": True
        }
        if info["provider"] == "ollama":
            payload["model"] = await ollama_context.long_context_model(info["base_url"], info["model"])
        if info["provider"] in ("openai", "openrouter", "groq", "fireworks", "gemini", "ollama", "lm_studio", "underkeel", "local", "custom"):
            payload["stream_options"] = {"include_usage": True}   # token counts (cost, and the Usage tab for local models too)
        _usage: Optional[Dict[str, Any]] = None
        _finish_reason: Optional[str] = None
        if tools:
            payload["tools"] = tools
            payload["tool_choice"] = tool_choice
        try:
            from app.services import harness_turbo
            harness_turbo.optimize_payload(payload, info)
        except Exception:
            pass
        _quiet_thinking(payload, info, think)
        _apply_tools_effort(payload, info)

        restarted = False
        async with httpx.AsyncClient(timeout=_client_timeout(info)) as client:
            backoff = None
            for attempt in range(1, MAX_ATTEMPTS + 1):
                if backoff is not None:
                    # Wait after releasing the connection and inference slot.
                    await asyncio.sleep(backoff)
                    backoff = None
                # A retry must never append new deltas to an abandoned response.
                _usage = _finish_reason = None
                try:
                    async with _open_stream(client, url, payload, headers, info) as response:
                        if response.status_code != 200:
                            err_body = await response.aread()
                            if (attempt < MAX_ATTEMPTS and await _adapt_request(
                                    payload, info, response.status_code, err_body.decode("utf-8", "ignore"))):
                                continue
                            if response.status_code in RETRYABLE_STATUS and attempt < MAX_ATTEMPTS:
                                logger.warning(f"LLM HTTP {response.status_code}, retrying ({attempt}/{MAX_ATTEMPTS})")
                                backoff = _retry_delay(response, attempt)
                                if backoff is not None:
                                    continue
                            yield {"type": "error", "content": ollama_context.friendly_error(info, response.status_code, err_body.decode("utf-8", "ignore"))
                                   or plain_error(info, response.status_code, err_body.decode('utf-8', 'ignore'))}
                            return

                        in_think_tag = False
                        think_buf = ""
                        loop_tail = ""
                        loop_tripped = False
                        async for line in _lines(response, info):
                            if not line:
                                continue
                            if line.startswith("data:"):
                                data_str = line[5:].strip()
                                if data_str == "[DONE]":
                                    break
                                try:
                                    chunk = json.loads(data_str)
                                    run_obs.output_received(chunk)
                                    if chunk.get("error"):
                                        err_info = chunk["error"]
                                        err_msg = err_info.get("message", str(err_info)) if isinstance(err_info, dict) else str(err_info)
                                        logger.error(f"LLM streaming error: {err_msg}")
                                        yield {"type": "error", "content": f"LLM error: {err_msg}"}
                                        return
                                    if chunk.get("usage"):
                                        _usage = chunk["usage"]
                                    if not chunk.get("choices"):
                                        continue  # usage-only frame
                                    choice = chunk["choices"][0]
                                    if _finish_reason and (choice.get("delta") or choice.get("finish_reason") not in (None, _finish_reason)):
                                        raise ValueError("data after final choice")
                                    if choice.get("finish_reason"):
                                        _finish_reason = choice["finish_reason"]
                                    delta = choice.get("delta") or {}

                                    # Reasoning / thought tokens
                                    if delta.get("reasoning") and not delta.get("reasoning_content"):
                                        delta["reasoning_content"] = delta["reasoning"]
                                    if delta.get("reasoning_content"):
                                        reasoned += len(delta["reasoning_content"])
                                        yield {"type": "reasoning", "content": delta["reasoning_content"]}
                                    # Final content tokens (split inline <think>...</think> out of visible content)
                                    if delta.get("content"):
                                        c_tok = delta["content"]
                                        if "<|tool_call" in c_tok or "<tool_call" in c_tok:
                                            continue
                                        think_buf += c_tok
                                        while think_buf:
                                            if in_think_tag:
                                                end_idx = think_buf.find("</think>")
                                                if end_idx != -1:
                                                    r_part = think_buf[:end_idx]
                                                    if r_part:
                                                        reasoned += len(r_part)
                                                        if think is not False:
                                                            yield {"type": "reasoning", "content": r_part}
                                                    think_buf = think_buf[end_idx + 8:].lstrip("\n")
                                                    in_think_tag = False
                                                    continue
                                                # Hold back up to 8 chars in case </think> is split across chunks
                                                if len(think_buf) > 8:
                                                    r_part = think_buf[:-8]
                                                    think_buf = think_buf[-8:]
                                                    reasoned += len(r_part)
                                                    if think is not False:
                                                        yield {"type": "reasoning", "content": r_part}
                                                break
                                            else:
                                                start_idx = think_buf.find("<think>")
                                                if start_idx != -1:
                                                    vis = think_buf[:start_idx]
                                                    if vis:
                                                        streamed.append(vis)
                                                        yield {"type": "content", "content": vis}
                                                    think_buf = think_buf[start_idx + 7:]
                                                    in_think_tag = True
                                                    continue
                                                # Hold back up to 7 chars if buffer ends with a partial '<think>' prefix
                                                hold = 0
                                                for k in range(1, min(7, len(think_buf)) + 1):
                                                    if "<think>".startswith(think_buf[-k:]):
                                                        hold = k
                                                emit = think_buf[:-hold] if hold else think_buf
                                                think_buf = think_buf[-hold:] if hold else ""
                                                if emit:
                                                    streamed.append(emit)
                                                    loop_tail = (loop_tail + emit)[-128:]
                                                    if _is_repetition_loop(loop_tail):
                                                        loop_tripped = True
                                                        logger.warning(f"Repetition loop detected on {info['model']}; aborting stream.")
                                                        yield {"type": "error", "content": f"Stopped: `{info['model']}` got stuck in a repetition loop. Try switching to a larger model in the top bar."}
                                                        break
                                                    yield {"type": "content", "content": emit}
                                                break
                                    if loop_tripped:
                                        break
                                    if choice.get("finish_reason") == "length":
                                        logger.warning(f"LLM stream hit max_tokens={max_tokens}; output was cut off.")
                                except (ValueError, TypeError, KeyError, AttributeError, IndexError) as exc:
                                    raise httpx.RemoteProtocolError("invalid model stream frame") from exc
                        else:
                            if info["provider"] in ENDS_WITH_DONE or not _finish_reason:
                                raise httpx.RemoteProtocolError("missing stream terminator")
                        if loop_tripped:
                            return
                        if think_buf and not in_think_tag:
                            streamed.append(think_buf)
                            yield {"type": "content", "content": think_buf}
                    from app.services import llm_routing
                    llm_routing.record(info["provider"], info["model"], _usage,
                                       prompt_chars=len(json.dumps(messages)), completion_chars=sum(len(x) for x in streamed) + reasoned,
                                       kind="stream", task=task, started=started, key_profile=info.get("key_profile"))
                    if _telemetry_scope is not None:
                        _telemetry_scope.update(usage=_usage, finish_reason=_finish_reason)
                    if task and streamed:
                        from app.services import dataset_recorder
                        ex_id = dataset_recorder.capture(
                            task=task, messages=messages, response="".join(streamed),
                            model=info["model"], provider=info["provider"], think=True,
                            latency_ms=int((time.time() - started) * 1000), group_id=group_id,
                        )
                        if ex_id:  # lets the caller label this decision once its outcome is known
                            yield {"type": "example_id", "id": ex_id}
                    if not streamed and reasoned and not _rescue:
                        # It thought but never answered (a reasoning model that used up its budget thinking): ask
                        # once more for just the answer, with more room, so the chat never ends on thoughts alone.
                        logger.warning(f"{info['provider']} returned only reasoning ({reasoned} chars); asking for the answer")
                        async for ch in self.stream_chat_completion(
                                messages=messages + [{"role": "user", "content": "Now write your final answer directly, without thinking out loud."}],
                                temperature=temperature, max_tokens=max(int(max_tokens) * 3, 1500), tier=tier,
                                endpoint_override=endpoint_override, task=task, group_id=group_id, think=False, _rescue=True):
                            if ch.get("type") != "reasoning":
                                yield ch
                    return
                except (httpx.ConnectError, httpx.ConnectTimeout) as e:
                    if attempt < MAX_ATTEMPTS and not (streamed or reasoned):
                        if await _recover_underkeel(info, engine_start, attempted=restarted, partial=bool(streamed or reasoned)):
                            restarted = True
                            continue
                        logger.warning(f"LLM {type(e).__name__}, retrying ({attempt}/{MAX_ATTEMPTS})")
                        await asyncio.sleep(1.5 * attempt)
                        continue
                    yield {"type": "error", "content": ollama_context.friendly_error(info)
                           or plain_error(info)}
                    return
                except EngineStuck as e:
                    err = await _after_stall(info, e, engine_start, restarted, said=bool(streamed or reasoned))
                    if err or attempt == MAX_ATTEMPTS:
                        yield {"type": "error", "content": err or "The model stalled on the final attempt."}
                        return
                    from app.services.local_engine import local_engine
                    restarted, engine_start = True, local_engine.started_at
                    continue
                except UnderkeelBusyTimeout as e:
                    yield {"type": "error", "content": str(e)}
                    return
                except StreamStalled as e:
                    yield {"type": "error", "content": f"{info['provider']} stopped responding (no output for {e.quiet:.0f}s)."}
                    return
                except httpx.ReadTimeout:
                    yield {"type": "error", "content": f"{info['provider']} stopped responding (no output for {LLM_TIMEOUT.read:.0f}s)."}
                    return
                except (httpx.RemoteProtocolError, httpx.ReadError):
                    # No tool is dispatched until the whole decision is ready.
                    # Retry inference only, on the same endpoint, before visible output.
                    if attempt < MAX_ATTEMPTS and not (streamed or reasoned):
                        if await _recover_underkeel(info, engine_start, attempted=restarted, partial=False):
                            restarted = True
                        else:
                            backoff = 1.5 * attempt
                        continue
                    yield {"type": "error", "content": "The model stream was interrupted or malformed. "
                           "This response is incomplete."}
                    return

    @run_obs.observed_model("deliberate")
    async def deliberate_stream(
        self,
        messages: List[Dict[str, Any]],
        tools: Optional[List[Dict[str, Any]]] = None,
        tool_choice: str = "auto",
        temperature: float = 0.2,
        max_tokens: int = 4096,
        tier: Optional[str] = None,
        endpoint_override: Optional[Dict[str, Any]] = None,
        *, worker_recovery=False, worker_guard=None
    ) -> AsyncGenerator[Dict[str, Any], None]:
        """
        Streams reasoning tokens live, detects whether tool calls or conversational answers
        are being formulated, and yields live tokens + final deliberation structure.
        """
        _started = time.time()
        if not endpoint_override and not tier:
            from app.services import llm_routing
            route = llm_routing.current()
            if route and route.endpoint:   # this turn runs on the stronger (cloud) model
                endpoint_override = route.endpoint
        info = endpoint_override or (self.resolve_endpoint_for_tier(tier) if tier else self.get_endpoint_info())
        info = await self._apply_auto_model(info, endpoint_override, tier)
        if info["provider"] in ("openai", "gemini", "groq", "openrouter", "fireworks", "anthropic") and info["api_key"] == "missing":
            yield {"type": "error", "content": f"Missing API key for {info['provider'].upper()}. Please open Settings (⚙️) and enter your {info['provider'].replace('_', ' ').title()} API key."}
            return

        from app.services import model_budget, verification_backup
        recover = (worker_recovery and not endpoint_override and not tier and info["provider"] in CLOUD_PROVIDERS)
        if worker_guard:
            worker_guard(info)
        try:
            info, engine_start = await self._ensure_local_or_route(info)
            if worker_guard:
                worker_guard(info)
        except model_budget.ModelBudgetRefused as e:
            yield {"type": "error", "content": str(e)}
            return
        url = f"{info['base_url']}/chat/completions"
        headers = {
            "Authorization": f"Bearer {info['api_key']}",
            "Content-Type": "application/json"
        }
        payload: Dict[str, Any] = {
            "model": info["model"],
            "messages": host_messages(reconcile_tool_transcript(messages)),
            **({"temperature": temperature} if _temperature_ok(info) else {}),
            _budget_key(info): max_tokens,
            "stream": True
        }
        if info["provider"] == "ollama":
            payload["model"] = await ollama_context.long_context_model(info["base_url"], info["model"])
        if info["provider"] in ("openai", "openrouter", "groq", "fireworks", "gemini", "ollama", "lm_studio", "underkeel", "local", "custom"):
            payload["stream_options"] = {"include_usage": True}   # token counts (cost, and the Usage tab for local models too)
        _usage: Optional[Dict[str, Any]] = None
        if tools:
            payload["tools"] = tools
            payload["tool_choice"] = tool_choice
        _apply_tools_effort(payload, info)

        tool_calls_map: Dict[int, Dict[str, Any]] = {}
        full_reasoning = ""
        full_content = ""

        restarted = False
        async with httpx.AsyncClient(timeout=_client_timeout(info), trust_env=not worker_guard) as client:
            backoff = None
            for attempt in range(1, MAX_ATTEMPTS + 1):
                if backoff is not None:
                    # Wait after releasing the connection and inference slot.
                    await asyncio.sleep(backoff)
                    backoff = None
                # A retry must never append new deltas to an abandoned response.
                _usage = _finish_reason = None
                tool_calls_map.clear()
                full_content = full_reasoning = ""
                try:
                    async with _open_stream(client, url, payload, headers, info, guard=worker_guard) as response:
                        if response.status_code != 200:
                            err_body = await response.aread()
                            if (attempt < MAX_ATTEMPTS and await _adapt_request(
                                    payload, info, response.status_code, err_body.decode("utf-8", "ignore"))):
                                continue
                            if response.status_code in RETRYABLE_STATUS and attempt < MAX_ATTEMPTS:
                                logger.warning(f"LLM HTTP {response.status_code}, retrying ({attempt}/{MAX_ATTEMPTS})")
                                backoff = _retry_delay(response, attempt)
                                if backoff is not None:
                                    continue
                            if (recover and attempt == MAX_ATTEMPTS and response.status_code in RETRYABLE_STATUS
                                    and not (response.status_code == 429 and _account_error(response.text))):
                                raise verification_backup.Unavailable(info, "Cloud worker unavailable.")
                            yield {"type": "error", "content": ollama_context.friendly_error(info, response.status_code, err_body.decode("utf-8", "ignore"))
                                   or plain_error(info, response.status_code, err_body.decode('utf-8', 'ignore'))}
                            return

                        async for line in _lines(response, info):
                            if not line:
                                continue
                            if line.startswith("event: error"):
                                yield {"type": "error", "content": "The provider reported a stream error. No tools ran for this response."}
                                return
                            if line.startswith("data:"):
                                data_str = line[5:].strip()
                                if data_str == "[DONE]":
                                    break
                                try:
                                    chunk = json.loads(data_str)
                                    run_obs.output_received(chunk)
                                    if chunk.get("error"):
                                        err_info = chunk["error"]
                                        err_msg = err_info.get("message", str(err_info)) if isinstance(err_info, dict) else str(err_info)
                                        logger.error(f"LLM streaming error from provider: {err_msg}")
                                        yield {"type": "error", "content": f"LLM error: {err_msg}"}
                                        return
                                    if chunk.get("usage"):
                                        _usage = chunk["usage"]

                                    choices = chunk.get("choices", [])
                                    if not choices:
                                        continue
                                    choice = choices[0]
                                    if _finish_reason and (choice.get("delta") or choice.get("finish_reason") not in (None, _finish_reason)):
                                        raise ValueError("data after final choice")
                                    if choice.get("finish_reason"):
                                        _finish_reason = choice["finish_reason"]
                                    delta = choice.get("delta") or {}

                                    # Live reasoning stream
                                    if delta.get("reasoning") and not delta.get("reasoning_content"):
                                        delta["reasoning_content"] = delta["reasoning"]
                                    if delta.get("reasoning_content"):
                                        r_tok = delta["reasoning_content"]
                                        full_reasoning += r_tok
                                        yield {"type": "reasoning", "content": r_tok}

                                    # Live content stream (if not accumulating tool calls or tool tags)
                                    if delta.get("content"):
                                        c_tok = delta["content"]
                                        full_content += c_tok
                                        if not tool_calls_map and "<|tool_call" not in full_content and "<tool_call" not in full_content and "call:" not in full_content:
                                            yield {"type": "content", "content": c_tok}

                                    # Accumulate streamed tool calls
                                    if delta.get("tool_calls"):
                                        for tc in delta["tool_calls"]:
                                            idx = tc.get("index", 0)
                                            if type(idx) is not int or idx < 0:
                                                raise ValueError("invalid tool index")
                                            if idx not in tool_calls_map:
                                                tool_calls_map[idx] = {
                                                    "id": tc.get("id", ""),
                                                    "name": "",
                                                    "arguments": ""
                                                }
                                            if tc.get("id"):
                                                if tool_calls_map[idx]["id"] not in ("", None, tc["id"]):
                                                    raise ValueError("conflicting tool ids")
                                                tool_calls_map[idx]["id"] = tc["id"]
                                            fn = tc.get("function", {})
                                            if fn.get("name"):
                                                tool_calls_map[idx]["name"] += fn["name"]
                                            if fn.get("arguments"):
                                                tool_calls_map[idx]["arguments"] += fn["arguments"]

                                except (ValueError, TypeError, KeyError, AttributeError, IndexError) as exc:
                                    raise httpx.RemoteProtocolError("invalid model stream frame") from exc
                        else:
                            if info["provider"] in ENDS_WITH_DONE or not _finish_reason:
                                raise httpx.RemoteProtocolError("missing stream terminator")
                        if not tool_calls_map and not full_content.strip() and _finish_reason in (None, "stop", "end_turn"):
                            raise httpx.RemoteProtocolError("empty model decision")

                    break
                except (httpx.ConnectError, httpx.ConnectTimeout) as e:
                    if attempt < MAX_ATTEMPTS and not (full_content or full_reasoning):
                        if await _recover_underkeel(info, engine_start, attempted=restarted,
                                                    partial=bool(full_content or full_reasoning)):
                            restarted = True
                            continue
                        logger.warning(f"LLM {type(e).__name__}, retrying ({attempt}/{MAX_ATTEMPTS})")
                        await asyncio.sleep(1.5 * attempt)
                        continue
                    if recover and attempt == MAX_ATTEMPTS and not (full_content or full_reasoning or tool_calls_map):
                        raise verification_backup.Unavailable(info, "Cloud worker offline.") from e
                    yield {"type": "error", "content": ollama_context.friendly_error(info)
                           or plain_error(info)}
                    return
                except EngineStuck as e:
                    err = await _after_stall(info, e, engine_start, restarted, said=bool(full_content or full_reasoning))
                    if err or attempt == MAX_ATTEMPTS:
                        yield {"type": "error", "content": err or "The model stalled on the final attempt."}
                        return
                    from app.services.local_engine import local_engine
                    restarted, engine_start = True, local_engine.started_at
                    continue
                except UnderkeelBusyTimeout as e:
                    yield {"type": "error", "content": str(e)}
                    return
                except StreamStalled as e:
                    yield {"type": "error", "content": f"{info['provider']} stopped responding (no output for {e.quiet:.0f}s)."}
                    return
                except httpx.ReadTimeout as e:
                    if recover and not (full_content or full_reasoning or tool_calls_map):
                        if attempt < MAX_ATTEMPTS:
                            backoff = 1.5 * attempt
                            continue
                        raise verification_backup.Unavailable(info, "Cloud worker timed out.") from e
                    yield {"type": "error", "content": f"{info['provider']} stopped responding (no output for {LLM_TIMEOUT.read:.0f}s)."}
                    return
                except (httpx.RemoteProtocolError, httpx.ReadError):
                    # No tool is dispatched until the whole decision is ready.
                    # Retry inference only, on the same endpoint, before visible output.
                    if attempt < MAX_ATTEMPTS and not (full_content or full_reasoning):
                        if await _recover_underkeel(info, engine_start, attempted=restarted, partial=False):
                            restarted = True
                        else:
                            backoff = 1.5 * attempt
                        continue
                    yield {"type": "error", "content": "The model stream was interrupted or malformed. "
                           "This response is incomplete."}
                    return

        if _finish_reason and _finish_reason not in ("stop", "tool_calls", "function_call", "end_turn"):
            yield {"type": "error", "content": "The model stopped before completing its decision. No tools ran for this response."}
            return
        formatted_tool_calls = []
        for idx in sorted(tool_calls_map.keys()):
            item = tool_calls_map[idx]
            if item.get("name"):
                formatted_tool_calls.append({
                    "id": item.get("id") or f"call_{idx}",
                    "type": "function",
                    "function": {
                        "name": item["name"],
                        "arguments": item["arguments"]
                    }
                })

        # Fallback: Parse raw tool calls in full_content if model outputted tags directly
        if not tool_calls_map and ("<|tool_call" in full_content or "<tool_call" in full_content or "call:" in full_content):
            raw_calls, cleaned_content = self._extract_raw_tool_calls(full_content)
            for i, rc in enumerate(raw_calls):
                formatted_tool_calls.append({
                    "id": f"call_raw_{i}",
                    "type": "function",
                    "function": {
                        "name": rc["name"],
                        "arguments": rc["arguments"]
                    }
                })
            full_content = cleaned_content

        if (sorted(tool_calls_map) != list(range(len(tool_calls_map)))
                or any(not item["name"] for item in tool_calls_map.values())
                or (_finish_reason in ("tool_calls", "function_call") and not formatted_tool_calls)
                or not _valid_tool_batch(formatted_tool_calls)):
            yield {"type": "error", "content": "The model returned an incomplete tool request. No tools ran for this response."}
            return

        from app.services import llm_routing
        llm_routing.record(info["provider"], info["model"], _usage,
                           prompt_chars=len(json.dumps(messages)), completion_chars=len(full_content) + len(full_reasoning),
                           kind="deliberate", started=_started, key_profile=info.get("key_profile"))
        yield {
            "type": "deliberation_complete",
            "tool_calls": formatted_tool_calls,
            "content": full_content,
            "reasoning": full_reasoning
        }

    def _extract_raw_tool_calls(self, text: str) -> Tuple[List[Dict[str, str]], str]:
        calls = []
        p1 = re.compile(
            r'(?:<\|?tool_call\|?>)?\s*(?:call:)?([a-zA-Z0-9_]+)\s*(\{.*?\})\s*(?:<\|?/?tool_call\|?>)?',
            re.DOTALL
        )
        for m in p1.finditer(text):
            name = m.group(1).strip()
            raw_args = m.group(2).strip()
            if not name or name in ("call", "tool_call"):
                continue
            fixed = re.sub(r'([{,]\s*)([a-zA-Z_][a-zA-Z0-9_]*)\s*:', r'\1"\2":', raw_args)
            fixed = fixed.replace("'", '"')
            try:
                parsed = json.loads(fixed)
                arg_str = json.dumps(parsed)
            except Exception:
                arg_str = raw_args
            calls.append({"name": name, "arguments": arg_str})

        clean_text = p1.sub("", text).strip()
        clean_text = re.sub(r'<\|?/?tool_call\|?>', '', clean_text).strip()
        return calls, clean_text

llm_service = LLMService()


def _fireworks_presets():
    from app.services import pricing
    rows = (pricing.table() or {}).get("providers", {}).get("fireworks", {})
    presets = []
    for model, row in rows.items():
        rates = (f"${row['input']:.2f} in / ${row['cached']:g} cached / ${row['output']:.2f} out per 1M"
                 " · uncensored status unverified")
        presets.append({"id": model, "name": f"{row['name']} · {rates}",
                        "is_loaded": True, "uncensored": row["uncensored"]})
    return presets
