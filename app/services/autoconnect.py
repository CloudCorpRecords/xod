"""
Xod plugs itself in: it keeps finding the AI on this computer and keeps it working, without being asked.

Every CHECK_EVERY seconds (and whenever the model picker opens) it looks at:
  - model servers on this computer: Underkeel (by name, on its own port), Ollama, LM Studio, and any other
    OpenAI-compatible one on the usual ports (llama.cpp, Jan, KoboldCpp, GPT4All, text-generation-webui)
    or listed in XOD_LOCAL_SERVERS (comma-separated, e.g. http://localhost:9000), with their models
  - model apps that are installed but not running (Ollama, LM Studio, Jan)
  - this computer (services/machine.py): GPU, memory, power

and then fixes what it safely can:
  - the chosen server is installed but not running: start it (at most once every RESTART_EVERY seconds)
  - a crashed Ollama left its model processes behind, holding GPU memory: end them
  - an API key saved and the model still Xod's own pick: use the key (no local model needed)
  - a model the person picked is never replaced; if it stops working Xod says what else there is.

Local models are opt-in for a new install (2026-11-06, a new user's report): while no provider
has ever been saved on this computer, this pass does not connect to a local model, does not start
a local server, and does not fetch models; it only says what it found and how to pick it. Starting
Ollama unasked on a loaded 16 GB Windows machine, then loading a chat model plus the embedding and
vision models this pass fetches, spawned runner after runner (llama-server.exe) and left the
machine thrashing — for a person who never asked for a local model at all. A computer whose saved
settings already choose a local model — the person's own pick, or one Xod made under the old
behaviour — keeps the behaviour above in full: what is already chosen is not un-chosen.

What it did and what it noticed go to events() (the page shows them as notices) and the log.
"""
import asyncio
import logging
import os
import platform
import shutil
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

import httpx
import psutil

logger = logging.getLogger("xod.autoconnect")

CHECK_EVERY = 30
RESTART_EVERY = 300
PROBE_TIMEOUT = 0.8
# Other model servers, by their usual port. Xod's own port is skipped.
OTHER_SERVERS = [(8080, "llama.cpp"), (1337, "Jan"), (5001, "KoboldCpp"), (4891, "GPT4All"), (5000, "text-generation-webui")]
# The processes Ollama runs models in: llama-server (0.40+), ollama_llama_server and `ollama runner` (older).
RUNNER_NAMES = {"llama-server", "ollama_llama_server", "ollama"}
OWNERS = {"llamacpp": "llama.cpp", "koboldcpp": "KoboldCpp", "jan": "Jan", "gpt4all": "GPT4All"}

_events: List[Dict[str, Any]] = []
_notes: List[str] = []
_servers: List[Dict[str, Any]] = []
_apps: Dict[str, Optional[str]] = {}
_last_try: Dict[str, float] = {}
_last_check = 0.0
_last_problem: Optional[str] = None
_lock: Optional[asyncio.Lock] = None
_seq = 0


def _event(kind: str, message: str) -> None:
    global _seq
    _seq += 1
    _events.append({"id": _seq, "at": time.time(), "kind": kind, "message": message})
    del _events[:-30]
    logger.info(message)


def events(since: int = 0) -> List[Dict[str, Any]]:
    return [e for e in _events if e["id"] > since]


# ---------------------------------------------------------------- finding servers and apps

async def _models(c: httpx.AsyncClient, base: str, key: str = "") -> Optional[List[Dict[str, Any]]]:
    """An OpenAI-compatible server's models, or None if nothing answers there. A connection that's reset once (it
    happens on Windows) is tried again before the server counts as not running."""
    for attempt in range(2):
        try:
            r = await c.get(f"{base}/v1/models", headers={"Authorization": f"Bearer {key}"} if key else None)
            if r.status_code != 200:
                return None
            return [m for m in r.json().get("data", []) if isinstance(m, dict) and m.get("id")]
        except (httpx.ReadError, httpx.RemoteProtocolError, httpx.WriteError):
            if attempt == 0:
                await asyncio.sleep(0.3)
                continue
            return None
        except Exception:
            return None
    return None


async def discover() -> List[Dict[str, Any]]:
    """Every model server answering on this computer right now."""
    from app.config import settings
    from app.services import ollama_hub
    own_port = int(getattr(settings, "port", 8000) or 8000)
    found: List[Dict[str, Any]] = []
    async with httpx.AsyncClient(timeout=PROBE_TIMEOUT) as c:
        async def ollama():
            try:
                version = (await c.get(f"{ollama_hub.root()}/api/version")).json().get("version")
            except Exception:
                return
            try:
                models = await ollama_hub.installed()
            except Exception:
                models = []
            found.append({"provider": "ollama", "name": "Ollama", "version": version, "base_url": f"{ollama_hub.root()}/v1",
                          "models": [{"id": m["name"], "tools": m["tools"], "size_gb": m["size_gb"]} for m in models if not m["embedding"]]})

        async def lm_studio():
            from app.services.llm import llm_service
            if await _models(c, llm_service.get_lmstudio_native_base()) is None:
                return                  # a quick look first: its full status waits ~2 s for a port nobody listens on
            s = await llm_service.get_lmstudio_status()
            if s.get("online"):
                chat = [m for m in s.get("models", []) if m.get("type") != "embedding"]
                found.append({"provider": "lm_studio", "name": "LM Studio", "base_url": f"{s['server_url']}/v1",
                              "loaded": (s.get("loaded_model") or {}).get("key"),
                              "models": [{"id": m["key"], "tools": bool((m.get("capabilities") or {}).get("trained_for_tool_use")),
                                          "size_gb": m.get("size_gb")} for m in chat]})

        async def other(base: str, label: str):
            if base.rstrip("/").endswith(f":{own_port}"):
                return
            models = await _models(c, base)
            if models is None:
                return
            owner = next((OWNERS[m.get("owned_by", "").lower()] for m in models if m.get("owned_by", "").lower() in OWNERS), label)
            found.append({"provider": "local", "name": owner, "base_url": f"{base}/v1",
                          "models": [{"id": m["id"], "tools": None, "size_gb": None} for m in models]})

        async def underkeel():
            # By name, not by port alone: /api/status must say the engine is Underkeel.
            # The status call is quick; the server's full model list takes seconds (it
            # scans its stores), so discovery carries the resident model — the picker
            # asks setup_wizard for the full list when it opens.
            from app.services.llm import llm_service
            st = await llm_service.get_underkeel_status(with_models=False)
            if not st.get("online"):
                return
            loaded = (st.get("loaded_model") or {}).get("key")
            found.append({"provider": "underkeel", "name": "Underkeel", "base_url": f"{st['server_url']}/v1",
                          "loaded": loaded,
                          "models": [{"id": loaded, "tools": None, "size_gb": st.get("weight_gb")}] if loaded else []})

        extra = [u.strip().rstrip("/").removesuffix("/v1") for u in os.environ.get("XOD_LOCAL_SERVERS", "").split(",") if u.strip()]
        await asyncio.gather(ollama(), lm_studio(), underkeel(), *[other(f"http://127.0.0.1:{p}", n) for p, n in OTHER_SERVERS],
                             *[other(u, "Local server") for u in extra if u.startswith(("http://127.0.0.1", "http://localhost"))],
                             return_exceptions=True)
    return found


async def local_status(base_url: str, model: str) -> Dict[str, Any]:
    """For the header, when the model is on another local server: is it answering, with this model?"""
    from app.services import model_sources
    server = next((s["name"] for s in _servers if s["base_url"] == base_url),
                  next((s["name"] for s in model_sources.listing() if f"{s['url']}/v1" == base_url), "Local server"))
    async with httpx.AsyncClient(timeout=3) as c:
        models = await _models(c, base_url[:-3] if base_url.endswith("/v1") else base_url, model_sources.key_for(base_url))
    if models is None:
        return {"cloud": False, "provider": "local", "server": server, "model": model, "ready": False, "problem": f"{server} isn't running"}
    ids = [m["id"] for m in models]
    ok = not ids or model in ids
    return {"cloud": False, "provider": "local", "server": server, "model": model, "ready": ok,
            "problem": None if ok else f"{model} isn't loaded in {server}"}


def installed_apps() -> Dict[str, Optional[str]]:
    """Model apps on this computer and where (None: not installed)."""
    from app.services.ollama_hub import _exe as ollama_exe
    home, local = Path.home(), Path(os.environ.get("LOCALAPPDATA", ""))
    def first(*paths):
        return next((str(p) for p in paths if p and Path(p).exists()), None)
    return {
        "ollama": ollama_exe(),
        "lm_studio": first(home / ".lmstudio" / "bin" / ("lms.exe" if platform.system() == "Windows" else "lms"),
                           local / "Programs" / "LM Studio" / "LM Studio.exe", "/Applications/LM Studio.app"),
        "jan": first(local / "Programs" / "Jan" / "Jan.exe", "/Applications/Jan.app"),
    }


# ---------------------------------------------------------------- fixing

def ollama_orphans() -> List[psutil.Process]:
    """Model processes a crashed Ollama left running: inside Ollama's own folder, whose parent is gone.
    (A llama.cpp server you started yourself lives elsewhere and is never touched.)"""
    from app.services.ollama_hub import _exe
    exe = _exe()
    if not exe:
        return []
    home = Path(exe).resolve().parent
    out = []
    for p in psutil.process_iter(["name"]):       # names are cheap; parents and paths are not (~3 s for all on Windows)
        try:
            name = (p.info["name"] or "").lower()
            if name.removesuffix(".exe") not in RUNNER_NAMES:
                continue
            if name.startswith("ollama") and "runner" not in p.cmdline():
                continue                                     # the server itself, not a model process
            if Path(p.exe()).resolve().is_relative_to(home) and not psutil.pid_exists(p.ppid()):
                out.append(p)
        except (psutil.Error, OSError, ValueError):
            continue
    return out


def free_ollama_orphans() -> Optional[str]:
    """Ends Ollama's orphaned model processes; returns how much memory that freed, for people (None: there were none).
    Most of what they hold is GPU memory, which the process's own size doesn't show, so that's measured around it."""
    from app.services import machine
    orphans = ollama_orphans()
    if not orphans:
        return None
    def gpu_used():
        pc = machine.profile(fresh=True)
        return next((g.get("used_gb") for g in pc["gpus"] if g["name"] == pc.get("gpu")), None)
    before, ram = gpu_used(), 0.0
    for p in orphans:
        try:
            ram += p.memory_info().rss / 1024 ** 3
            p.kill()
        except psutil.Error:
            continue
    time.sleep(1.5)                     # the driver takes a moment to hand the memory back
    after = gpu_used()
    if before is not None and after is not None and before - after > ram:
        return f"{before - after:.1f} GB of GPU memory"
    return f"{ram:.1f} GB of memory"


def _may_try(what: str) -> bool:
    if time.time() - _last_try.get(what, 0) < RESTART_EVERY:
        return False
    _last_try[what] = time.time()
    return True


async def _start_lm_studio(lms: str) -> bool:
    if not lms or not Path(lms).name.lower().startswith("lms"):
        return False          # only the command-line tool can start its server without opening a window
    proc = await asyncio.create_subprocess_exec(lms, "server", "start", stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL)
    try:
        await asyncio.wait_for(proc.wait(), 60)
    except asyncio.TimeoutError:
        return False
    return proc.returncode == 0


def rank(servers: List[Dict[str, Any]], budget_gb: float) -> List[Dict[str, Any]]:
    """Every model on offer, best first: one that can call tools, fits this computer, then the biggest that fits.
    (A model already loaded in LM Studio comes before others there: nothing to load.)"""
    from app.services import model_scores
    tested = model_scores.all_scores()
    out = []
    for s in servers:
        for m in s["models"]:
            size = m.get("size_gb") or 0
            fits = not size or size + 2.5 <= budget_gb
            score = (
                (m.get("tools") is not False) * 4
                + fits * 2
                + (s["provider"] == "underkeel" and fits) * 2
                + (s.get("loaded") == m["id"]) * 1
            )
            # A model tested on this computer (services/model_scores.py) ranks by its score among equals.
            measured = (tested.get(f"{s['provider']}:{m['id']}") or {}).get("score") or 0
            out.append({"provider": s["provider"], "server": s["name"], "base_url": s["base_url"], "model": m["id"],
                        "tools": m.get("tools"), "size_gb": size or None, "fits": fits, "_key": (score, measured, size if fits else -size)})
    out.sort(key=lambda x: x["_key"], reverse=True)
    for x in out:
        x.pop("_key")
    return out


async def _usable(provider: str, model: str, servers: List[Dict[str, Any]]) -> Optional[str]:
    """None if the current choice can answer; else why not."""
    if provider not in ("ollama", "lm_studio", "local", "underkeel"):
        return None            # cloud models and the built-in engine look after themselves
    from app.services.llm import PROVIDER_NAMES
    from app.config import settings
    same = [x for x in servers if x["provider"] == provider]
    # Several "local" servers: the one at the chosen address.
    s = next((x for x in same if provider != "local" or x["base_url"].rstrip("/") == (settings.llm_base_url or "").rstrip("/")), None) \
        or (same[0] if same and provider != "local" else None)
    if not s:
        return f"{PROVIDER_NAMES[provider]} isn't running"
    if provider == "ollama":
        from app.services.ollama_context import _same
        if not any(_same(model, {"name": m["id"]}) for m in s["models"]):
            return f"{model} isn't installed in Ollama"
    elif provider == "underkeel":
        from app.services.llm import underkeel_base_name
        want = underkeel_base_name(model).lower()
        have = {underkeel_base_name(m["id"]).lower() for m in s["models"]}
        if have and want not in have:
            return f"{model} isn't available in {s['name']}"
    elif model not in [m["id"] for m in s["models"]] and s["models"]:
        return f"{model} isn't available in {s['name']}"
    return None


async def check() -> Dict[str, Any]:
    """One look around, fixing what can be fixed. Safe to call any time; calls don't overlap."""
    global _lock, _servers, _apps, _notes, _last_check, _last_problem
    from app.services.inference_control import paused
    if paused():
        return state()
    if _lock is None:
        _lock = asyncio.Lock()
    async with _lock:
        from app.config import settings
        from app.services import machine, ollama_hub, setup_wizard
        from app.services.storage import get_setting
        _apps = await asyncio.to_thread(installed_apps)
        notes: List[str] = []

        freed = await asyncio.to_thread(free_ollama_orphans)
        if freed:
            _event("fixed", f"Freed {freed} that a crashed Ollama had left in use.")

        # Boot pass: a provider saved in settings always wins here (respect_saved) — this pass never
        # re-defaults a member's provider because a key exists; prefer_key only defaults a device that
        # has no saved provider at all. (The Settings path, where the person saves a key themselves,
        # keeps the takeover-while-Xod's-pick behaviour: main.py's config update.)
        pk = setup_wizard.prefer_key(respect_saved=True)
        if pk["switched"]:
            _event("connected", f"Using your {pk['label']} (your saved API key), so no local model needs to run.")

        provider, model = settings.llm_provider, settings.llm_model
        servers = await discover()
        # Servers you added (on your network) count when checking your choice, but Xod never picks one by itself.
        from app.services import model_sources
        try:
            added = [s for s in await model_sources.discover() if s["online"] and s["provider"] == "local"]
        except Exception:
            added = []
        problem = await _usable(provider, model, servers + added)

        # Cloud-first policy (services/inference_policy.py, R11): with local
        # inference OFF, this loop must not start servers, pick a local model,
        # or fetch local helper models — a fresh install stays in its honest
        # "needs a cloud key" setup state instead of hunting this computer
        # for a model every 30 s (the 2026-11-06 fresh-install finding).
        from app.services import inference_policy
        local_ok = inference_policy.allowed()

        # The chosen server is installed but not running: start it.
        if problem and "isn't running" in problem and local_ok:
            started = False
            if provider == "ollama" and _apps.get("ollama") and _may_try("ollama"):
                started = (await ollama_hub.start_ollama()).get("success", False)
            elif provider == "lm_studio" and _may_try("lm_studio"):
                started = await _start_lm_studio(_apps.get("lm_studio") or "")
            elif provider == "underkeel" and _may_try("underkeel"):
                # Adopt-first lives in the supervisor: it starts one only when nothing
                # answers. A server the person turned off is never restarted here.
                from app.services import underkeel_engine
                if not underkeel_engine.user_off() and underkeel_engine.binary_path():
                    try:
                        # Start Underkeel in standby (no model preloaded) so boot/background
                        # checks never consume RAM until the user explicitly loads or chats.
                        await underkeel_engine.underkeel_engine.ensure_running(None)
                        started = True
                    except Exception as e:
                        logger.debug(f"Underkeel start failed: {e}")
            if started:
                from app.services.llm import PROVIDER_NAMES
                _event("fixed", f"Started {PROVIDER_NAMES.get(provider, provider)}, which wasn't running.")
                servers = await discover()
                problem = await _usable(provider, model, servers + added)

        if provider == "underkeel" and problem:
            from app.services import underkeel_engine
            if underkeel_engine.user_off():
                notes.append("Underkeel is turned off, as you left it. Pick Underkeel in the model menu to turn it back on.")

        pc = await asyncio.to_thread(machine.profile)
        ranked = rank(servers, pc["ai_memory_gb"])
        never_chosen = not get_setting("llm_provider", "")
        mine = never_chosen or setup_wizard.chosen_by() == "auto"
        if not local_ok and (problem or never_chosen):
            # Nothing local may be picked or loaded. Say what WOULD connect
            # Xod, once per problem, and leave the choice untouched.
            notes.append("Local inference is off, so Xod isn't using models on this computer. "
                         "Add a cloud API key in Settings → AI model, or turn on \"Allow local inference\" there.")
            if provider in ("ollama", "lm_studio", "local", "xod"):
                problem = problem or "No model is connected yet"
        elif problem or (never_chosen and problem is not None):
            # Only auto-switch when the current pick actually has a problem (not when the
            # default Underkeel/phi4:mini is already up and usable!). And never override
            # a user's own pick (mine is False whenever chosen_by() == "you").
            best = next((r for r in ranked if r["tools"] is not False and r["fits"]), ranked[0] if ranked else None)
            if never_chosen:
                # A new install: a local model may be sitting right there, but local is opt-in —
                # say what was found and how to pick it; don't connect, start or load anything.
                if best:
                    notes.append(f"{best['server']} has {best['model']} on this computer. Xod won't use a local model "
                                 "until you pick one in Tools → Setup & AI model.")
                elif problem and provider in ("ollama", "lm_studio", "local"):
                    notes.append(f"{problem}, and no other model was found on this computer. Open Tools → Setup & AI model to get one.")
            elif best and mine and (best["provider"], best["model"]) != (provider, model):
                # A saved local choice of Xod's own making stopped working: revise it, as before.
                res = setup_wizard.choose(best["provider"], best["model"], best["base_url"], how="auto")
                if res.get("success"):
                    _event("connected", f"Connected to {best['server']}: {best['model']}." + (f" ({problem}.)" if problem else ""))
                    problem = None
            elif problem and not mine:
                alt = f" {best['server']} has {best['model']} ready: pick it in Tools → Setup & AI model." if best else ""
                if problem != _last_problem:          # once per problem, not every check
                    _event("problem", f"{problem}.{alt}")
            elif problem and not best and provider in ("ollama", "lm_studio", "local", "underkeel"):
                notes.append(f"{problem}, and no other model was found on this computer. Open Tools → Setup & AI model to get one.")

        # Searching memory by meaning needs a small embedding model (services/embeddings.py). With Ollama as the model
        # app and none anywhere, fetch it once (274 MB), and say so.
        if provider == "ollama" and not problem and local_ok and os.environ.get("XOD_AUTOCONNECT", "").lower() != "off" \
                and not _last_try.get("embeddings") and any(s["provider"] == "ollama" for s in servers):
            _last_try["embeddings"] = time.time()
            try:
                from app.services import embeddings
                have = await ollama_hub.installed()
                if not any(m["name"].startswith(embeddings.OLLAMA_MODEL) for m in have) and not await embeddings.nomic(["search_query: hi"]):
                    r = await ollama_hub.start_pull(embeddings.OLLAMA_MODEL)
                    if r.get("success"):
                        _event("fixed", "Getting a small model (274 MB) so Xod can search its memory by meaning.")
            except Exception as e:
                logger.debug(f"embedding model: {e}")

        # Eyes (services/vision.py): the chat model can't see and there's no vision model: fetch a small one, once,
        # if the disk has room for it with plenty to spare. Otherwise say how to get one.
        if provider == "ollama" and not problem and local_ok and os.environ.get("XOD_AUTOCONNECT", "").lower() != "off" \
                and not _last_try.get("vision") and any(s["provider"] == "ollama" for s in servers):
            _last_try["vision"] = time.time()
            try:
                from app.services import vision
                if await vision.needed() and not await vision.model():
                    pick = await vision.pick_to_fetch(pc["ai_memory_gb"])
                    free = shutil.disk_usage(str(ollama_hub._models_dir())).free / 1024 ** 3
                    if pick and free >= pick["size_gb"] + 20:
                        r = await ollama_hub.start_pull(pick["name"])
                        if r.get("success"):
                            vision.forget()
                            _event("fixed", f"Getting a small vision model ({pick['name']}, {pick['size_gb']:g} GB) so Xod can see "
                                            "web pages and pictures: your chat model reads text only.")
                    elif pick:
                        notes.append(f"Your chat model can't see images, and there isn't room for a vision model ({pick['size_gb']:g} GB, "
                                     f"{free:.0f} GB free). With more space, Xod gets one by itself.")
            except Exception as e:
                logger.debug(f"vision model: {e}")

        # Another program filling the GPU: answers slow down, so say why.
        if pc["runs_on"] == "gpu" and provider == "ollama" and not problem:
            room = await ollama_hub.room_now(pc)
            if room < pc["ai_memory_gb"] * 0.4:
                notes.append(f"Other programs are using most of your GPU's memory (only {room:g} GB free for models), so answers may be slower.")
        if pc.get("power", {}).get("battery") and not pc["power"]["plugged_in"] and provider in ("ollama", "lm_studio", "local", "xod", "underkeel"):
            notes.append("On battery: local models use a lot of power.")

        _servers, _notes, _last_check, _last_problem = servers, notes, time.time(), problem
        return state()


def state() -> Dict[str, Any]:
    from app.config import settings
    from app.services import inference_policy, machine, setup_wizard
    return {"machine": machine.profile(), "servers": _servers, "apps": _apps, "notes": _notes, "events": _events[-10:],
            "current": {"provider": settings.llm_provider, "model": settings.llm_model, "base_url": settings.llm_base_url,
                        "chosen_by": setup_wizard.chosen_by()},
            "inference": inference_policy.route_state(),
            "checked_at": _last_check}


async def loop() -> None:
    if os.environ.get("XOD_AUTOCONNECT", "").lower() == "off":
        return                      # checks then only run when asked (POST /api/autoconnect/check); tests use this
    from app.services import run_mode
    await asyncio.sleep(3)          # let the server finish starting
    while True:
        try:
            if not run_mode.background_active():
                await check()
        except Exception as e:
            logger.warning(f"Autoconnect check failed: {e}")
        await asyncio.sleep(CHECK_EVERY)
