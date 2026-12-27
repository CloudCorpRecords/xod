"""Opt-in cloud-to-loopback recovery for tool-free worker verification only."""
import json
import re

from app.config import settings
from app.services import storage

KEY = "verification_backup"
CHOICES = ("underkeel", "local")


class Unavailable(RuntimeError):
    def __init__(self, info, message):
        super().__init__(message)
        self.provider = info["provider"]
        self.model = info["model"]


def _local(provider):
    from app.services.inference_control import _remembered
    from app.services import underkeel_engine
    if provider not in CHOICES:
        return None
    saved = _remembered(provider)
    model = saved.get("model", "")
    url = saved.get("base_url", "").rstrip("/")
    if provider == "underkeel":
        native = underkeel_engine.native_base() + "/v1"
        if url and url != native:
            return None
        url = native
    if not model or not re.fullmatch(r"https?://(?:localhost|127\.0\.0\.1|\[::1\]):[0-9]{1,5}/v1", url):
        return None
    if not 1 <= int(url.rsplit(":", 1)[1].split("/")[0]) <= 65535:
        return None
    return dict(provider=provider, model=model, base_url=url)


def _saved():
    try:
        record = json.loads(storage.get_setting(KEY, "{}"))
        return record if isinstance(record, dict) else {}
    except (ValueError, TypeError):
        return {}


def _eligible():
    from app.services.llm import CLOUD_PROVIDERS
    from app.services import inference_policy
    return (not settings.fixed_inference and not settings.inference_paused
            and settings.llm_provider in CLOUD_PROVIDERS and inference_policy.allowed())


def configure(provider):
    if not provider or provider == "off":
        storage.set_setting(KEY, "{}")
        return {"success": True, "message": "Local verification backup is off."}
    if not _eligible():
        return {"success": False, "error": "Choose a cloud model, allow local inference and turn off single-model routing first."}
    from app.services import underkeel_engine
    if provider == "underkeel" and underkeel_engine.user_off():
        return {"success": False, "error": "Turn Underkeel back on before using it as a backup."}
    local = _local(provider)
    if not local:
        return {"success": False, "error": "Select and save a local model on this computer before using it as a backup."}
    storage.set_setting(KEY, json.dumps({"primary": settings.llm_provider, "model": settings.llm_model, "local": local}))
    return {"success": True, "message": f"Cloud verification outages will use {provider} / {local['model']}."}


def _active(saved):
    from app.services import underkeel_engine
    local = saved.get("local")
    provider = local.get("provider") if isinstance(local, dict) else None
    if (provider in CHOICES and _eligible() and saved.get("primary") == settings.llm_provider
            and saved.get("model") == settings.llm_model and local == _local(provider)
            and (provider != "underkeel" or not underkeel_engine.user_off())):
        return {**local, "api_key": provider}
    return None


def status():
    saved = _saved()
    local = saved.get("local")
    provider = local.get("provider") if isinstance(local, dict) else None
    active = _active(saved)
    return {"provider": provider if provider in CHOICES else "", "active": bool(active),
            "model": active["model"] if active else ""}


def resolve(error):
    if not isinstance(error, Unavailable):
        return None
    from app.services.llm import llm_service
    endpoint = _active(_saved())
    if not endpoint:
        return None
    # Compare the resolved model ID. Some APIs expand a configured short name.
    primary = llm_service.get_endpoint_info()
    if (error.provider, error.model) != (primary["provider"], primary["model"]):
        return None
    return endpoint


def require_current(endpoint):
    """Recheck the user switches after model startup and queue waits."""
    if not endpoint or endpoint != _active(_saved()):
        raise RuntimeError("The local verification backup changed or was disabled.")
