"""
Every model Xod can use, in one list, and what each one is for.

  all_models()   models on every server: this computer (Ollama, LM Studio, llama.cpp…), servers you added on your
                 network or online (services/model_sources.py), cloud providers with a key, and the built-in engine.
                 Each with what it can do (call tools, see, think, context length), where it runs, its size and
                 whether it fits, and its score on this computer (services/model_scores.py) if it's been tested.
  roles          the model for each job: chat (everything), seeing (services/vision.py), memory search (fixed:
                 changing it would make what's already indexed unreadable). Swapping is one call.
  catalog()      models to get, by job: chat ones (ollama_hub.CATALOG) and seeing ones, marked by fit
  search_hf()    GGUF models on Hugging Face by name, most downloaded first; Ollama downloads them (hf.co/…)
"""
import asyncio
import logging
from typing import Any, Dict, List, Optional

import httpx

logger = logging.getLogger("xod.models")

VISION_KEY = "vision_model"       # storage setting: the Ollama model used for seeing ("" = Xod picks)

VISION_CATALOG: List[Dict[str, Any]] = [
    {"name": "qwen3-vl:4b", "label": "Qwen3-VL 4B", "size_gb": 3.1, "blurb": "Reads screens and documents well; small enough to sit next to a chat model."},
    {"name": "qwen3-vl:8b", "label": "Qwen3-VL 8B", "size_gb": 5.7, "blurb": "Sharper on busy pages and small print. For 20 GB+ of AI memory."},
    {"name": "gemma3:4b", "label": "Gemma 3 4B", "size_gb": 3.3, "blurb": "Google's small model that also sees. Good at photos."},
    {"name": "gemma3:12b", "label": "Gemma 3 12B", "size_gb": 8.1, "blurb": "Sees and chats; can be the only model on a 16 GB GPU."},
]
CLOUD_DEFAULTS = {"anthropic": "claude-opus-5-5", "openai": "gpt-6.1-terra", "gemini": "gemini-2.5-flash", "groq": "llama-3.3-70b-versatile",
                  "openrouter": "meta-llama/llama-3.3-70b-instruct", "fireworks": "accounts/fireworks/models/glm-5p3-flash"}
CLOUD_SEES = {"anthropic", "openai", "gemini", "openrouter", "fireworks"}
FIREWORKS_FEATURED = (
    "accounts/fireworks/models/minimax-m3p1-flash",
    "accounts/fireworks/models/glm-5p3-flash",
    "accounts/fireworks/models/minimax-m4",
    "accounts/fireworks/models/glm-5p4",
    "accounts/fireworks/models/kimi-k3",
)
CLOUD_ENDPOINTS = {
    "openai": "https://api.openai.com/v1",
    "anthropic": "https://api.anthropic.com/v1",
    "gemini": "https://generativelanguage.googleapis.com/v1beta/openai",
    "groq": "https://api.groq.com/openai/v1",
    "openrouter": "https://openrouter.ai/api/v1",
    "fireworks": "https://api.fireworks.ai/inference/v1",
}


def cloud_base_url(provider: str, candidate: str = "") -> str:
    """Named providers keep their own credentials on their own endpoints.

    Fireworks also supports dedicated endpoints. Custom gateways belong under
    Model servers with their own key, not a different named provider's key.
    """
    from urllib.parse import urlsplit
    if provider == "fireworks" and candidate:
        try:
            url = urlsplit(candidate)
            host = url.hostname or ""
            if (url.scheme == "https" and (host == "fireworks.ai" or host.endswith(".fireworks.ai"))
                    and not url.username and not url.password and not url.query and not url.fragment):
                return candidate.rstrip("/")
        except ValueError:
            pass
    return CLOUD_ENDPOINTS[provider]


def key(provider: str, model: str) -> str:
    return f"{provider}:{model}"


async def all_models() -> Dict[str, Any]:
    from app.config import settings
    from app.services import autoconnect, machine, model_scores, model_sources, ollama_hub, setup_wizard, vision
    pc = await asyncio.to_thread(machine.profile)
    budget = pc["ai_memory_gb"]
    servers, added = await asyncio.gather(autoconnect.discover(), model_sources.discover())
    ollama_caps: Dict[str, Dict[str, Any]] = {}
    if any(s["provider"] == "ollama" for s in servers):
        try:
            ollama_caps = {m["name"]: m for m in await ollama_hub.installed()}
        except Exception:
            pass
    lms = {}
    if any(s["provider"] == "lm_studio" for s in servers):
        try:
            from app.services.llm import llm_service
            lms = {m["key"]: m for m in (await llm_service.get_lmstudio_status()).get("models", [])}
        except Exception:
            pass
    scores = model_scores.all_scores()
    out: List[Dict[str, Any]] = []
    for s in servers + added:
        where = s.get("where") or "this computer"
        for m in s["models"]:
            mid = m["id"]
            row = {"provider": s["provider"], "server": s["name"], "base_url": s["base_url"], "model": mid, "where": where,
                   "size_gb": m.get("size_gb"), "tools": m.get("tools"), "vision": None, "thinking": None, "context": None,
                   "online": s.get("online", True)}
            if s["provider"] == "ollama" and mid in ollama_caps:
                c = ollama_caps[mid]
                row.update(vision=c["vision"], thinking=c["thinking"], context=c.get("context"))
            if s["provider"] == "lm_studio" and mid in lms:
                c = lms[mid]
                row.update(vision=c.get("type") == "vlm", context=c.get("max_context_length"))
            out.append(row)
    for prov, field in (("anthropic", "anthropic_api_key"), ("openai", "openai_api_key"), ("gemini", "gemini_api_key"),
                        ("groq", "groq_api_key"), ("openrouter", "openrouter_api_key"), ("fireworks", "fireworks_api_key")):
        if getattr(settings, field, ""):
            mids = list(FIREWORKS_FEATURED) if prov == "fireworks" else [CLOUD_DEFAULTS[prov]]
            for mid in mids:
                sees_model = prov in CLOUD_SEES and "minimax" not in mid.lower()
                row = {"provider": prov, "server": prov.title(), "base_url": "", "model": mid, "where": "online", "size_gb": None,
                       "tools": True, "vision": sees_model, "thinking": None, "context": 1_000_000 if prov == "fireworks" else None, "online": True}
                out.append(row)
            if prov == settings.llm_provider and settings.llm_model and not any(_same(settings.llm_model, m) for m in mids):
                # The active model is not in the default list: list it too,
                # or it vanishes from /api/models and nothing is in use.
                out.append({"provider": prov, "server": prov.title(), "base_url": "", "model": settings.llm_model,
                            "where": "online", "size_gb": None, "tools": True, "vision": prov in CLOUD_SEES,
                            "thinking": None, "context": None, "online": True})
    seeing = await vision.model()
    for r in out:
        size = r.get("size_gb")
        r["fits"] = None if not size or r["where"] != "this computer" else size + 2.5 <= budget
        r["score"] = scores.get(key(r["provider"], r["model"]))
        sc = r.get("score")
        if sc and sc.get("error") and not sc.get("error_detail"):
            # A score saved before errors were humanized carries the raw
            # provider text in "error": split it now, so the card shows the
            # plain sentence with the raw text behind its Details fold.
            raw = str(sc["error"])
            if raw.startswith("It didn't answer: "):
                raw = raw[len("It didn't answer: "):]
            r["score"] = {**sc, "error": model_scores._human_error(raw), "error_detail": raw}
        r["in_use"] = [j for j, on in (("chat", r["provider"] == settings.llm_provider and _same(r["model"], settings.llm_model)),
                                       ("seeing", r["provider"] == "ollama" and r["model"] == seeing)) if on]
    out.sort(key=lambda r: (not r["in_use"], r["where"] != "this computer", -((r["score"] or {}).get("score") or 0), r["model"]))
    return {"models": out, "roles": await roles(), "brain": await setup_wizard.brain_state(),
            "machine": {"gpu": pc.get("gpu"), "ai_memory_gb": budget, "runs_on": pc.get("runs_on")},
            "sources": model_sources.listing()}


def _same(a: str, b: str) -> bool:
    a, b = (a or "").lower(), (b or "").lower()
    return a == b or a == f"{b}:latest" or b == f"{a}:latest"


import re as _re

_VL_NAME = _re.compile(r"(qwen\d(\.\d)?-?vl|llava|gemma-?3|moondream|minicpm-?v|bakllava|"
                        r"llama-3\.2-vision|phi-4-multimodal|internvl|cogvlm)", _re.I)


async def _vision_elsewhere() -> List[Dict[str, str]]:
    """Vision models that ARE on this computer but Xod's seeing cannot use:
    seeing runs through Ollama (services/vision.py), so a VLM sitting in
    LM Studio's store or in Underkeel's store is installed-but-unservable —
    a different fact from "no vision model", and the slot must say which.
    Returns [{name, where, missing}] in the order to report them."""
    found: List[Dict[str, str]] = []
    try:
        from app.services.llm import llm_service
        st = await llm_service.get_lmstudio_status()
        for m in st.get("models", []):
            if m.get("type") == "vlm":
                found.append({"name": m.get("key") or m.get("display_name") or "a vision model",
                              "where": "LM Studio",
                              "missing": "Xod's seeing runs through Ollama for now, so it can't use it yet"})
    except Exception:
        pass
    try:
        from app.services.llm import llm_service
        st = await llm_service.get_underkeel_status(with_models=True)
        # The engine's model list is a unified scan across stores (each
        # entry carries its source): an Ollama-sourced VL model in that
        # list is the SERVABLE one, not an "elsewhere" — flagging it would
        # call the very model that answers images unservable. Skip any
        # entry whose source is another store, and any name Ollama has
        # installed.
        ollama_names = set()
        try:
            from app.services import ollama_hub
            ollama_names = {m["name"] for m in await ollama_hub.installed()}
        except Exception:
            pass
        for m in st.get("models", []):
            key = m.get("key") or ""
            source = (m.get("source") or "underkeel").lower()
            if source not in ("underkeel", "") or key in ollama_names:
                continue
            if _VL_NAME.search(key):
                found.append({"name": key, "where": "Underkeel",
                              "missing": "Underkeel can't take image input, so it can't serve a model's vision"})
    except Exception:
        pass
    return found


async def _seeing_state(sees, helper, chosen) -> Dict[str, Any]:
    """The Seeing slot's truth, by case — never the flat "nothing can see
    images yet", which read as a capability claim about Xod itself when the
    actual fact (verified on the M4, 2026-12-06) was narrower: no vision
    model installed in any local store, and the chat model can't see."""
    if sees:
        return {"model": None, "chosen": chosen, "state": "chat_sees",
                "how": "the chat model sees"}
    if helper:
        return {"model": helper, "chosen": chosen, "state": "helper",
                "how": f"{helper} describes images for the chat model"}
    elsewhere = await _vision_elsewhere()
    if elsewhere:
        e = elsewhere[0]
        return {"model": None, "chosen": chosen, "state": "installed_unservable",
                "how": f"{e['name']} is installed in {e['where']}, but {e['missing']}."}
    pick = VISION_CATALOG[0] if VISION_CATALOG else None
    how = ("no vision model installed on this computer"
           + (f" — add {pick['label']} ({pick['size_gb']} GB) in Get more and Ollama will "
              f"describe images for the chat model" if pick else ""))
    return {"model": None, "chosen": chosen, "state": "none_installed", "how": how}


async def roles() -> Dict[str, Any]:
    from app.config import settings
    from app.services import vision
    from app.services.llm import PROVIDER_NAMES
    from app.services.storage import get_setting
    sees = await vision.main_sees()
    helper = await vision.model()
    return {
        "chat": {"provider": settings.llm_provider, "model": settings.llm_model,
                 "server": PROVIDER_NAMES.get(settings.llm_provider, settings.llm_provider)},
        "seeing": await _seeing_state(sees, helper, get_setting(VISION_KEY, "") or None),
        "memory": {"model": "nomic-embed-text", "fixed": True,
                   "why": "Xod's memory is indexed with this model; another would make what's already saved unsearchable."},
    }


_MEMORY_SWITCH_NOTE = ("Installed, but switching means re-indexing everything Xod remembers — "
                       "that re-index isn't built yet, so memory stays on nomic-embed-text.")


async def role_choices(job: str) -> Dict[str, Any]:
    """What sits behind one IN USE role row — the row is a door, and these
    are its choices, each with its honest state (the same audit roles()
    reports, one level deeper). Seeing: Ollama vision models that can
    serve now, vision models installed where Xod can't route to them,
    and the catalog models that aren't installed. Memory: the embedding
    model that serves now, and the others that exist — with the re-index
    truth stated, not hidden."""
    from app.services import vision
    if job == "seeing":
        from app.services import ollama_hub
        from app.services.storage import get_setting
        helper = await vision.model()
        rows: List[Dict[str, Any]] = []
        installed_names = set()
        try:
            installed = await ollama_hub.installed()
        except Exception:
            installed = []
        for m in installed:
            if m.get("vision") and not m.get("embedding"):
                installed_names.add(m["name"])
                serving = m["name"] == helper
                rows.append({"provider": "ollama", "model": m["name"], "label": m["name"],
                             "state": "serving" if serving else "ready",
                             "size_gb": m.get("size_gb"),
                             "note": "Answers images now." if serving
                                     else "Installed in Ollama — it can serve images now."})
        for e in await _vision_elsewhere():
            rows.append({"provider": "lm_studio" if e["where"] == "LM Studio" else "underkeel",
                         "model": e["name"], "label": e["name"], "state": "unservable",
                         "size_gb": None, "note": e["missing"] + "."})
        for c in VISION_CATALOG:
            if c["name"] not in installed_names:
                rows.append({"provider": "ollama", "model": c["name"], "label": c["label"],
                             "state": "not_installed", "size_gb": c["size_gb"], "note": c["blurb"]})
        return {"job": "seeing", "rows": rows,
                "seeing": await _seeing_state(await vision.main_sees(), helper,
                                               get_setting(VISION_KEY, "") or None)}
    if job == "memory":
        from app.services import ollama_hub
        from app.services.llm import llm_service
        ollama_models, lms_models = [], []
        try:
            ollama_models = await ollama_hub.installed()
        except Exception:
            pass
        try:
            lms_models = (await llm_service.get_lmstudio_status()).get("models", [])
        except Exception:
            pass

        def is_nomic(name: str) -> bool:
            return "nomic-embed" in (name or "")

        serving = None
        if any(is_nomic(m["name"]) for m in ollama_models if m.get("embedding")):
            serving = {"provider": "ollama", "model": "nomic-embed-text", "label": "nomic-embed-text",
                       "state": "serving", "size_gb": None,
                       "note": "Memory is indexed with this model, and search answers through it now (served by Ollama on this computer)."}
        elif any(is_nomic(m.get("key") or "") for m in lms_models if m.get("type") in ("embedding", "embeddings")):
            serving = {"provider": "lm_studio", "model": "nomic-embed-text", "label": "nomic-embed-text",
                       "state": "serving", "size_gb": None,
                       "note": "Memory is indexed with this model, and search answers through it now (served by LM Studio on this computer)."}
        rows = [serving] if serving else [
            {"provider": "", "model": "nomic-embed-text", "label": "nomic-embed-text",
             "state": "missing", "size_gb": None,
             "note": "Memory is indexed with this model, but it isn't installed in Ollama or LM Studio right now — memory search can't answer until it is back."}]
        for m in ollama_models:
            if m.get("embedding") and not is_nomic(m["name"]):
                rows.append({"provider": "ollama", "model": m["name"], "label": m["name"],
                             "state": "installed", "size_gb": m.get("size_gb"), "note": _MEMORY_SWITCH_NOTE})
        for m in lms_models:
            if m.get("type") in ("embedding", "embeddings") and not is_nomic(m.get("key") or ""):
                rows.append({"provider": "lm_studio", "model": m["key"], "label": m["key"],
                             "state": "installed", "size_gb": None, "note": _MEMORY_SWITCH_NOTE})
        return {"job": "memory", "rows": rows}
    return {"job": job, "rows": []}


def use_for(job: str, provider: str, model: str, base_url: str = "") -> Dict[str, Any]:
    """Swaps the model for a job: "chat" (Xod's model for everything) or "seeing"."""
    if job == "chat":
        from app.services import setup_wizard
        return setup_wizard.choose(provider, model, base_url, how="you")
    if job == "seeing":
        if provider != "ollama":
            return {"success": False, "error": "For now the seeing model runs in Ollama."}
        from app.services import vision
        from app.services.storage import set_setting
        set_setting(VISION_KEY, model or "")
        vision.forget()
        return {"success": True, "job": "seeing", "model": model}
    return {"success": False, "error": f"Unknown job {job}."}


async def catalog() -> Dict[str, Any]:
    """Models to get, by job, each marked by whether it fits this computer."""
    from app.services import ollama_hub
    ov = await ollama_hub.overview()
    budget = ov["budget_gb"]
    have = {m["name"] for m in ov["models"]}
    seeing = [{**m, "fits": m["size_gb"] + 2.5 <= budget, "installed": m["name"] in have, "pull": ollama_hub.pull_status(m["name"]),
               "job": "seeing"} for m in VISION_CATALOG]
    return {"chat": [{**m, "job": "chat"} for m in ov["catalog"]], "seeing": seeing, "running": ov["running"],
            "budget_gb": budget, "can_install": ov["can_install"]}


async def search_hf(query: str, limit: int = 20) -> Dict[str, Any]:
    """GGUF models on Hugging Face matching the words, most downloaded first."""
    q = (query or "").strip()
    if len(q) < 2:
        return {"success": False, "error": "Type a model name, like qwen or llama."}
    try:
        async with httpx.AsyncClient(timeout=10) as c:
            r = await c.get("https://huggingface.co/api/models", params={"search": q, "filter": "gguf", "sort": "downloads",
                                                                         "direction": -1, "limit": limit})
            r.raise_for_status()
            rows = r.json()
    except Exception as e:
        return {"success": False, "error": f"Couldn't search Hugging Face ({type(e).__name__}). Are you online?"}
    return {"success": True, "results": [
        {"repo": m["id"], "downloads": m.get("downloads", 0), "likes": m.get("likes", 0),
         "sees": m.get("pipeline_tag") == "image-text-to-text" or "vision" in (m.get("tags") or []),
         "pull": f"hf.co/{m['id']}"} for m in rows if m.get("id")]}
