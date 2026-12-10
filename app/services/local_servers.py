"""
Which AI model servers are running on this computer, what they hold in memory, and whether Xod is using them.

Xod can answer with a cloud model (an API key) and never touch a local one. Then a local model left running is only
memory used for nothing, so the header says so (report()) and offers to stop it (stop()):
  builtin    Xod's own engine (services/local_engine.py): Xod started it, so Xod stops it. It also stops by itself
             when you switch to another model (after_switch()) and after IDLE_MINUTES with no requests (idle_loop());
             the next request that needs it starts it again.
  underkeel  The Underkeel server (services/underkeel_engine.py): adopted when it was already running, started
             by Xod when it wasn't. "Stop" turns it off: a server Xod started is stopped as a process; an
             adopted one's model is unloaded (the server itself keeps running — it isn't Xod's to kill).
             Turning it off is recorded (the "underkeel_off" setting): supervision leaves it off until
             Underkeel is picked again. A server Xod started also stops when you switch to another model
             (after_switch()); an adopted one is left alone, like LM Studio's and Ollama's.
  lm_studio  LM Studio's loaded models: "stop" unloads them (LM Studio itself keeps running).
  ollama     Ollama's loaded models: "stop" unloads them (keep_alive 0; Ollama itself keeps running).
Xod never unloads LM Studio's or Ollama's models by itself: other apps may be using them.
"""
import asyncio
import logging
import os
import time
from typing import Any, Dict, List, Optional

import httpx

logger = logging.getLogger("xod.local_servers")

PROBE_TIMEOUT = 0.8
IDLE_DEFAULT = 15            # minutes; the setting "engine_idle_minutes" (0 = never) or XOD_ENGINE_IDLE_MINUTES
CHECK_EVERY = 60
LOCAL_PROVIDERS = ("underkeel", "xod", "lm_studio", "ollama", "local")


def idle_minutes() -> int:
    from app.services.storage import get_setting
    raw = get_setting("engine_idle_minutes", "") or os.environ.get("XOD_ENGINE_IDLE_MINUTES", "")
    try:
        return max(0, int(raw)) if raw != "" else IDLE_DEFAULT
    except ValueError:
        return IDLE_DEFAULT


def _family_rss_gb(pid: int) -> Optional[float]:
    """Memory held by a process and its children (the engine may run under a launcher)."""
    try:
        import psutil
        p = psutil.Process(pid)
        total = sum(x.memory_info().rss for x in [p] + p.children(recursive=True) if x.is_running())
        return round(total / 1024 ** 3, 1)
    except Exception:
        return None


def _builtin(answering: str) -> Dict[str, Any]:
    from app.services.local_engine import local_engine, catalog_entry
    on = local_engine.running()
    repo = local_engine.repo or ""
    label = (catalog_entry(repo) or {}).get("label") or repo.split("/")[-1]
    used = local_engine.last_used
    return {"id": "builtin", "name": "Built-in engine", "running": on, "in_use": answering == "xod",
            "models": [{"id": repo, "label": label}] if on and repo else [],
            "memory_gb": _family_rss_gb(local_engine.proc.pid) if on and local_engine.proc else None,
            "idle_seconds": round(time.time() - used) if on and used else None, "can_stop": on}


async def _underkeel(c: httpx.AsyncClient, answering: str) -> Dict[str, Any]:
    from app.services.llm import llm_service
    from app.services import underkeel_engine
    eng = underkeel_engine.underkeel_engine
    out = {"id": "underkeel", "name": "Underkeel", "running": False, "in_use": answering == "underkeel", "models": [],
           "memory_gb": None, "can_stop": False}
    try:
        r = await c.get(f"{llm_service.get_underkeel_native_base()}/api/status")
        if r.status_code != 200:
            return out
        st = r.json()
        if st.get("engine") != "underkeel":
            return out                      # something else is on the port: not Underkeel
    except Exception:
        return out
    out["running"] = True
    out["can_stop"] = True                  # turning it off is always offered while it runs (see stop())
    loaded = st.get("loaded_model")
    if loaded:
        gb = (st.get("weight_bytes") or 0) / 1024 ** 3
        rss = eng.family_rss_gb()           # a server Xod started: the process family is the truer footprint
        out["models"] = [{"id": loaded, "label": loaded}]
        out["memory_gb"] = round(rss if rss is not None else gb, 1)
        used = eng.last_used
        out["idle_seconds"] = round(time.time() - used) if used else None
    return out


async def _lm_studio(c: httpx.AsyncClient, answering: str) -> Dict[str, Any]:
    from app.services.llm import llm_service
    out = {"id": "lm_studio", "name": "LM Studio", "running": False, "in_use": answering == "lm_studio", "models": [],
           "memory_gb": None, "can_stop": False}
    try:
        r = await c.get(f"{llm_service.get_lmstudio_native_base()}/api/v1/models")
        if r.status_code != 200:
            return out
        loaded = [m for m in r.json().get("models", []) if m.get("loaded_instances")]
    except Exception:
        return out
    out["running"] = True                    # the server answers; "models" says whether anything is loaded
    out["models"] = [{"id": m.get("key"), "label": m.get("display_name") or m.get("key"), "embedding": m.get("type") == "embedding",
                      "instances": [i.get("id") for i in m.get("loaded_instances") or []]} for m in loaded]
    gb = sum(m.get("size_bytes", 0) for m in loaded) / 1024 ** 3
    out["memory_gb"] = round(gb, 1) if loaded else 0
    out["can_stop"] = bool(loaded)
    return out


async def _ollama(c: httpx.AsyncClient, answering: str) -> Dict[str, Any]:
    from app.services.ollama_hub import root
    out = {"id": "ollama", "name": "Ollama", "running": False, "in_use": answering == "ollama", "models": [],
           "memory_gb": None, "can_stop": False}
    try:
        r = await c.get(f"{root()}/api/ps")
        if r.status_code != 200:
            return out
        loaded = r.json().get("models", []) or []
    except Exception:
        return out
    out["running"] = True
    out["models"] = [{"id": m.get("name"), "label": m.get("name"), "embedding": "embed" in (m.get("name") or "")} for m in loaded]
    out["memory_gb"] = round(sum(m.get("size", 0) for m in loaded) / 1024 ** 3, 1) if loaded else 0
    out["can_stop"] = bool(loaded)
    return out


def answering() -> Dict[str, Any]:
    """The model that answers chats right now."""
    from app.services.llm import llm_service, PROVIDER_NAMES, CLOUD_PROVIDERS
    info = llm_service.get_endpoint_info()
    p = info.get("provider") or ""
    online = p in CLOUD_PROVIDERS
    return {"provider": p, "name": PROVIDER_NAMES.get(p, p), "model": str(info.get("model") or "").split("/")[-1],
            "where": "online" if online else "this computer",
            "ready": info.get("api_key") not in ("", "missing", None) if online else None}


def _apply_brain(a: Dict[str, Any], brain: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    """The popover's "Chats are answered by" must name the model that actually
    answers — brain_state's answering model — not the configured pick. (The
    pick is what the endpoint config says; when a different model is loaded,
    the pick is not what answers.) The pick rides along as its own field so
    the panel can show it as a secondary line when it differs."""
    if not brain or brain.get("provider") != a.get("provider"):
        return a
    if brain.get("answering_model"):
        a["model"] = brain["answering_model"]
    a["pick"] = brain.get("model")
    a["brain_state"] = brain.get("state")
    a["problem"] = brain.get("problem")
    return a


async def report() -> Dict[str, Any]:
    """What answers chats, and every model server on this computer with what it holds in memory."""
    a = answering()
    try:
        from app.services import setup_wizard
        a = _apply_brain(a, await setup_wizard.brain_state())
    except Exception as e:
        logger.debug(f"brain overlay failed: {e}")
    async with httpx.AsyncClient(timeout=PROBE_TIMEOUT) as c:
        uk, lm, ol = await asyncio.gather(_underkeel(c, a["provider"]), _lm_studio(c, a["provider"]),
                                          _ollama(c, a["provider"]))
    servers = [_builtin(a["provider"]), lm, ol, uk]
    # Loaded but not what answers chats: memory a cloud (or other) model doesn't need. Small embedding models don't count.
    idle = [s for s in servers if s["can_stop"] and not s["in_use"] and any(not m.get("embedding") for m in s["models"])]
    # FIX C visibility: per-engine state, model and footprint against the budget
    # (services/model_budget.py). Defensive: the header must never break on it.
    budget = None
    try:
        from app.services import model_budget
        budget = model_budget.budget_status()
    except Exception as e:
        logger.debug(f"budget status failed: {e}")
    return {"answering": a, "servers": servers, "unused": [s["id"] for s in idle],
            "unused_gb": round(sum(s["memory_gb"] or 0 for s in idle), 1), "idle_minutes": idle_minutes(),
            "budget": budget}


async def stop(server: str, reason: str = "user_stop") -> Dict[str, Any]:
    """Frees what a server holds: stops the built-in engine, or unloads LM Studio's / Ollama's models.
    Every unload is recorded in the FIX C ledger (services/model_budget.py) under `reason`."""
    from app.services import model_budget
    if server == "builtin":
        from app.services.local_engine import local_engine
        was = local_engine.running()
        repo = local_engine.repo
        await local_engine.stop()
        if was and repo:
            model_budget.model_budget.note_unloaded("builtin", repo, reason, "local_servers")
        return {"success": True, "stopped": was, "message": "Stopped the built-in engine. It starts again when a chat needs it."
                if was else "The built-in engine wasn't running."}
    if server == "underkeel":
        from app.services import underkeel_engine
        from app.services.llm import llm_service
        eng = underkeel_engine.underkeel_engine
        st = await eng.probe()
        was = st is not None or eng.ours_running()
        loaded = (st or {}).get("loaded_model") or eng.model
        if eng.ours_running():
            await eng.stop()                # Xod started it: Xod stops it
        elif st is not None and loaded:
            # Adopted: not Xod's process to kill. Unload its model; the server keeps running.
            try:
                async with httpx.AsyncClient(timeout=30) as c:
                    await c.post(f"{llm_service.get_underkeel_native_base()}/api/models/unload", json={})
                    llm_service.forget_underkeel_status()
            except Exception as e:
                logger.warning(f"Underkeel unload on stop failed: {e}")
        # Deliberate: supervision leaves it off (no auto-start, no idle revival) until
        # Underkeel is picked again — setup_wizard.choose() is what turns it back on.
        underkeel_engine.set_user_off(True)
        if was and loaded:
            model_budget.model_budget.note_unloaded("underkeel", loaded, reason, "local_servers")
        return {"success": True, "stopped": was,
                "message": "Turned Underkeel off. It stays off until you pick it again in the model menu."
                if was else "Underkeel wasn't running. It stays off until you pick it in the model menu."}
    async with httpx.AsyncClient(timeout=30) as c:
        if server == "lm_studio":
            from app.services.llm import llm_service
            s = await _lm_studio(c, "")
            n = 0
            for m in s["models"]:
                for iid in m["instances"]:
                    r = await c.post(f"{llm_service.get_lmstudio_native_base()}/api/v1/models/unload", json={"instance_id": iid})
                    n += r.status_code < 300
                if m["instances"]:
                    model_budget.model_budget.note_unloaded("lm_studio", m["id"], reason, "local_servers")
            return {"success": True, "stopped": n, "message": f"Unloaded {n} model{'s' if n != 1 else ''} from LM Studio."}
        if server == "ollama":
            from app.services.ollama_hub import root
            s = await _ollama(c, "")
            n = 0
            for m in s["models"]:
                r = await c.post(f"{root()}/api/generate", json={"model": m["id"], "keep_alive": 0})
                n += r.status_code < 300
                model_budget.model_budget.note_unloaded("ollama", m["id"], reason, "local_servers")
            return {"success": True, "stopped": n, "message": f"Unloaded {n} model{'s' if n != 1 else ''} from Ollama."}
    return {"success": False, "error": f"Unknown server {server}"}


def after_switch(provider: str) -> None:
    """The chat model changed: an engine Xod started for the old choice stops now (it holds gigabytes).
    The built-in engine, and an Underkeel server Xod started — an adopted Underkeel server is left
    alone, like LM Studio's and Ollama's. Switching away is not turning Underkeel off: picking it
    again later starts it again."""
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return
    if provider != "xod":
        from app.services.local_engine import local_engine
        if local_engine.running():
            logger.info(f"Switched to {provider}: stopping the built-in engine")
            if local_engine.repo:
                from app.services import model_budget
                model_budget.model_budget.note_unloaded("builtin", local_engine.repo, "switch", "local_servers")
            loop.create_task(local_engine.stop())
    if provider != "underkeel":
        from app.services import underkeel_engine
        eng = underkeel_engine.underkeel_engine
        if eng.ours_running():
            logger.info(f"Switched to {provider}: stopping the Underkeel server Xod started")
            if eng.model:
                from app.services import model_budget
                model_budget.model_budget.note_unloaded("underkeel", eng.model, "switch", "local_servers")
            loop.create_task(eng.stop())


async def _busy(pid: int) -> bool:
    """Is the engine working on something (a long answer started before the idle limit)?"""
    try:
        import psutil
        fam = [psutil.Process(pid)]
        fam += fam[0].children(recursive=True)
        for p in fam:
            p.cpu_percent(None)
        await asyncio.sleep(1.5)
        return sum(p.cpu_percent(None) for p in fam if p.is_running()) >= 2.0
    except Exception:
        return True                 # can't tell: leave it


async def check_idle() -> Optional[str]:
    """Stops the built-in engine when nothing has needed it for idle_minutes(). Returns what it did."""
    from app.services.local_engine import local_engine
    limit = idle_minutes()
    if not limit or not local_engine.running() or not local_engine.last_used:
        return None
    quiet = time.time() - local_engine.last_used
    if quiet < limit * 60 or (local_engine.proc and await _busy(local_engine.proc.pid)):
        return None
    repo = local_engine.repo
    await local_engine.stop()
    if repo:
        from app.services import model_budget
        model_budget.model_budget.note_unloaded("builtin", repo, "idle", "local_servers")
    msg = f"Stopped the built-in engine after {limit} minutes unused, to free its memory. It starts again when needed."
    logger.info(msg)
    return msg


async def idle_loop() -> None:
    while True:
        await asyncio.sleep(CHECK_EVERY)
        try:
            await check_idle()
        except Exception as e:
            logger.warning(f"Idle check failed: {e}")
        try:
            # FIX C: the same grace, cross-engine, for models Xod loaded into
            # LM Studio / Ollama (never those engines' own models, never the apps).
            from app.services import model_budget
            await model_budget.model_budget.check_idle_unloads(idle_minutes())
        except Exception as e:
            logger.warning(f"Cross-engine idle check failed: {e}")
