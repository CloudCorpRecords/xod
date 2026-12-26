"""
Eyes for models that can't see.

Most good local chat models (Qwen 2.5 14B, Llama 3.1…) read text only, so Xod's browser worked blind and an image
you attached went unanswered. A small vision model looks instead: it describes the screenshot or the picture in
words, and the chat model works from that.

  which model    the chat model itself if it can see; else a vision model already in Ollama; else one Xod fetches
                 (autoconnect.py: Qwen VL sized to the GPU, only with room on the disk)
  describe()     an image (data: URI or path) + what to look for → a short, factual description
"""
import base64
import logging
import os
import re
import time
from typing import Any, Dict, List, Optional

import httpx

logger = logging.getLogger("xod.vision")

# Small first: it runs next to the chat model. The first one Ollama's library has is used.
CANDIDATES_SMALL = ["qwen3-vl:4b", "qwen2.5vl:3b", "gemma3:4b"]
CANDIDATES_LARGE = ["qwen3-vl:8b", "qwen2.5vl:7b", "gemma3:12b"]

_cache: Dict[str, Any] = {"at": 0.0, "model": None, "main_sees": None, "key": ""}


def _root() -> str:
    from app.services.ollama_hub import root
    return root()


async def main_sees() -> Optional[bool]:
    """Can the chat model take images? True/False when Xod can tell, None when it can't (then it's tried)."""
    from app.services.llm import llm_service
    info = llm_service.get_endpoint_info()
    provider, model = info.get("provider"), info.get("model") or ""
    if provider in ("openai", "anthropic", "gemini", "openrouter", "fireworks", "groq"):
        return None
    if provider in ("xod", "underkeel"):   # mlx_lm.server and Underkeel serve text-only GGUFs: route images through Ollama vision helper
        return False
    try:
        async with httpx.AsyncClient(timeout=4) as c:
            if provider == "ollama":
                caps = (await c.post(f"{_root()}/api/show", json={"model": model})).json().get("capabilities") or []
                return "vision" in caps
            if provider == "lm_studio":
                base = re.sub(r"/v1/?$", "", info.get("base_url") or "http://localhost:1234")
                for m in (await c.get(f"{base}/api/v0/models")).json().get("data", []):
                    if m.get("id") == model:
                        return m.get("type") == "vlm"
    except Exception:
        pass
    return None


async def model() -> Optional[str]:
    """A vision model in Ollama that can describe images (the smallest one), or None. Cached for a minute."""
    if time.time() - _cache["at"] < 60:
        return _cache["model"]
    found = None
    try:
        from app.services import ollama_hub
        from app.services.storage import get_setting
        seeing = [m for m in await ollama_hub.installed() if m.get("vision") and not m.get("embedding")]
        chosen = get_setting("vision_model", "")         # picked in the models panel (services/model_hub.py)
        if chosen and any(m["name"] == chosen for m in seeing):
            found = chosen
        elif seeing:
            found = min(seeing, key=lambda m: m.get("size_gb") or 99)["name"]
    except Exception:
        pass
    _cache.update(at=time.time(), model=found)
    return found


def forget() -> None:
    _cache["at"] = 0.0


async def needed() -> bool:
    """True when the chat model can't see (or can't be asked) and a vision model would help."""
    return (await main_sees()) is False


def _b64(image: str, max_side: int = 1024) -> Optional[str]:
    raw_bytes: Optional[bytes] = None
    if image.startswith("data:"):
        b64_part = image.split(",", 1)[1] if "," in image else None
        if not b64_part:
            return None
        try:
            raw_bytes = base64.b64decode(b64_part)
        except Exception:
            return b64_part
    elif image.startswith(("http://", "https://")):
        return None
    else:
        try:
            with open(os.path.expanduser(image), "rb") as f:
                raw_bytes = f.read()
        except OSError:
            return None
    # Downscale huge Retina screenshots / phone photos to <=1024px so local VLMs
    # encode them in ~2-3s instead of 35s+ and don't exhaust context/predict budgets.
    try:
        import io
        from PIL import Image
        im = Image.open(io.BytesIO(raw_bytes))
        if max(im.size) > max_side:
            im.thumbnail((max_side, max_side))
            if im.mode not in ("RGB", "L"):
                im = im.convert("RGB")
            buf = io.BytesIO()
            im.save(buf, format="JPEG", quality=85)
            return base64.b64encode(buf.getvalue()).decode()
    except Exception:
        pass
    return base64.b64encode(raw_bytes).decode()


async def describe(image: str, focus: str = "", timeout: float = 120) -> Optional[str]:
    """What the image shows, in words, from the vision model (None if there's none, or it failed)."""
    from app.config import settings
    if settings.inference_paused:
        return None
    vm = await model()
    data = _b64(image or "")
    if not vm or not data:
        return None
    prompt = ("Describe this image precisely and factually for someone who can't see it. Read out any visible text "
              "exactly (headings, buttons, labels, error messages, prices, numbers). Say what's in front: dialogs, "
              "pop-ups, cookie banners, captchas. Don't guess about what isn't visible.")
    if focus:
        prompt += f"\nWhat matters most here: {focus[:500]}"
    body = {"model": vm, "stream": False, "keep_alive": "2m", "think": False,
            "options": {"temperature": 0.1, "num_ctx": 8192, "num_predict": 1400},
            "messages": [{"role": "user", "content": prompt, "images": [data]}]}
    try:
        async with httpx.AsyncClient(timeout=timeout) as c:
            # FIX C gate (services/model_budget.py): if the seeing model is not
            # resident, this request would LOAD it into Ollama. When a large
            # single-slot Underkeel model (e.g. Qwen4 30 GB on a 48 GB Mac) is
            # resident, a small vision helper (3 GB) can still fit safely above
            # the machine's free-memory floor (leaving >= floor_gb free) — check
            # the free-memory floor when the only blocker is the multi-engine cap.
            try:
                from app.services import model_budget
                ps = (await c.get(f"{_root()}/api/ps")).json().get("models", [])
                if any((m.get("name") or m.get("model")) == vm for m in ps):
                    model_budget.model_budget.note_used("ollama", vm)
                else:
                    tags = (await c.get(f"{_root()}/api/tags")).json().get("models", [])
                    size = next((t.get("size", 0) for t in tags
                                 if (t.get("name") or t.get("model")) == vm), 0)
                    est = model_budget.estimate_gb(size / 1024 ** 3) if size else 3.5
                    decision = await model_budget.model_budget.check_load("ollama", vm, est, "vision")
                    if not decision["allowed"]:
                        # Allow small transient vision helper if free RAM stays above floor
                        # (e.g. Qwen4 30 GB in Underkeel + qwen3-vl:4b 3.3 GB on 48 GB Mac).
                        free_after = decision.get("free_after_gb") or 0
                        floor_gb = decision.get("free_floor_gb") or 0
                        only_cap = all("free-memory floor" not in r for r in (decision.get("reasons") or []))
                        if not (only_cap and floor_gb > 0 and free_after >= floor_gb):
                            logger.info(f"vision model {vm} not loaded: the memory budget refused "
                                        f"({'; '.join(decision['reasons'])})")
                            return None
                        logger.info(f"vision helper {vm} ({est:.1f} GB) allowed above free-memory floor "
                                    f"({free_after:.1f} GB free >= {floor_gb:.1f} GB floor)")
            except Exception as e:
                logger.debug(f"vision budget gate skipped: {e}")
            r = await c.post(f"{_root()}/api/chat", json=body)
            if r.status_code >= 500:
                # Usually no room next to the chat model on the GPU: let the others go (they load again when
                # next needed) and look once more.
                logger.info(f"vision model {vm}: {r.status_code} {r.text[:200]}; freeing the GPU and trying again")
                await _unload_others(c, vm)
                r = await c.post(f"{_root()}/api/chat", json=body)
            if r.status_code >= 400:
                logger.warning(f"vision model {vm}: {r.status_code} {r.text[:300]}")
                return None
            msg = r.json().get("message") or {}
            text = (msg.get("content") or "").strip()
            text = re.sub(r"<think\b[^>]*>.*?</think>", "", text, flags=re.I | re.S).strip()
            if "<think" in text.lower():
                text = re.sub(r"<think\b[^>]*>.*$", "", text, flags=re.I | re.S).strip()
            if not text and msg.get("thinking"):
                # Thinking VLMs occasionally spend their budget inside `thinking` with empty `content`.
                text = str(msg.get("thinking") or "").strip()[:1200]
            return text or None
    except Exception as e:
        logger.warning(f"vision model {vm}: {e}")
        return None


async def _unload_others(c: httpx.AsyncClient, keep: str) -> None:
    try:
        for m in (await c.get(f"{_root()}/api/ps")).json().get("models", []):
            if m.get("name") != keep and m.get("model") != keep:
                await c.post(f"{_root()}/api/generate", json={"model": m.get("name") or m.get("model"), "keep_alive": 0})
    except Exception as e:
        logger.debug(f"unloading: {e}")


async def as_text(text: str, images: List[str], focus: str = "") -> Optional[str]:
    """The text plus a description of each image, for a model that can't see. None if no vision model could help."""
    parts = []
    for i, img in enumerate(images, 1):
        d = await describe(img, focus or text)
        if not d:
            return None
        parts.append(f"IMAGE {i} (described by Xod's vision model, since the chat model can't see images):\n{d}")
    return f"{text}\n\n" + "\n\n".join(parts) if parts else None


async def pick_to_fetch(ai_memory_gb: float) -> Optional[Dict[str, Any]]:
    """The vision model to download for this computer: name and size, from what Ollama's library has."""
    from app.services import ollama_hub
    names = CANDIDATES_LARGE + CANDIDATES_SMALL if ai_memory_gb >= 20 else CANDIDATES_SMALL
    async with httpx.AsyncClient(timeout=8) as c:
        for n in names:
            try:
                size = await ollama_hub._registry_size_gb(c, n)
            except Exception:
                size = None
            if size:
                return {"name": n, "size_gb": size}
    return None
