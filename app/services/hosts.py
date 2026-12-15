"""
Saved hosts registry (DEVICE-ROUTING-SPEC.md, slice 1).

The registry lives in Xod's app data dir as hosts.json and is user-owned,
like the telemetry store: it is never uploaded or synced. A credential is
stored only as a reference (credential_ref) into the platform key store or
the key-profile store, never as a plaintext secret in this file.

First run (the Dec 9 amendment): when hosts.json does not exist, and again
conservatively on later loads, the registry is built from the configuration
this install already holds: the local Underkeel serve, the currently
configured backend, and every cloud provider that already has a key. The
configured backend is marked active. Import is idempotent: an entry whose
identity is already present is left untouched, so a user rename is never
overwritten and importing twice creates no duplicates.

Switching the active backend writes through app.config.save_model_choice,
which is the same persistence the real endpoint resolution reads, so the
next /api/chat actually goes to the selected backend. Selecting a local
host that does not answer its status read fails with a clear error and
changes nothing: a switch is never a silent substitution.
"""
import json
import threading
import time
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional
from urllib.parse import urlparse

from app.paths import DATA_DIR

_lock = threading.Lock()

# Provider sets mirror app/services/llm.py (the routing source of truth).
CLOUD_PROVIDERS = ("openai", "gemini", "groq", "openrouter", "fireworks", "anthropic", "custom")
LOCAL_PROVIDERS = ("underkeel", "xod", "lm_studio", "ollama", "local")
PROVIDER_NAMES = {"underkeel": "Underkeel", "ollama": "Ollama", "lm_studio": "LM Studio",
                  "xod": "The built-in model", "local": "The local model server",
                  "openai": "OpenAI", "gemini": "Gemini", "groq": "Groq",
                  "openrouter": "OpenRouter", "fireworks": "Fireworks",
                  "anthropic": "Claude", "custom": "Your model server"}


def hosts_path() -> Path:
    return DATA_DIR / "hosts.json"


def _now_iso() -> str:
    return datetime.now().astimezone().isoformat()


def _new_entry(*, display_name: str, kind: str, engine: str,
               address_candidates: List[str],
               credential_ref: Optional[str] = None,
               models: Optional[List[str]] = None) -> Dict[str, Any]:
    entry = {
        "host_id": str(uuid.uuid4()),
        "display_name": display_name,
        "kind": kind,
        "engine": engine,
        "address_candidates": list(address_candidates),
        "credential_ref": credential_ref,
        "paired_at": _now_iso(),
        "last_seen_at": None,
        "last_model": None,
    }
    if models is not None:
        entry["models"] = models
    return entry


def _dedupe_key(entry: Dict[str, Any]):
    if entry.get("kind") == "cloud":
        return ("cloud", entry.get("engine"))
    return ("local_engine", entry.get("engine"),
            tuple(entry.get("address_candidates") or ()))


def _root_of(base_url: str) -> str:
    p = urlparse(base_url or "")
    if p.scheme and p.netloc:
        return f"{p.scheme}://{p.netloc}"
    return (base_url or "").rstrip("/")


def _cloud_credential_ref(provider: str) -> Optional[str]:
    """A reference into the key store for this provider's key, never the key."""
    try:
        from app.services import key_profiles
        if key_profiles.has_metadata(provider):
            profile = key_profiles.active_profile(provider)
            pid = profile.get("id") if isinstance(profile, dict) else None
            return f"key-profile:{provider}:{pid}" if pid else f"key-profiles:{provider}"
    except Exception:
        pass
    return f"secret-store:{provider}_api_key"


def _provider_has_key(provider: str) -> bool:
    """True when this install holds a usable key for the provider. A provider
    with no key store at all (the custom server) is not key gated: its
    credential is the configured address, not a key."""
    try:
        from app.services import key_profiles
        if provider not in key_profiles.KEY_PROVIDERS:
            return True
        if key_profiles.provider_has_key(provider):
            return True
    except Exception:
        pass
    try:
        from app.config import settings
        return bool((getattr(settings, f"{provider}_api_key", "") or "").strip())
    except Exception:
        return False


def _config_entries():
    """Registry entries provable from the configuration this install already
    holds, plus the dedupe key of the currently configured backend.
    Returns (entries, active_key)."""
    from app.config import settings
    from app.services.llm import LLMService
    svc = LLMService()
    entries: List[Dict[str, Any]] = []
    active_key = None

    provider = settings.llm_provider or "underkeel"
    model = settings.llm_model or ""

    # The local Underkeel serve is always a saved local host once it is the
    # configured engine family: it is the backend most installs already run.
    uk_base = svc.get_underkeel_native_base()
    uk_entry = _new_entry(display_name="Underkeel on this Mac", kind="local_engine",
                          engine="underkeel", address_candidates=[uk_base])
    entries.append(uk_entry)
    if provider == "underkeel":
        active_key = _dedupe_key(uk_entry)

    # The currently configured backend, when it is not the Underkeel serve.
    if provider in LOCAL_PROVIDERS and provider != "underkeel":
        ep = svc._build_endpoint(provider, model or None)
        entry = _new_entry(display_name=PROVIDER_NAMES.get(provider, provider),
                           kind="local_engine", engine=provider,
                           address_candidates=[_root_of(ep.get("base_url") or "")])
        entries.append(entry)
        active_key = _dedupe_key(entry)
    elif provider in CLOUD_PROVIDERS:
        entry = _new_entry(display_name=PROVIDER_NAMES.get(provider, provider),
                           kind="cloud", engine=provider, address_candidates=[],
                           credential_ref=_cloud_credential_ref(provider),
                           models=[model] if model else [])
        entries.append(entry)
        active_key = _dedupe_key(entry)

    # Every cloud provider already configured with a key imports as a cloud
    # entry with its existing credential reference.
    try:
        from app.services import key_profiles
        key_providers = key_profiles.KEY_PROVIDERS
    except Exception:
        key_providers = ()
    for p in key_providers:
        if not _provider_has_key(p):
            continue
        models: List[str] = []
        try:
            from app.services import key_profiles
            profile = key_profiles.active_profile(p)
            pid = profile.get("id") if isinstance(profile, dict) else None
            if pid:
                models = key_profiles.models_for(p, pid) or []
        except Exception:
            models = []
        if p == provider and model and model not in models:
            models = [model] + models
        entry = _new_entry(display_name=PROVIDER_NAMES.get(p, p), kind="cloud",
                           engine=p, address_candidates=[],
                           credential_ref=_cloud_credential_ref(p), models=models)
        entries.append(entry)
        if p == provider and active_key is None:
            active_key = _dedupe_key(entry)
    # Every other key provider imports too, key or not, so the Hosts list
    # shows the whole cloud shelf: a provider without a key is listed with
    # that state plain on its row instead of staying invisible until a key
    # exists. Its credential reference stays empty until a key is saved.
    for p in key_providers:
        if _provider_has_key(p):
            continue
        entry = _new_entry(display_name=PROVIDER_NAMES.get(p, p), kind="cloud",
                           engine=p, address_candidates=[],
                           credential_ref=None, models=[])
        entries.append(entry)
    return entries, active_key


def _merge_import(registry: Dict[str, Any]) -> bool:
    """Adds entries for backends the configuration proves and the registry
    lacks. Existing entries are never modified, so renames and pairings
    survive. Returns True when the registry changed."""
    try:
        entries, active_key = _config_entries()
    except Exception:
        return False
    have = {_dedupe_key(e) for e in registry.get("hosts", [])}
    changed = False
    for entry in entries:
        key = _dedupe_key(entry)
        if key in have:
            if key == active_key and not registry.get("active_host_id"):
                match = next(e for e in registry["hosts"] if _dedupe_key(e) == key)
                registry["active_host_id"] = match["host_id"]
                changed = True
            continue
        registry.setdefault("hosts", []).append(entry)
        have.add(key)
        changed = True
        if key == active_key and not registry.get("active_host_id"):
            registry["active_host_id"] = entry["host_id"]
    if not registry.get("active_host_id") and registry.get("hosts"):
        # A registry with no identifiable configured backend still needs an
        # honest active marker: the first local engine is the install default.
        registry["active_host_id"] = registry["hosts"][0]["host_id"]
        changed = True
    return changed


def _save(registry: Dict[str, Any]) -> None:
    path = hosts_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(registry, indent=2, ensure_ascii=False), encoding="utf-8")
    tmp.replace(path)


def load_registry() -> Dict[str, Any]:
    """Loads the registry, running the first-run import when the file is
    missing and the conservative merge on later loads."""
    with _lock:
        path = hosts_path()
        registry: Optional[Dict[str, Any]] = None
        if path.exists():
            try:
                registry = json.loads(path.read_text(encoding="utf-8"))
            except Exception:
                registry = None
        if not isinstance(registry, dict) or not isinstance(registry.get("hosts"), list):
            registry = {"hosts": [], "active_host_id": None}
            _merge_import(registry)
            _save(registry)
            return registry
        if _merge_import(registry):
            _save(registry)
        return registry


def _find(registry: Dict[str, Any], host_id: str) -> Optional[Dict[str, Any]]:
    return next((e for e in registry.get("hosts", []) if e.get("host_id") == host_id), None)


async def _fetch_status(entry: Dict[str, Any], timeout: float = 2.0) -> Optional[Dict[str, Any]]:
    """One status read against the entry's address candidates, in order.
    Returns the parsed live state, or None when no candidate answers."""
    import httpx
    for candidate in entry.get("address_candidates") or ():
        base = (candidate or "").rstrip("/")
        if not base:
            continue
        try:
            async with httpx.AsyncClient(timeout=timeout) as client:
                res = await client.get(f"{base}/api/status")
            if res.status_code != 200:
                continue
            st = res.json()
            if not isinstance(st, dict):
                continue
            loaded = st.get("loaded_model") or st.get("model")
            quant = st.get("quant") or st.get("model_quant")
            kv_pos, max_ctx = st.get("kv_pos"), st.get("max_ctx")
            context = None
            if kv_pos is not None and max_ctx:
                context = {"kv_pos": kv_pos, "max_ctx": max_ctx,
                           "pct": round(100.0 * kv_pos / max_ctx, 1)}
            engine = st.get("engine") or entry.get("engine")
            version = st.get("version")
            return {
                "reachable": True,
                "address": base,
                "engine": engine,
                "engine_version": f"{engine} {version}".strip() if version else engine,
                "loaded_model": loaded,
                "model_quant": quant,
                "busy": bool(st.get("busy")) if st.get("busy") is not None else None,
                "context": context,
                "execution_path": st.get("execution_path"),
            }
        except Exception:
            continue
    return None


async def list_hosts_with_state() -> Dict[str, Any]:
    """The Hosts view payload: every saved host with live state merged in.
    Unreachable hosts stay listed with their last seen data, labeled as
    such. Cloud entries carry no reachability state."""
    from app.services import telemetry
    registry = load_registry()
    out: List[Dict[str, Any]] = []
    dirty = False
    for entry in registry.get("hosts", []):
        row = dict(entry)
        row["active"] = entry.get("host_id") == registry.get("active_host_id")
        provider_key = entry.get("engine")
        speed = telemetry.median_decode_tps(provider=provider_key)
        row["recent_speed_tps"] = speed
        if entry.get("kind") == "cloud":
            row["reachable"] = None
            row["kind_label"] = "Cloud API"
            row["has_key"] = _provider_has_key(entry.get("engine") or "")
            out.append(row)
            continue
        row["kind_label"] = "Local device"
        live = await _fetch_status(entry)
        if live is None:
            row["reachable"] = False
            row["live"] = None
            out.append(row)
            continue
        row["reachable"] = True
        row["live"] = live
        # A successful read refreshes the saved entry (spec section 3.1).
        entry["last_seen_at"] = _now_iso()
        if live.get("engine"):
            entry["engine"] = live["engine"]
        if live.get("loaded_model"):
            entry["last_model"] = live["loaded_model"]
            entry["last_model_quant"] = live.get("model_quant")
        row["engine"] = entry["engine"]
        row["last_seen_at"] = entry["last_seen_at"]
        row["last_model"] = entry["last_model"]
        row["last_model_quant"] = entry.get("last_model_quant")
        dirty = True
        out.append(row)
    if dirty:
        with _lock:
            _save(registry)
    return {"hosts": out, "active_host_id": registry.get("active_host_id")}


async def set_active(host_id: str) -> Dict[str, Any]:
    """Makes a saved host the active backend for new chats, through the same
    persistence the endpoint resolution reads (config.save_model_choice).
    An unreachable local host fails clearly and changes nothing."""
    from app.config import save_model_choice, settings
    from app.services.llm import LLMService
    registry = load_registry()
    entry = _find(registry, host_id)
    if entry is None:
        return {"ok": False, "error": "That host is not in your saved hosts."}
    name = entry.get("display_name") or entry.get("engine") or "That host"
    kind = entry.get("kind")

    if kind == "cloud":
        provider = entry.get("engine") or ""
        if provider not in CLOUD_PROVIDERS:
            return {"ok": False, "error": f"{name} is not a cloud provider Xod knows how to call."}
        if not _provider_has_key(provider):
            return {"ok": False,
                    "error": f"No API key saved for {name}. Add one under "
                             "Settings, Keys and providers, then switch."}
        models = entry.get("models") or []
        model = models[0] if models else (settings.llm_model if settings.llm_provider == provider else "")
        if not model:
            ep = LLMService()._build_endpoint(provider)
            model = ep.get("model") or ""
        base_url = ""
        if provider == "custom":
            addrs = entry.get("address_candidates") or []
            base_url = (addrs[0] if addrs else "") or (settings.llm_base_url or "")
        save_model_choice(provider, model, base_url, chosen_by="hosts")
        registry["active_host_id"] = host_id
        with _lock:
            _save(registry)
        return {"ok": True, "active_host_id": host_id, "provider": provider, "model": model}

    if kind == "local_engine":
        provider = entry.get("engine") or ""
        if provider not in LOCAL_PROVIDERS:
            return {"ok": False, "error": f"{name} uses an engine Xod cannot route to yet ({provider})."}
        live = await _fetch_status(entry)
        if live is None:
            return {"ok": False,
                    "error": f"{name} could not be reached, so nothing was switched. "
                             "Check that it is running, then try again."}
        candidate = live.get("address") or (entry.get("address_candidates") or [""])[0]
        ep = LLMService()._build_endpoint(provider, live.get("loaded_model") or entry.get("last_model"))
        ep_path = urlparse(ep.get("base_url") or "").path.rstrip("/")
        base_url = candidate.rstrip("/") + ep_path if ep_path else candidate.rstrip("/")
        model = live.get("loaded_model") or entry.get("last_model") or ep.get("model") or settings.llm_model
        save_model_choice(provider, model, base_url, chosen_by="hosts")
        entry["last_seen_at"] = _now_iso()
        if live.get("loaded_model"):
            entry["last_model"] = live["loaded_model"]
            entry["last_model_quant"] = live.get("model_quant")
        registry["active_host_id"] = host_id
        with _lock:
            _save(registry)
        return {"ok": True, "active_host_id": host_id, "provider": provider, "model": model}

    return {"ok": False, "error": f"{name} is a kind of host slice 1 cannot switch to yet."}
