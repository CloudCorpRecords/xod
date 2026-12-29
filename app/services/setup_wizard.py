"""
First-run setup: checks the Mac, finds an AI model Xod can use, and gets one if there isn't any.

Order of preference shown to the user:
  1. An API key you already saved (a cloud model: nothing to download, no local model running)
  2. A model already running in Underkeel, LM Studio or Ollama (nothing to download)
  3. Xod's built-in engine with the model recommended for this Mac's memory (one download)
A cloud key can be added any time in Settings; while Xod still picks the model itself, a saved key wins (prefer_key()).
"""
import asyncio
import json
import os
import platform
import re
import shutil
from typing import Any, Dict, List

import httpx

from app.paths import DATA_DIR

SETUP_KEY = "setup_complete"


def _mac() -> Dict[str, Any]:
    from app.services.local_engine import is_apple_silicon, total_ram_gb
    ram = total_ram_gb()
    free = shutil.disk_usage(DATA_DIR).free / 1024 ** 3
    apple = is_apple_silicon()
    issues: List[str] = []
    windows = platform.system() == "Windows"
    if windows:
        issues.append("On this PC Xod runs local models with Ollama (Xod can install it below) or LM Studio, or uses a cloud "
                      "model. On-device images, video and voice need a Mac with Apple silicon for now.")
    elif not apple:
        issues.append("On-device images, video, voice and the built-in model need a Mac with Apple silicon (M1 or newer).")
    if ram < 8:
        issues.append("Less than 8 GB of memory: use a cloud model, local models won't fit.")
    if free < 10:
        issues.append(f"Only {free:.0f} GB of disk space free; models need 3–16 GB.")
    os_name = f"macOS {platform.mac_ver()[0]}" if platform.mac_ver()[0] else f"{platform.system()} {platform.release()}".strip()
    return {"apple_silicon": apple, "windows": windows, "ram_gb": ram, "disk_free_gb": round(free, 1),
            "macos": platform.mac_ver()[0] or platform.system(), "os": os_name, "issues": issues}


async def _ollama() -> Dict[str, Any]:
    try:
        async with await asyncio.to_thread(httpx.AsyncClient, timeout=1.5) as c:
            r = await c.get("http://localhost:11434/api/tags")
        from app.services.ollama_context import is_variant
        models = [m["name"] for m in r.json().get("models", []) if not is_variant(m["name"])]   # not Xod's own long-context copies
        return {"online": True, "models": models}
    except Exception:
        return {"online": False, "models": []}


async def _lm_studio() -> Dict[str, Any]:
    try:
        from app.services.llm import llm_service
        s = await llm_service.get_lmstudio_status()
        if not s or s.get("online") is False or "models" not in s:
            return {"online": False, "models": [], "loaded": None}
        chat_models = [m for m in s.get("models", []) if m.get("type") != "embedding" and "embed" not in (m.get("key") or "")]
        chat = [m["key"] for m in chat_models]
        loaded = (s.get("loaded_model") or {}).get("key")
        sizes = {m["key"]: m.get("size_gb") for m in chat_models}
        return {"online": True, "models": chat, "loaded": loaded, "sizes": sizes}
    except Exception:
        return {"online": False, "models": [], "loaded": None}


async def _underkeel() -> Dict[str, Any]:
    try:
        from app.services.llm import llm_service
        s = await llm_service.get_underkeel_status()
        if not s or not s.get("online"):
            return {"online": False, "models": [], "loaded": None}
        chat = [m["key"] for m in s.get("models", [])]
        loaded = (s.get("loaded_model") or {}).get("key")
        sizes = {m["key"]: m.get("size_gb") for m in s.get("models", [])}
        quants = {m["key"]: m.get("quant") for m in s.get("models", []) if m.get("quant")}
        return {"online": True, "models": chat, "loaded": loaded, "sizes": sizes,
                "quants": quants, "execution_path": s.get("execution_path") or None}
    except Exception:
        return {"online": False, "models": [], "loaded": None}


def is_complete() -> bool:
    from app.services.storage import get_setting
    return get_setting(SETUP_KEY, "") == "1"


def _has_chats() -> bool:
    try:
        from app.services.storage import list_sessions
        return bool(list_sessions())
    except Exception:
        return False


async def status() -> Dict[str, Any]:
    import asyncio

    from app.config import settings
    from app.services.local_engine import CATALOG, is_downloaded, recommend, download_status
    mac = _mac()
    rec = recommend(mac["ram_gb"])
    # The built-in engine is MLX: Apple silicon only, so other computers don't see it.
    builtin = [{**m, "downloaded": is_downloaded(m["repo"]), "recommended": m["id"] == rec["id"],
                "fits": m["min_ram_gb"] <= mac["ram_gb"], "download": download_status(m["repo"])} for m in CATALOG] if mac["apple_silicon"] else []
    lm, ol, uk = await _lm_studio(), await _ollama(), await _underkeel()
    # saved_keys() can trigger a secrets heal (key store reads, up to the
    # keyring timeout); keep that off the event loop.
    cloud = await asyncio.to_thread(saved_keys)
    return {
        "complete": is_complete(),
        "show_on_start": not is_complete() and not _has_chats(),
        "mac": mac,
        "current": {"provider": settings.llm_provider, "model": settings.llm_model},
        "brain": await brain_state(),
        "underkeel": uk, "lm_studio": lm, "ollama": ol,
        "builtin": builtin, "recommended": rec["repo"],
        "cloud_keys": cloud,
        "cloud": [key_choice(p) for p in cloud],
    }


KEY_ORDER = ("anthropic", "openai", "gemini", "openrouter", "groq", "fireworks")


def saved_keys() -> List[str]:
    """Cloud providers with an API key saved, best first."""
    from app.config import maybe_heal_secrets, settings
    maybe_heal_secrets()   # a snapshot built during a key store outage heals itself before it is read
    from app.services.llm import llm_service
    return [p for p in KEY_ORDER if llm_service._tier_key_ready(p)]


def key_choice(provider: str) -> Dict[str, str]:
    from app.services.llm import PROVIDER_NAMES
    from app.services.model_hub import CLOUD_DEFAULTS
    model = CLOUD_DEFAULTS[provider]
    return {"provider": provider, "model": model, "label": f"{PROVIDER_NAMES.get(provider, provider)}: {model.split('/')[-1]}"}


def _pick_block_note(engine: str, model: str):
    """Why the pick isn't loaded, when the memory budget already refused the
    load: the refusal sits in the budget queue with its reasons. Without this
    the brain line advises "pick it again to load it" — and picking it again
    is refused again, forever. Returns the honest note, or None.

    A refusal the gate wrote since 1.1.84 is never a bare "waiting for
    memory": the note names the residents the refusal counted and the
    unloads that would make the pick fit. "Waiting for memory" is said only
    when a load is genuinely in flight, and the note names that load.
    Queue rows written before then carry none of this and keep the old
    sentence."""
    try:
        from app.services import model_budget
        for row in model_budget.budget_status().get("queue", []):
            if row.get("engine") == engine and (row.get("model") or "").lower() == model.lower():
                reasons = row.get("reasons") or []
                # All of the refusal's reasons, not just the first: different
                # surfaces were showing different single reasons (one the
                # cap, another the floor) and read as two contradictory rules.
                why = "; ".join(reasons) if reasons else "the memory budget refused it"
                note = f"Xod tried to load {model} and its memory budget refused: {why}."
                if "residents" not in row:
                    return note + " The load is queued as waiting for memory."
                residents = row.get("residents") or []
                if residents:
                    note += f" Holding memory: {model_budget.format_residents(residents)}."
                unloads = row.get("suggested_unloads") or []
                if unloads:
                    note += (f" Unloading {model_budget.format_residents(unloads)} "
                             f"would make room for it — free that memory, then pick "
                             f"{model} again to load it.")
                elif row.get("transient"):
                    blockers = row.get("blocked_by") or []
                    who = (f"{blockers[0]['model']} is still loading"
                           if blockers else "Another load is still in progress")
                    note += f" {who}; the load is queued as waiting for memory."
                elif residents:
                    note += (" Even unloading all of it would not make it fit on "
                             "this computer, so it is not waiting on memory that "
                             "will free itself.")
                else:
                    note += (" It does not fit on this computer even with nothing "
                             "else loaded, so it is not waiting on memory that "
                             "will free itself.")
                return note
    except Exception:
        pass
    return None


async def brain_state() -> Dict[str, Any]:
    """brain_state plus the device the inference runs on: serving identity
    is device + engine + model, so the headline names all three (e.g.
    "Underkeel · phi4:mini · on this computer", "Local · model · on
    Razer"). The device comes from the provider and, for an added server,
    from the source record that matches the brain's address — never
    guessed."""
    base = await _brain_state()
    if base.get("state") in ("ready", "not_loaded") and base.get("headline"):
        device = await _brain_device(base.get("provider") or "")
        if device:
            base["device"] = device
            base["headline"] = f"{base['headline']} · {device}"
    return base


async def _brain_device(provider: str) -> str:
    from app.config import settings
    from app.services.llm import CLOUD_PROVIDERS
    if provider in ("underkeel", "lm_studio", "ollama", "xod"):
        return "on this computer"
    if provider in CLOUD_PROVIDERS:
        return "online"
    if provider in ("local", "custom"):
        try:
            from app.services import model_sources
            for s in await model_sources.discover():
                if s.get("base_url") == (settings.llm_base_url or ""):
                    if s.get("where") == "your network":
                        return f"on {s.get('name') or 'your network'}"
                    if s.get("where") == "this computer":
                        return "on this computer"
                    return "online"
        except Exception:
            pass
        return "on your network" if provider == "local" else "online"
    return ""


async def _brain_state() -> Dict[str, Any]:
    """The one answer to "which model answers chats, and is it ready?" — computed
    once, here, and rendered identically by the header, Settings and the AI
    models page. Before this, each surface worked it out from a different
    provider's status and they disagreed: the header took LM Studio's word for
    an Underkeel brain and said "AI offline" while a model was picked and
    another was loaded. Fields: the pick (provider, model), what the provider
    actually holds (loaded_model), what answers chats (answering_model), and a
    state — ready, not_loaded, offline, no_key, none — with a plain headline
    and, when it isn't ready, the problem in plain words."""
    from app.config import settings
    from app.services.llm import CLOUD_PROVIDERS, PROVIDER_NAMES, llm_service
    provider = settings.llm_provider or ""
    model = settings.llm_model or ""
    label = PROVIDER_NAMES.get(provider, provider or "No model")
    base: Dict[str, Any] = {"provider": provider, "provider_label": label, "model": model,
                            "loaded_model": None, "answering_model": model, "online": False,
                            "execution_path": None,
                            "state": "none", "headline": "No model picked", "problem": None}
    if not provider or not model:
        return base
    try:
        if provider in CLOUD_PROVIDERS:
            ready = llm_service._tier_key_ready(provider)
            base["online"] = True
            base["state"] = "ready" if ready else "no_key"
            base["headline"] = (f"{label} · {model.split('/')[-1]}" if ready
                                else f"{label} key missing")
            base["problem"] = None if ready else f"Add your {label} API key in Settings → Keys & providers."
            return base
        if provider == "underkeel":
            st = await llm_service.get_underkeel_status(with_models=False)
            loaded = (st.get("loaded_model") or {}).get("key")
            base["loaded_model"] = loaded
            # The Keel label, truthfully: only the serving server's own live
            # /api/status names the loaded model's execution path, and the
            # segment appears only when it says "keel" — never guessed from
            # the model, the engine, or a stale record.
            exec_path = st.get("execution_path") if loaded else None
            base["execution_path"] = exec_path
            keel = " · Keel" if exec_path == "keel" else ""
            if not st.get("online"):
                base["state"] = "offline"
                base["headline"] = "Underkeel is off"
                base["problem"] = "Underkeel isn't running on this computer."
                return base
            base["online"] = True
            if loaded and loaded.lower() == model.lower():
                base["state"] = "ready"
                base["headline"] = f"Underkeel{keel} · {model}"
            elif loaded:
                base["state"] = "not_loaded"
                base["answering_model"] = loaded
                base["headline"] = f"Underkeel{keel} · {loaded} loaded"
                note = _pick_block_note("underkeel", model)
                base["problem"] = (f"Your pick is {model}, but Underkeel has {loaded} loaded — "
                                   f"chats are answered by {loaded}. "
                                   + (note or f"Pick {model} again to load it."))
            else:
                base["state"] = "not_loaded"
                base["answering_model"] = None
                base["headline"] = "Underkeel · nothing loaded"
                note = _pick_block_note("underkeel", model)
                base["problem"] = (f"{model} is your pick, but Underkeel has no model loaded. "
                                   + (note or "Pick it to load it."))
            return base
        if provider == "lm_studio":
            st = await llm_service.get_lmstudio_status()
            loaded = (st.get("loaded_model") or {}).get("key")
            base["loaded_model"] = loaded
            base["online"] = bool(st.get("online"))
            if not base["online"]:
                base["state"] = "offline"
                base["headline"] = "LM Studio is off"
                base["problem"] = "LM Studio isn't running on this computer."
            elif loaded and loaded.lower() == model.lower():
                base["state"] = "ready"
                base["headline"] = f"LM Studio · {model}"
            elif loaded:
                base["state"] = "not_loaded"
                base["answering_model"] = loaded
                base["headline"] = f"LM Studio · {loaded} loaded"
                base["problem"] = f"Your pick is {model}, but LM Studio has {loaded} loaded."
            else:
                base["state"] = "not_loaded"
                base["answering_model"] = None
                base["headline"] = "LM Studio · nothing loaded"
                base["problem"] = f"{model} is your pick, but LM Studio has no model loaded."
            return base
        if provider == "ollama":
            ol = await _ollama()
            base["online"] = bool(ol.get("online"))
            if not base["online"]:
                base["state"] = "offline"
                base["headline"] = "Ollama is off"
                base["problem"] = "Ollama isn't running on this computer."
            elif model in ol.get("models", []):
                base["state"] = "ready"
                base["headline"] = f"Ollama · {model}"
            else:
                base["state"] = "not_loaded"
                base["headline"] = f"Ollama · {model} not downloaded"
                base["problem"] = f"{model} isn't in Ollama's library on this computer."
            return base
        if provider == "xod":
            from app.services.local_engine import is_downloaded
            base["online"] = True
            if is_downloaded(model):
                base["state"] = "ready"
                base["headline"] = f"Built-in · {model.split('/')[-1]}"
            else:
                base["state"] = "not_loaded"
                base["headline"] = "Built-in model not downloaded"
                base["problem"] = "The built-in model isn't downloaded yet (Settings → AI models)."
            return base
        # local / custom servers: the same probe the header route uses.
        from app.services.autoconnect import local_status
        a = await local_status(settings.llm_base_url, model)
        base["online"] = bool(a.get("ready"))
        base["state"] = "ready" if a.get("ready") else "offline"
        base["headline"] = f"{label} · {model}" if a.get("ready") else (a.get("problem") or f"{label} isn't answering")
        base["problem"] = a.get("problem")
        return base
    except Exception:
        return base


def prefer_key(respect_saved: bool = False) -> Dict[str, Any]:
    """With an API key saved, use it instead of a local model, as long as the model is still Xod's own pick (a new
    install, or one autoconnect chose) and you haven't set local-first routing (cloud only for hard steps). A model
    you picked yourself is never changed.

    respect_saved is the boot/autoconnect pass: there, a provider SAVED in settings always wins, whoever
    saved it. Keys that merely ARRIVE on a device (through the family vault, say) must never re-default a
    member's saved provider at boot — the 0.9.23 ship watched exactly that promote a member's saved
    lm_studio/bonsai to the openai/gpt-4o cloud default, LM Studio base_url and all. Only a device with no
    saved provider at all may still default to the key on this pass."""
    from app.config import settings
    from app.services.llm import CLOUD_PROVIDERS
    from app.services.storage import get_setting
    from app.services import llm_routing
    keys = saved_keys()
    if not keys or settings.llm_provider in CLOUD_PROVIDERS:
        return {"switched": False}
    never_chosen = not get_setting("llm_provider", "")
    own_pick = never_chosen if respect_saved else (never_chosen or chosen_by() == "auto")
    if not own_pick or llm_routing.settings()["mode"] != "off":
        return {"switched": False}
    c = key_choice(keys[0])
    res = choose(c["provider"], c["model"], how="auto")
    return {"switched": bool(res.get("success")), **c}


def validate_choice(provider: str, model: str, base_url: str = "", how: str = "you") -> Dict[str, Any]:
    """Normalize and validate a choice without writing settings or credentials."""
    from urllib.parse import urlsplit
    from app.services.model_hub import CLOUD_ENDPOINTS, cloud_base_url
    provider, model, base_url = provider.strip(), model.strip(), (base_url or "").strip()
    allowed = {"underkeel", "xod", "lm_studio", "ollama", "local", "custom", "anthropic", "openai", "gemini", "groq", "openrouter", "fireworks"}
    if provider not in allowed:
        return {"success": False, "error": f"Unknown provider {provider}"}
    if not model or len(model) > 512 or any(ord(c) < 32 for c in model):
        return {"success": False, "error": "Enter a model name or pick a downloaded built-in model."}
    # Cloud-first policy (services/inference_policy.py, R11): an AUTOMATIC pick
    # may never land on a local provider while local inference is off — that
    # is exactly the fresh-install hunting this policy exists to stop. A
    # person's own pick (how="you") is the explicit opt-in and is recorded as
    # such after the switch succeeds (below).
    from app.services import inference_policy
    from app.config import settings
    if how == "auto" and settings.inference_paused:
        return {"success": False, "error": "Automatic selection is paused."}
    if how == "auto" and provider in inference_policy.LOCAL_PROVIDERS and not inference_policy.allowed():
        return {"success": False, "error": "Local inference is off; Xod won't pick a model on this "
                                           "computer by itself. Add a cloud API key, or turn on "
                                           "\"Allow local inference\" in Settings → AI model."}
    if provider == "xod":
        # Before anything else: the built-in engine is Apple-silicon-only.
        from app.services.local_engine import INTEL_MESSAGE, is_apple_silicon
        if not is_apple_silicon():
            return {"success": False, "error": INTEL_MESSAGE}
    from app.services.local_engine import catalog_entry, is_downloaded
    if provider in CLOUD_ENDPOINTS:
        base_url = cloud_base_url(provider, base_url)
    elif provider == "xod":
        base_url = ""  # the engine owns its runtime port
    else:
        if not base_url:
            if provider == "ollama":
                from app.services.ollama_hub import root
                base_url = f"{root()}/v1"
            elif provider == "underkeel":
                base_url = "http://127.0.0.1:11435/v1"
            else:
                base_url = "http://localhost:1234/v1" if provider == "lm_studio" else "http://localhost:8080/v1"
        try:
            address = urlsplit(base_url)
            if (address.scheme not in ("http", "https") or not address.hostname
                    or address.username or address.password or address.query or address.fragment):
                raise ValueError("Invalid endpoint")
            address.port  # validate malformed ports, too
        except ValueError:
            return {"success": False, "error": "Use an http(s) endpoint without embedded credentials, query parameters or fragments."}
        base_url = base_url.rstrip("/")
    # Checked before anything is saved (a refused address used to leave the provider switched anyway).
    from app.services import model_sources
    if provider == "local" and not (address.hostname in ("localhost", "127.0.0.1", "::1") or model_sources.is_mine(base_url)):
        return {"success": False, "error": "A local server's address must be on this computer, or one you added under Model servers."}
    if provider == "custom" and not model_sources.is_mine(base_url):
        return {"success": False, "error": "Add that server under Model servers first."}
    if provider == "xod":
        if not catalog_entry(model):
            return {"success": False, "error": "Pick one of the built-in models."}
        if not is_downloaded(model):
            return {"success": False, "error": "That model isn't downloaded yet."}
    if how == "auto":
        # An automatic pick — autoconnect's boot pass, prefer_key, any boot-path
        # caller — may fill a choice nobody has saved yet, and may revise Xod's
        # OWN pick (chosen_by "auto": the designed self-healing). It must never
        # persist over a provider the person saved (chosen_by "you"), whatever
        # the caller believed about the saved state: the 0.9.24 ship's relaunch
        # rewrote a member's saved lm_studio/bonsai to a cloud default through
        # a boot-path caller whose own guard did not cover it. The guard lives
        # here, at the only write path, so no caller's mis-read can reopen it.
        from app.services.storage import get_setting
        if get_setting("llm_provider", "") and chosen_by() != "auto":
            return {"success": False, "error": "The model on this computer was picked by its owner; Xod won't replace it on its own."}
    return {"success": True, "provider": provider, "model": model, "base_url": base_url}


def choose(provider: str, model: str, base_url: str = "", how: str = "you") -> Dict[str, Any]:
    """The common install-level writer for Settings, setup, panels and remote picks."""
    from app.config import _model_lock
    with _model_lock:
        # The auto-pick guard and its write share the lock. A delayed automatic
        # pick cannot validate before, then overwrite after a person's choice.
        return _save_choice(provider, model, base_url, how)


def _save_choice(provider: str, model: str, base_url: str, how: str) -> Dict[str, Any]:
    result = validate_choice(provider, model, base_url, how)
    if not result["success"]:
        return result
    provider, model, base_url = (result[k] for k in ("provider", "model", "base_url"))
    from app.config import save_model_choice
    save_model_choice(provider, model, base_url, how)
    if provider == "underkeel":
        from app.services import underkeel_engine
        underkeel_engine.set_user_off(False)   # picking it again is what turns it back on
    from app.services import inference_policy
    if how == "you" and provider in inference_policy.LOCAL_PROVIDERS:
        # Picking a local model yourself IS the opt-in (R11): record it, so
        # the setting the person sees matches the behavior they chose.
        inference_policy.set_allowed(True, source="user_model_choice")
    from app.services.local_servers import after_switch
    after_switch(provider)        # not the built-in engine any more: free its memory now
    if how == "you" and provider in ENGINE_ORDER:
        _record_engine_pref(provider, model)
    return result


def configuration() -> Dict[str, Any]:
    """Public configuration metadata. Whitelist fields; endpoint info contains a key."""
    from app.services.llm import llm_service
    from app.services.model_hub import CLOUD_DEFAULTS, CLOUD_ENDPOINTS
    from app.services.local_engine import is_apple_silicon, INTEL_MESSAGE
    endpoint = llm_service.get_endpoint_info()
    defaults = {p: {"model": m, "base_url": CLOUD_ENDPOINTS[p]} for p, m in CLOUD_DEFAULTS.items()}
    defaults.update({
        "lm_studio": {"model": "google/gemma-4-12b-qat", "base_url": "http://localhost:1234/v1"},
        "ollama": {"model": "llama3.1", "base_url": "http://localhost:11434/v1"},
        "local": {"model": "", "base_url": "http://localhost:8080/v1"},
        "custom": {"model": "", "base_url": ""},
        "xod": {"model": "", "base_url": ""},
    })
    return {"current": {k: endpoint[k] for k in ("provider", "model", "base_url")},
            "defaults": defaults, "mlx_supported": is_apple_silicon(),
            "mlx_unavailable": "" if is_apple_silicon() else INTEL_MESSAGE}


def _annotate_choice_states(choices: List[Dict[str, Any]], brain: Dict[str, Any], queued,
                            blocked=frozenset()) -> None:
    """One state vocabulary for the picker, from the same brain_state every
    headline renders: "answering" (this model answers chats now), "loaded"
    (resident in its engine, not answering), "pick" (chosen, not loaded),
    "waiting" (the pick, whose load the memory budget queued behind a load
    genuinely in flight), "blocked" (the pick, whose load the budget refused
    outright: it fits only once named memory is freed, and waiting will not
    change that). The switcher renders these words and no others — in
    particular it must never call a non-answering pick "in use"."""
    answering = (brain.get("answering_model") or "")
    for c in choices:
        state = None
        if (answering and c.get("provider") == brain.get("provider")
                and (c.get("model") or "").lower() == answering.lower()
                and brain.get("state") in ("ready", "not_loaded")):
            state = "answering"
        elif c.get("loaded"):
            state = "loaded"
        elif c.get("current"):
            key = (c.get("provider"), (c.get("model") or "").lower())
            state = "blocked" if key in blocked else ("waiting" if key in queued else "pick")
        c["state"] = state


ENGINE_ORDER = ("underkeel", "lm_studio", "ollama")
ENGINE_PREFS_KEY = "model_engine_prefs"
_QUANT_SUFFIXES = ("mxfp4", "nvfp4", "q4km", "q5km", "q3km", "q2k", "q3k", "q4k", "q5k",
                   "q6k", "q8", "q80", "fp16", "bf16", "f16", "int4", "int8", "qat")


def _engine_key(model: str) -> str:
    """The identity of a model across engines: the same weights wear
    different names per store (Underkeel's gpt-oss-20b-MXFP4 is LM Studio's
    gpt-oss-20b). Conservative on purpose: lowercase, drop the publisher
    prefix and separators, strip ONE trailing quant suffix — names that
    differ structurally (qwen3-moe:30b vs qwen3-30b-a3b) stay separate
    rather than being guessed into one model."""
    k = re.sub(r"[^a-z0-9]", "", (model or "").lower().split("/")[-1])
    for suf in _QUANT_SUFFIXES:
        if k.endswith(suf) and len(k) - len(suf) >= 4:
            return k[: -len(suf)]
    return k


def _engine_prefs() -> Dict[str, str]:
    from app.services.storage import get_setting
    try:
        prefs = json.loads(get_setting(ENGINE_PREFS_KEY, "") or "{}")
        return prefs if isinstance(prefs, dict) else {}
    except Exception:
        return {}


def _record_engine_pref(provider: str, model: str) -> None:
    """The per-model engine choice sticks: picking a model under one engine
    is remembered, so the picker preselects that engine for the model next
    time. Default when nothing is remembered: Underkeel first."""
    from app.services.storage import set_setting
    prefs = _engine_prefs()
    prefs[_engine_key(model)] = provider
    try:
        set_setting(ENGINE_PREFS_KEY, json.dumps(prefs))
    except Exception:
        pass


def _merge_engine_choices(choices: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """One picker row per model, not per store: when the same model exists
    under more than one local engine, the rows merge into one carrying an
    `engines` list (each engine's own key, loaded flag and state). The
    row's active engine is the current pick's engine when the model is
    picked, else the remembered preference, else Underkeel first — the
    standing default."""
    groups: Dict[str, List[Dict[str, Any]]] = {}
    for c in choices:
        if c.get("provider") in ENGINE_ORDER:
            groups.setdefault(_engine_key(c.get("model") or ""), []).append(c)
    # A merge is about ENGINES: two quant variants in the SAME store
    # (Qwen4 Q2_K and Q4_K_M, both Underkeel) are different downloads, not
    # engine choices — they keep their own rows. Only a key spanning more
    # than one provider merges, one engines entry per provider.
    multi = {k for k, v in groups.items() if len({m["provider"] for m in v}) > 1}
    if not multi:
        return choices
    prefs = _engine_prefs()
    out: List[Dict[str, Any]] = []
    done = set()
    for c in choices:
        k = _engine_key(c.get("model") or "") if c.get("provider") in ENGINE_ORDER else None
        if k not in multi:
            out.append(c)
            continue
        if k in done:
            continue
        done.add(k)
        members = sorted(groups[k], key=lambda m: ENGINE_ORDER.index(m["provider"]))
        active = next((m for m in members if m.get("current")), None)
        if active is None and prefs.get(k):
            active = next((m for m in members if m["provider"] == prefs[k]), None)
        active = active or members[0]
        row = dict(active)
        row["label"] = min((m["label"] for m in members), key=len)
        row["current"] = any(m.get("current") for m in members)
        engines, seen_providers = [], set()
        for m in members:
            if m["provider"] in seen_providers:
                continue
            seen_providers.add(m["provider"])
            engines.append({"provider": m["provider"], "model": m["model"], "engine": m["group"],
                            "loaded": bool(m.get("loaded")), "current": bool(m.get("current")),
                            "state": m.get("state"), "size_gb": m.get("size_gb"),
                            "execution_path": m.get("execution_path")})
        row["engines"] = engines
        out.append(row)
    return out


async def quick() -> Dict[str, Any]:
    """Everything the model switcher at the top of the page offers: online models with a saved key, models in
    Underkeel, Ollama and LM Studio when they're running, built-in models that are downloaded. Each says
    whether it's the one in use."""
    from app.config import settings
    from app.services import secret_store
    from app.services.llm import PROVIDER_NAMES
    from app.services.model_hub import CLOUD_DEFAULTS
    s = await status()
    cur_p, cur_m = settings.llm_provider, settings.llm_model
    out: List[Dict[str, Any]] = []

    def add(group: str, provider: str, model: str, label: str, **extra):
        # Every choice names its serving engine and the device it runs on:
        # a bare "Local" badge cannot say whether Underkeel, LM Studio or
        # a server in the next room would serve the model.
        if group == "In use":   # the fallback row for a pick no server offered
            engine_label = extra.pop("engine_label", None) or PROVIDER_NAMES.get(provider, provider)
            device_label = extra.pop("device_label", None) or (
                "on this computer" if provider in ("underkeel", "lm_studio", "ollama", "xod", "local")
                else "online")
            device_id = extra.pop("device_id", None) or (
                "this_computer" if provider in ("underkeel", "lm_studio", "ollama", "xod", "local")
                else "online")
        else:
            engine_label = extra.pop("engine_label", None) or (
                PROVIDER_NAMES.get(provider, provider) if group == "Online" else group)
            device_label = extra.pop("device_label", None) or (
                "online" if group == "Online" else "on this computer")
            device_id = extra.pop("device_id", None) or (
                "online" if group == "Online" else "this_computer")
        out.append({"group": group, "provider": provider, "model": model, "label": label,
                    "current": provider == cur_p and model == cur_m,
                    "engine_label": engine_label, "device_label": device_label,
                    "device_id": device_id,
                    "base_url": extra.pop("base_url", ""), **extra})

    for p in s["cloud_keys"]:
        m = CLOUD_DEFAULTS[p]
        offered = {m}
        if p == "fireworks":
            from app.services.llm import _fireworks_presets
            offered = set()
            for item in _fireworks_presets():
                name, _, terms = item["name"].partition(" · ")
                offered.add(item["id"])
                add("Online", p, item["id"], "Fireworks · " + name, rate_note=terms)
        else:
            add("Online", p, m, f"{PROVIDER_NAMES.get(p, p)} · {m.split('/')[-1]}")
        if p == cur_p and cur_m and cur_m not in offered:
            # The active model is not the provider default (an upgrader on
            # gpt-4o, a custom pick): it gets its own current row. Without
            # this it fell to the "In use" stand-in below and rendered as
            # missing / not available while it was working.
            add("Online", p, cur_m, f"{PROVIDER_NAMES.get(p, p)} · {str(cur_m).split('/')[-1]}")
    uk_sizes = s["underkeel"].get("sizes") or {}
    uk_quants = s["underkeel"].get("quants") or {}
    uk_exec_path = s["underkeel"].get("execution_path") or None
    for m in s["underkeel"]["models"]:
        is_loaded = m == s["underkeel"].get("loaded")
        # Truthful execution path: ONLY attach when the Underkeel server's live
        # /api/status actually reports it for the loaded model. Never guess "keel".
        add("Underkeel", "underkeel", m, m, loaded=is_loaded,
            size_gb=uk_sizes.get(m),
            quant=uk_quants.get(m),
            execution_path=(uk_exec_path if is_loaded else None),
            runtime_label=("Keel" if (is_loaded and uk_exec_path == "keel")
                           else ("CPU" if (is_loaded and uk_exec_path == "cpu") else "Underkeel")))
    for m in s["ollama"]["models"]:
        add("Ollama", "ollama", m, m, runtime_label="Ollama")
    for m in s["lm_studio"]["models"]:
        add("LM Studio", "lm_studio", m, m.split("/")[-1], loaded=m == s["lm_studio"].get("loaded"),
            runtime_label="LM Studio")
    for m in s["builtin"]:
        if m["downloaded"]:
            add("Built-in", "xod", m["repo"], m.get("label") or m["repo"].split("/")[-1],
                runtime_label="MLX")
    # Servers you added yourself (model_sources): another device on your
    # network that is actually up and serving joins the picker under its
    # own name, with its address — choosing one serves inference FROM
    # THAT DEVICE. One that isn't answering is NEVER offered as available
    # (it still shows in AI models with its state). Running purely local
    # on this computer is always an equally valid, clearly labeled choice.
    local_count = sum(1 for c in out if c.get("device_id") == "this_computer")
    serving_devices: List[Dict[str, Any]] = [{
        "id": "this_computer",
        "label": "This computer",
        "kind": "local",
        "detail": "Purely local",
        "online": True,
        "model_count": local_count,
        "active": False,
    }]
    try:
        from app.services import model_sources
        for src in await model_sources.discover():
            if not src.get("online"):
                continue
            valid_models = [m.get("id") or "" for m in src.get("models", []) if m.get("id")]
            if not valid_models:
                continue
            is_net = src.get("where") == "your network"
            dev_id = f"source:{src.get('source_id') or src['base_url']}" if is_net else "online"
            if is_net:
                serving_devices.append({
                    "id": dev_id,
                    "label": src["name"],
                    "kind": "network",
                    "detail": "On your network",
                    "base_url": src["base_url"],
                    "online": True,
                    "model_count": len(valid_models),
                    "active": False,
                })
            for mid in valid_models:
                add(src["name"], src["provider"], mid, mid,
                    base_url=src["base_url"], engine_label=src["name"],
                    device_id=dev_id,
                    device_label=(f"on {src['name']}" if is_net
                                  else (src.get("where") or "")),
                    current=(src["provider"] == cur_p and mid == cur_m
                             and src["base_url"] == (settings.llm_base_url or "")))
    except Exception:
        pass
    if not any(c["current"] for c in out):     # in use but not offered above (its key or server is missing): still shown
        add("In use", cur_p, cur_m, f"{PROVIDER_NAMES.get(cur_p, cur_p)} · {str(cur_m).split('/')[-1]}", missing=True)
    queued, blocked = set(), set()
    try:
        from app.services import model_budget
        for row in model_budget.budget_status().get("queue", []):
            key = (row.get("engine"), (row.get("model") or "").lower())
            # A queue row the gate wrote with its transient flag settled is
            # one of two kinds of wait: a load genuinely in flight (waiting)
            # or a standing refusal only freeing memory resolves (blocked).
            # Rows written before the flag existed keep the old reading.
            if "transient" in row and not row.get("transient"):
                blocked.add(key)
            else:
                queued.add(key)
    except Exception:
        pass
    _annotate_choice_states(out, s.get("brain") or {}, queued, blocked)
    out = _merge_engine_choices(out)
    # Recompute local model count after engine merging so the badge reflects visible rows.
    serving_devices[0]["model_count"] = sum(
        1 for c in out if c.get("device_id") == "this_computer" and not c.get("missing")
    )
    cur_choice = next((c for c in out if c.get("current")), None)
    known_dev_ids = {d["id"] for d in serving_devices}
    active_device = (
        cur_choice["device_id"]
        if cur_choice and cur_choice.get("device_id") in known_dev_ids
        else "this_computer"
    )
    for d in serving_devices:
        d["active"] = d["id"] == active_device
    return {"choices": out, "brain": s.get("brain"), "keys": secret_store.health(), "lm_studio_online": s["lm_studio"]["online"],
            "ollama_online": s["ollama"]["online"], "underkeel_online": s["underkeel"]["online"],
            "chosen_by": chosen_by(), "serving_devices": serving_devices, "active_device": active_device}


CHOSEN_BY_KEY = "model_chosen_by"


def chosen_by() -> str:
    """ "you" or "auto". Settings from before this existed count as the person's own."""
    from app.services.storage import get_setting
    return get_setting(CHOSEN_BY_KEY, "") or "you"


def complete() -> Dict[str, Any]:
    from app.services.storage import set_setting
    set_setting(SETUP_KEY, "1")
    return {"success": True}
