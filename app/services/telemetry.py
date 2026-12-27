"""
Per-request telemetry (TELEMETRY-SPEC.md, slice 1).

One record per model call served through this backend, built from what the
serving call actually returned: the token counts and timings in the
provider's own response, the local engine's /api/status for the fields only
the engine knows (version, quant), and backend-side timing for the fields
only the backend can see (time to first token, total time). A field the
source cannot report stays None. Nothing is estimated: no cache split, no
queue time, no decode speed the response did not carry.

Records are user-owned and local only. Each record is appended as one JSON
line to telemetry/requests.jsonl in Xod's app data dir, and the record for
the answer being read is handed back to the requesting client in the chat
stream (services' caller in app/main.py), so the served-by line under each
answer names the backend that actually served it. The only network call in
this module is the local engine's own status read.
"""
import json
import socket
import threading
import time
import uuid
from collections import deque
from contextvars import ContextVar
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional
from urllib.parse import urlparse

from app.paths import DATA_DIR

# Mirrors app/services/llm.py (imported lazily there to avoid a cycle; the
# tuples are small and stable, and llm.py remains the source of truth for
# routing decisions).
CLOUD_PROVIDERS = ("openai", "gemini", "groq", "openrouter", "fireworks", "anthropic", "custom")
LOCAL_PROVIDERS = ("underkeel", "xod", "lm_studio", "ollama", "local")

_FIELDS = (
    "ts", "request_id", "client", "client_device", "server_device", "route",
    "provider", "engine_version", "model", "model_quant", "endpoint",
    "prompt_tokens", "cached_tokens", "fresh_tokens", "ttft_ms", "prefill_ms",
    "decode_tps", "output_tokens", "total_ms", "queue_ms", "finish_reason",
    "error",
)

_lock = threading.Lock()
_recent: deque = deque(maxlen=500)

# The chat endpoint (app/main.py) opens a collection for each turn; records
# built while it is active are gathered there so the turn's final SSE event
# can carry the record of the call that produced the answer.
_collector: ContextVar = ContextVar("xod_telemetry_collector", default=None)

# Local engine status is cached briefly: a status read per answer is cheap,
# but a chat turn can make several model calls in a row.
_meta_cache: Dict[str, Any] = {"at": 0.0, "key": None, "meta": {}}
_META_TTL = 20.0


def telemetry_path() -> Path:
    return DATA_DIR / "telemetry" / "requests.jsonl"


def _hostname() -> str:
    try:
        return socket.gethostname() or "this device"
    except Exception:
        return "this device"


def _first(usage: Dict[str, Any], *keys: str):
    for k in keys:
        v = usage.get(k)
        if v is not None:
            return v
    return None


def usage_fields(usage: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    """Token counts and speeds from a serving response's usage object.

    Two shapes are understood: OpenAI-style (prompt_tokens /
    completion_tokens, plus Underkeel's prefill_ms and tokens_per_second on
    its OpenAI-compatible endpoint) and the native generate shape
    (prompt_eval_count / eval_count with nanosecond durations, where
    decode_tps = eval_count / eval_duration in seconds). Anything the
    response did not carry comes back None.
    """
    out = {"prompt_tokens": None, "output_tokens": None,
           "prefill_ms": None, "decode_tps": None}
    if not usage:
        return out
    out["prompt_tokens"] = _first(usage, "prompt_tokens", "prompt_eval_count", "input_tokens")
    out["output_tokens"] = _first(usage, "completion_tokens", "eval_count", "output_tokens")
    prefill = usage.get("prefill_ms")
    if prefill is None and usage.get("prompt_eval_duration") is not None:
        prefill = usage["prompt_eval_duration"] / 1_000_000.0   # ns to ms
    out["prefill_ms"] = round(prefill, 3) if isinstance(prefill, (int, float)) else None
    tps = usage.get("tokens_per_second")
    if tps is None:
        count, dur = usage.get("eval_count"), usage.get("eval_duration")
        if count is not None and dur:
            tps = count / (dur / 1_000_000_000.0)               # ns to s
    out["decode_tps"] = round(tps, 2) if isinstance(tps, (int, float)) else None
    return out


def build_record(*, info: Dict[str, Any], usage: Optional[Dict[str, Any]],
                 started: float, first_token_at: Optional[float], ended: float,
                 finish_reason: str, error: Optional[str],
                 engine_meta: Optional[Dict[str, Any]] = None,
                 client: str = "desktop") -> Dict[str, Any]:
    """Assembles one spec record from the pieces of a finished call.

    `info` is the endpoint dict the call was actually made with (provider,
    model, base_url), so the record describes what served the answer, never
    what was merely selected. `engine_meta` carries engine-reported facts
    (engine_version, model_quant, server_device) when they could be read.
    """
    provider = (info or {}).get("provider") or "unknown"
    is_cloud = provider in CLOUD_PROVIDERS
    meta = engine_meta or {}
    from app.services.harness_turbo import prompt_cache_split
    uf = usage_fields(usage)
    cached, fresh = prompt_cache_split(provider, usage)
    base_url = (info or {}).get("base_url") or ""
    path = urlparse(base_url).path.rstrip("/") if base_url else ""
    record = {
        "ts": datetime.fromtimestamp(started, timezone.utc).astimezone().isoformat(),
        "request_id": str(uuid.uuid4()),
        "client": client,
        "client_device": _hostname(),
        "server_device": meta.get("server_device") or (provider if is_cloud else _hostname()),
        "route": "cloud" if is_cloud else "local_engine",
        "provider": provider,
        "engine_version": meta.get("engine_version"),
        "model": (info or {}).get("model"),
        "model_quant": meta.get("model_quant", "unknown" if not is_cloud else None),
        "endpoint": f"{path}/chat/completions" if path else "/chat/completions",
        "prompt_tokens": uf["prompt_tokens"],
        "cached_tokens": cached,
        "fresh_tokens": fresh,
        "ttft_ms": round((first_token_at - started) * 1000) if first_token_at else None,
        "prefill_ms": uf["prefill_ms"],
        "decode_tps": uf["decode_tps"],
        "output_tokens": uf["output_tokens"],
        "total_ms": round((ended - started) * 1000),
        "queue_ms": None,           # the engine cannot measure this yet
        "finish_reason": finish_reason,
        "error": (str(error)[:300] if error else None),
    }
    return record


def record_call(record: Dict[str, Any]) -> None:
    """Appends the record to the local JSONL store and to the active turn
    collection, if any. Never raises: telemetry must not break a chat."""
    try:
        path = telemetry_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        line = json.dumps(record, ensure_ascii=False)
        with _lock:
            with open(path, "a", encoding="utf-8") as f:
                f.write(line + "\n")
            _recent.append(record)
        collector = _collector.get()
        if collector is not None:
            collector["records"].append(record)
    except Exception:
        pass


def start_collection(client: str = "desktop"):
    """Opens a per-turn collection (used by the /api/chat stream). Returns
    (token, collector); end_collection(token) closes it."""
    collector = {"client": client, "records": []}
    token = _collector.set(collector)
    return token, collector


def end_collection(token) -> None:
    try:
        _collector.reset(token)
    except Exception:
        pass


def current_client() -> str:
    collector = _collector.get()
    return (collector or {}).get("client") or "desktop"


def last_record(collector: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    records = (collector or {}).get("records") or []
    return records[-1] if records else None


def _status_meta(status: Dict[str, Any]) -> Dict[str, Any]:
    engine = status.get("engine") or "underkeel"
    version = status.get("version")
    return {
        "engine_version": f"{engine} {version}".strip() if version else engine,
        "model_quant": status.get("quant") or "unknown",
        "server_device": _hostname(),
    }


def cached_engine_meta(info: Dict[str, Any]) -> Dict[str, Any]:
    """Engine facts already read this process, with no network call. Used on
    paths (like a cancelled stream) where awaiting a status read is unsafe."""
    provider = (info or {}).get("provider") or ""
    if provider in CLOUD_PROVIDERS:
        return {"server_device": provider, "model_quant": None}
    if provider == "underkeel" and _meta_cache.get("key") == provider:
        return dict(_meta_cache.get("meta") or {})
    if provider in LOCAL_PROVIDERS:
        return {"model_quant": "unknown", "server_device": _hostname()}
    return {}


async def engine_meta(info: Dict[str, Any]) -> Dict[str, Any]:
    """Engine-reported facts for a record: for Underkeel, one /api/status
    read (cached briefly) gives engine version and loaded quant. Other local
    engines are not queried in slice 1, so their quant stays "unknown";
    cloud providers have no engine to ask."""
    provider = (info or {}).get("provider") or ""
    if provider in CLOUD_PROVIDERS:
        return {"server_device": provider, "model_quant": None}
    if provider in LOCAL_PROVIDERS and provider != "underkeel":
        return {"model_quant": "unknown", "server_device": _hostname()}
    if provider != "underkeel":
        return {}
    now = time.time()
    if _meta_cache.get("key") == provider and now - _meta_cache.get("at", 0) < _META_TTL:
        return dict(_meta_cache.get("meta") or {})
    meta: Dict[str, Any] = {"model_quant": "unknown", "server_device": _hostname()}
    try:
        import httpx
        from app.services.llm import LLMService
        base = LLMService().get_underkeel_native_base()
        async with httpx.AsyncClient(timeout=2.0) as client:
            res = await client.get(f"{base}/api/status")
            if res.status_code == 200:
                st = res.json()
                if st.get("engine") == "underkeel":
                    meta = _status_meta(st)
    except Exception:
        pass
    _meta_cache.update({"at": now, "key": provider, "meta": meta})
    return dict(meta)


def recent_records(limit: int = 400) -> List[Dict[str, Any]]:
    """The most recent records from the local store (plus this process's
    in-memory tail), oldest first. Reads at most the last 512 KB of the
    JSONL file, which is far more than the speed median needs."""
    records: List[Dict[str, Any]] = []
    try:
        path = telemetry_path()
        if path.exists():
            with open(path, "rb") as f:
                f.seek(0, 2)
                size = f.tell()
                f.seek(max(0, size - 512 * 1024))
                text = f.read().decode("utf-8", "ignore")
            for line in text.splitlines():
                line = line.strip()
                if not line:
                    continue
                try:
                    records.append(json.loads(line))
                except Exception:
                    continue
    except Exception:
        pass
    if not records:
        records = list(_recent)
    return records[-limit:]


def median_decode_tps(provider: Optional[str] = None, limit: int = 20) -> Optional[float]:
    """Median decode speed over the last `limit` records for one provider,
    from this device's own telemetry history. None when there is no history:
    a host row shows no speed line rather than a number it did not earn."""
    speeds = [r["decode_tps"] for r in recent_records()
              if r.get("decode_tps") is not None
              and (provider is None or r.get("provider") == provider)]
    speeds = speeds[-limit:]
    if not speeds:
        return None
    speeds.sort()
    mid = len(speeds) // 2
    value = speeds[mid] if len(speeds) % 2 else (speeds[mid - 1] + speeds[mid]) / 2
    return round(value, 1)
