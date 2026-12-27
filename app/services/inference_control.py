"""One persisted pause switch for Xod's language model. Approval policies are independent."""
import asyncio
import json
import os
import re
import subprocess
import shutil
from pathlib import Path
from urllib.parse import urlsplit

from app.config import settings, _model_lock
from app.services.storage import get_setting, set_settings

LABELS = {"underkeel": "Underkeel", "ollama": "Ollama", "lm_studio": "LM Studio",
          "local": "OpenAI-compatible local server", "xod": "Built-in MLX",
          "fireworks": "Fireworks", "openai": "OpenAI", "anthropic": "Anthropic",
          "gemini": "Gemini", "groq": "Groq", "openrouter": "OpenRouter", "custom": "Saved server"}
PAUSED = "Xod inference is off. Approval settings are unchanged. Type /engine resume or open Settings to turn it on."
KEY = "inference_paused"
STARTER = "qwen3:0.6b"
_pulling = False


async def save_models_folder(value: str):
    """Change the local registry without silently restarting or replacing a server."""
    from app.services.underkeel_engine import underkeel_engine
    if os.environ.get("UNDERKEEL_MODELS"):
        return {"success": False, "error": "UNDERKEEL_MODELS controls the folder for this session."}
    value = value.strip()
    if value:
        path = Path(value)
        if (not path.is_absolute() or value.startswith(("//", "\\\\")) or "\0" in value
                or not await asyncio.to_thread(path.is_dir)):
            return {"success": False, "error": "Enter the full path to an existing local folder."}
        value = str(path)
    if underkeel_engine.ours_running() or await underkeel_engine.probe() or _pulling:
        return {"success": False, "error": "Stop Underkeel and finish any downloads before changing the model folder."}
    set_settings({"underkeel_models_dir": value})
    return {"success": True, "folder": value}


async def underkeel_models(download=False):
    """Use the installed runtime's own registry without starting a model server."""
    global _pulling
    from app.services.underkeel_engine import binary_path, launch_options
    from app.services.llm import llm_service
    exe = binary_path()
    if download and not exe:
        return {"success": False, "error": "Install Underkeel on this computer first."}
    if download and _pulling:
        return {"success": False, "error": "A download is already running."}
    from app.services.underkeel_engine import models_folder
    if download and shutil.disk_usage(models_folder() or Path.home()).free < 2 * 1024**3:
        return {"success": False, "error": "Free at least 2 GB before downloading."}
    if download:
        _pulling = True
    try:
        if exe:
            options = launch_options()
            if download:
                result = await asyncio.to_thread(subprocess.run, [exe, "pull", STARTER],
                                                 capture_output=True, timeout=900, **options)
                if result.returncode:
                    return {"success": False, "error": "Download failed. Check your connection and disk space."}
            listed = await asyncio.to_thread(subprocess.run, [exe, "list"], capture_output=True, timeout=12, **options)
            local = listed.stdout.decode("utf-8", "replace").split("BUILT-IN PULL ALIASES")[0]
            models = re.findall(r"^  (\S.*?)\s+\d+(?:\.\d+)? GB\s+", local, re.M)
            if models:
                return {"success": True, "models": list(dict.fromkeys(models))}
        status = await llm_service.get_underkeel_status(force=True)
        models = [m.get("key") if isinstance(m, dict) else m for m in status.get("models") or []]
        return {"success": True, "models": list(dict.fromkeys(m for m in models if isinstance(m, str) and m))}
    except (OSError, subprocess.TimeoutExpired):
        return {"success": False, "error": "Underkeel did not respond. Check the installation in Health."}
    finally:
        if download:
            _pulling = False


def paused():
    return settings.inference_paused


def require_enabled():
    if paused():
        raise RuntimeError(PAUSED)


def _snapshot():
    return dict(provider=settings.llm_provider, model=settings.llm_model, base_url=settings.llm_base_url)


def _remembered(provider):
    try:
        data = json.loads(get_setting("inference_last_" + provider, "{}"))
        if isinstance(data, dict) and data.get("provider") == provider:
            return {k: str(data.get(k) or "") for k in ("provider", "model", "base_url")}
    except (ValueError, TypeError):
        pass
    return {}


def view():
    from app.services import setup_wizard, model_sources, team, muse_app, grokbot_approvals, inference_policy, verification_backup
    from app.services.llm import llm_service
    from app.services.underkeel_engine import underkeel_engine, binary_path
    from app.services.model_hub import CLOUD_ENDPOINTS
    with _model_lock:
        config = setup_wizard.configuration()
        current = _snapshot()
        choices = []
        for p, label in LABELS.items():
            if p == "xod" and not config["mlx_supported"]:
                continue
            defaults = config["defaults"].get(p, {})
            if p == "underkeel":
                defaults = {"base_url": "http://127.0.0.1:11435/v1", "model": ""}
            saved = current if p == current["provider"] else _remembered(p)
            mode = "cloud" if p in CLOUD_ENDPOINTS else ("underkeel" if p == "underkeel" else "local")
            if p == "custom":
                mode = "server"
            choices.append(dict(provider=p, label=label, mode=mode, saved=bool(saved),
                                ready=llm_service._tier_key_ready(p) if p in CLOUD_ENDPOINTS else None,
                                model=(saved or defaults).get("model", ""),
                                base_url=(saved or defaults).get("base_url", "")))
        config_team = team.load()
        return {"paused": paused(), "fixed": settings.fixed_inference, "current": current, "providers": choices,
                "verification_backup": verification_backup.status(),
                "servers": [{"url": s["url"].rstrip("/") + "/v1", "name": s["name"]}
                            for s in model_sources.listing()],
                "workers": config_team["max_parallel"], "same_model": config_team["same_model_workers"],
                "team_enabled": config_team["enabled"],
                "models_folder": os.environ.get("UNDERKEEL_MODELS") or get_setting("underkeel_models_dir", ""),
                "folder_override": bool(os.environ.get("UNDERKEEL_MODELS")),
                "muse": muse_app.mode(), "grok_turbo": grokbot_approvals.turbo_mode(),
                "local_allowed": inference_policy.allowed(),
                "managed": underkeel_engine.ours_running(), "installed": bool(binary_path()),
                "chosen_by": setup_wizard.chosen_by(), "automatic": get_setting("llm_auto_model", "0") == "1"}


def _pause(value):
    with _model_lock:
        set_settings({KEY: "1" if value else "0"})
        settings.inference_paused = value


async def change(action, provider="", model="", base_url=""):
    from app.services import setup_wizard
    from app.services.model_hub import CLOUD_ENDPOINTS
    from app.services.llm import llm_service
    from app.services.underkeel_engine import underkeel_engine
    if action == "verification_backup":
        from app.services import verification_backup
        with _model_lock:
            return verification_backup.configure(provider)
    if action in ("allow_same_model", "disable_same_model"):
        from app.services import team
        team.save(same_model_workers=action == "allow_same_model")
        return {"success": True, "message": "Worker preference saved."}
    if action in ("fixed", "flexible"):
        with _model_lock:
            fixed = action == "fixed"
            set_settings({"fixed_inference": "1" if fixed else "0"})
            settings.fixed_inference = fixed
        return {"success": True, "message": "Routing updated."}
    if action == "off":
        _pause(True)
        # An adopted server can be shared with other apps. Never terminate it.
        if underkeel_engine.ours_running():
            await underkeel_engine.stop()
        if settings.llm_provider == "xod":
            from app.services.local_engine import local_engine
            await local_engine.stop()
        return {"success": True, "message": "Inference off. Approval rules are unchanged."}
    if action == "resume":
        _pause(False)
        return {"success": True, "message": "Inference resumed with the saved model."}
    if action == "restore":
        choice = _remembered(provider)
        if not choice:
            return {"success": False, "error": "Select this provider in Settings first."}
        model, base_url = choice["model"], choice["base_url"]
    elif action != "select":
        return {"success": False, "error": "Unknown engine action."}
    if provider not in LABELS:
        return {"success": False, "error": "Choose a supported provider."}
    if provider in CLOUD_ENDPOINTS and not llm_service._tier_key_ready(provider):
        return {"success": False, "error": "Connect this provider in Models first."}
    if provider in ("underkeel", "lm_studio", "ollama", "local") and base_url:
        try:
            host = urlsplit(base_url).hostname
        except ValueError:
            host = None
        if host not in ("localhost", "127.0.0.1", "::1"):
            return {"success": False, "error": "Use Saved server for a remote endpoint."}
    with _model_lock:
        old = _snapshot()
        result = setup_wizard.choose(provider, model, base_url, how="you")
        if not result.get("success"):
            return result
        updates = {KEY: "0", "llm_auto_model": "0", "fixed_inference": "1"}
        for choice in (old, _snapshot()):
            if choice["provider"] in LABELS and choice["model"]:
                updates["inference_last_" + choice["provider"]] = json.dumps(choice)
        set_settings(updates)
        settings.fixed_inference = True
        settings.inference_paused = False
    response = {"success": True, "message": "Saved " + LABELS[provider] + " for new requests."}
    if provider == "underkeel":
        try:
            loaded = await asyncio.wait_for(llm_service.load_underkeel_model(model), 100)
            if not loaded.get("success"):
                response["warning"] = loaded.get("message") or "Underkeel is selected but not loaded."
        except Exception:
            response["warning"] = "Underkeel is selected. Loading could not be confirmed. Check engine details."
    return response


async def command(text):
    """Exact person-authored controls remain available even with no model."""
    backup = re.fullmatch(r"/engine backup (off|underkeel|local|continue_underkeel|continue_local|drafts_local|drafts_underkeel)", text.strip(), re.I)
    if backup:
        result = await change("verification_backup", backup[1].lower())
        return result.get("message") or result["error"]
    workers = re.fullmatch(r"/engine workers ([1-6])", text.strip(), re.I)
    if workers:
        from app.services import team
        saved = team.save(max_parallel=int(workers[1]))
        return f"Worker limit set to {saved['max_parallel']}. New work will use this limit."
    match = re.fullmatch(r"/engine(?:\s+([a-z_]+))?", text.strip(), re.I)
    if not match:
        return None
    action = (match[1] or "status").lower()
    if action in ("check", "repair"):
        from app.services.doctor import doctor
        report = await doctor.check(apply_safe_fixes=action == "repair")
        return "\n".join(f"- {c['label']} · {c['level']} · {c['detail']}" for c in report["checks"])
    if action in ("status", "help"):
        data = view()
        choice = data["current"]
        backup = data["verification_backup"]
        backup_name = backup["provider"] or "off"
        if backup["drafts"]:
            backup_name += " (worker tasks and unsubmitted browser drafts)"
        elif backup["continue_work"]:
            backup_name += " (also continue worker tasks)"
        if backup["provider"] and not backup["active"]:
            backup_name += " (inactive)"
        names = ", ".join(p["provider"] for p in data["providers"] if p["saved"])
        return (f"Xod inference is {'off' if paused() else 'enabled'}. Saved model: "
                f"{choice['provider']} / {choice['model']}. Worker limit: {data['workers']}.\n\n"
                f"Local backup for verification: {backup_name}. Use /engine backup underkeel, /engine backup local or /engine backup off. To continue tasks with tools, use /engine backup continue_underkeel or /engine backup continue_local. Include unsubmitted browser drafts with /engine backup drafts_underkeel or /engine backup drafts_local.\n\n"
                f"Use /engine off, /engine resume or /engine followed by a saved provider ({names}). "
                "Use /engine workers 1 through 6 to set concurrency, /engine check for diagnostics "
                "or /engine repair to recover stalled work.")
    if action in ("resume", "off") or action in LABELS:
        if action == settings.llm_provider:
            action = "resume"
        result = await change(action if action in ("resume", "off") else "restore", action)
        return result.get("warning") or result.get("message") or result["error"]
    return "Use /engine status to see saved providers and controls."
