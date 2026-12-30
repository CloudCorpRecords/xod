import asyncio
from contextlib import aclosing
import sys
import os
if sys.platform == "darwin":
    _home = os.path.expanduser("~")
    _extra = [
        "/opt/homebrew/bin",
        "/opt/homebrew/sbin",
        "/usr/local/bin",
        os.path.join(_home, ".local", "bin"),
        os.path.join(_home, ".cargo", "bin"),
        "/Applications/Tailscale.app/Contents/MacOS",
    ]
    _cur = [p for p in os.environ.get("PATH", "/usr/bin:/bin:/usr/sbin:/sbin").split(":") if p]
    os.environ["PATH"] = ":".join(dict.fromkeys(_extra + _cur))
import json
import logging
import re
import httpx
from pathlib import Path
from typing import List, Dict, Any, Optional

from fastapi import FastAPI, Request, HTTPException, UploadFile, File
from fastapi.responses import HTMLResponse, StreamingResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from app.paths import DATA_DIR
from app.config import settings, update_env_variable
from app.services.trustmrr import trustmrr_client, VALID_CATEGORIES, VALID_SORTS
from app.services.you_search import you_client
from app.services.tavily_search import tavily_client
from app.services.tech_auditor import tech_auditor
from app.services.omni_search import omni_search_engine
from app.services.llm import llm_service
from app.services import inference_policy
from app.agent.researcher import AgenticResearcher

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(name)s: %(message)s")
logger = logging.getLogger("main")

app = FastAPI(title="Xod - Ultimate Researcher & TrustMRR Assistant", version="1.0.1")

# Only this machine's own UI may talk to the server. Xod can run commands, read files and edit its
# own code, so a web page open in any browser (including Xod's own) must not be able to send it
# requests: no CORS, a Host check (stops DNS rebinding) and an Origin / Sec-Fetch-Site check
# (stops cross-site requests). Tools like curl send neither header and still work.
from starlette.responses import JSONResponse  # noqa: E402

_LOCAL_HOSTS = {"127.0.0.1", "localhost", "[::1]", "::1"}


def _host_only(value: str) -> str:
    v = (value or "").strip().lower()
    if "://" in v:
        v = v.split("://", 1)[1]
    v = v.split("/", 1)[0]
    if v.startswith("["):
        return v.split("]", 1)[0] + "]"
    return v.rsplit(":", 1)[0] if v.count(":") == 1 else v


from app.services.trustmrr import TrustMRRError as _TrustMRRError


@app.exception_handler(_TrustMRRError)
async def trustmrr_error_handler(request: Request, exc: _TrustMRRError):
    """A missing or rejected TrustMRR key is a setup problem, not a crash: say what to do."""
    missing = "missing" in str(exc).lower()
    return JSONResponse(status_code=400 if missing else 502,
                        content={"success": False, "needs_key": missing, "error": str(exc)})


@app.middleware("http")
async def local_only_guard(request, call_next):
    # Single remote-reachable exception: Agora ConvoAI Custom LLM webhook over an ephemeral
    # tunnel. The endpoint itself strictly requires a per-session 32-byte cryptographic Bearer
    # token checked with hmac.compare_digest; every other Xod route stays localhost-only.
    if request.method == "POST" and request.url.path == "/api/agora/v1/chat/completions":
        return await call_next(request)
    if _host_only(request.headers.get("host", "")) not in _LOCAL_HOSTS:
        return JSONResponse({"detail": "Xod only answers on localhost."}, status_code=403)
    from app.services import previews as _previews
    if request.method in ("GET", "HEAD") and request.url.path.startswith(_previews.PREFIX):
        # A sandboxed preview page (opaque origin) loading its own files; nothing else is reachable here.
        return await call_next(request)
    _previews.SERVER_BASE = "http://" + request.headers.get("host", "127.0.0.1:8000")
    origin = request.headers.get("origin")
    own = request.headers.get("host", "").lower()
    if origin and origin != "null" and origin.lower().split("://", 1)[-1].rstrip("/") != own:
        return JSONResponse({"detail": "Cross-site request blocked."}, status_code=403)
    # One exception: a sign-in provider sends the browser back to /oauth/callback from its own site.
    # That page only completes a sign-in Xod itself started, matched by a random one-time state.
    oauth_return = request.method == "GET" and request.url.path == "/oauth/callback" and not origin
    if (origin == "null" or request.headers.get("sec-fetch-site") == "cross-site") and not oauth_return:
        return JSONResponse({"detail": "Cross-site request blocked."}, status_code=403)
    response = await call_next(request)
    try:   # the activity timer (services/liveness.py): a request came through and was processed
        from app.services import liveness
        # The ledger is advisory. Coalesce requests while one disk write is
        # outstanding; a slow drive must not hold up the HTTP response.
        pending = getattr(request.app.state, "activity_write", None)
        if pending is None or pending.done():
            request.app.state.activity_write = asyncio.create_task(
                asyncio.to_thread(liveness.touch, "request", request.url.path))
    except Exception:
        pass
    for k, v in _SECURITY_HEADERS.items():
        response.headers.setdefault(k, v)
    return response


# Second line of defence if something slips past the sanitizer: the page may only run its own
# scripts and talk to this server. Images and video may come from anywhere (research results).
_SECURITY_HEADERS = {
    "Content-Security-Policy": "; ".join([
        "default-src 'self'",
        "script-src 'self' 'unsafe-inline'",        # the UI uses inline onclick handlers
        "style-src 'self' 'unsafe-inline'",
        "img-src 'self' data: blob: https: http:",
        "media-src 'self' data: blob: https:",
        "font-src 'self' data:",
        "connect-src 'self' https://*.agora.io wss://*.agora.io wss://*.agora.io:* https://*.sd-rtn.com wss://*.sd-rtn.com wss://*.sd-rtn.com:* https://*.edge.agora.io wss://*.edge.agora.io wss://*.edge.agora.io:* https://*.edge.sd-rtn.com wss://*.edge.sd-rtn.com wss://*.edge.sd-rtn.com:*",
        "object-src 'none'",
        "frame-src 'self'",                          # the preview pane (sandboxed, see services/previews.py)
        "base-uri 'self'",
        "form-action 'self'",
        "frame-ancestors 'none'",
    ]),
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "no-referrer",
}

BASE_DIR = Path(__file__).resolve().parent
STATIC_DIR = BASE_DIR / "static"

# Static files mount
app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")

MEDIA_DIR = DATA_DIR / "media_studio"
MEDIA_DIR.mkdir(parents=True, exist_ok=True)
app.mount("/media", StaticFiles(directory=str(MEDIA_DIR)), name="media")
REPORTS_DIR = DATA_DIR / "reports"
REPORTS_DIR.mkdir(parents=True, exist_ok=True)
app.mount("/reports", StaticFiles(directory=str(REPORTS_DIR)), name="reports")

# Living Look packs (services/looks.py): pack assets are data in the data folder.
LOOKS_DIR = DATA_DIR / "looks"
LOOKS_DIR.mkdir(parents=True, exist_ok=True)
app.mount("/looks", StaticFiles(directory=str(LOOKS_DIR)), name="looks")

from app.services.storage import (
    init_db,
    create_session,
    list_sessions,
    get_session,
    update_session,
    delete_session,
    add_message,
    get_message,
    get_session_messages,
    list_entities,
    get_entity,
    search_entities,
    update_entity_enrichment,
    get_entity_relationships,
    add_or_update_relationship
)
from app.services.community_intel import community_intel_service
from app.services.github_auditor import github_auditor_service
from app.services.dns_inspector import dns_inspector_service
from app.services.surface_explorer import surface_explorer_service
from app.services.subdomain_recon import subdomain_recon_service
from app.services.talent_intel import talent_intel_service
from app.services.package_auditor import package_auditor_service
from app.services.sec_edgar import sec_edgar_service
from app.services.ip_intel import ip_intel_service
from app.services.traffic_intel import traffic_intel_service
from app.services.trend_intel import trend_intel_service
from app.services.roadmap import get_project_roadmap
from app.services.email_intel import email_intel_service
from app.services.funding_intel import funding_intel_service
from app.services.project_storage import project_storage_service
from app.services.filesystem import filesystem_service
from app.services.browser_sandbox import browser_sandbox_service
from app.services.system_control import system_control_service
from app.services.creator_intel import creator_intel_service
from app.services.youtube_client import youtube_client
from app.services.media_model_manager import media_model_manager
from app.services.memory_service import memory_service


class ChatRequest(BaseModel):
    fireworks_model: Optional[str] = None  # Per-turn comparison on an already configured Fireworks account.
    messages: List[Dict[str, Any]]
    route: Optional[str] = None   # "cloud": run this turn on the stronger cloud model (llm_routing)
    persona: Optional[str] = "ultimate_researcher"
    session_id: Optional[str] = None
    active_workspace_path: Optional[str] = None
    attached_document: Optional[Dict[str, Any]] = None
    voice: Optional[bool] = None   # asked out loud in a conversation: answer in a spoken style
    source: Optional[str] = None   # "phone": sent from the paired phone app (phone_api); tags the chat and what it learns

class CreateSessionRequest(BaseModel):
    title: Optional[str] = "New Research Session"
    persona: Optional[str] = "ultimate_researcher"

class UpdateSessionRequest(BaseModel):
    title: Optional[str] = None
    persona: Optional[str] = None

def auto_model_enabled() -> bool:
    from app.services import auto_model
    return auto_model.auto_enabled()


class ConfigUpdateRequest(BaseModel):
    trustmrr_api_key: Optional[str] = None
    you_api_key: Optional[str] = None
    youtube_api_key: Optional[str] = None
    llm_provider: Optional[str] = None
    llm_base_url: Optional[str] = None
    llm_model: Optional[str] = None
    llm_auto_model: Optional[bool] = None
    allow_local_inference: Optional[bool] = None
    openai_api_key: Optional[str] = None
    anthropic_api_key: Optional[str] = None
    gemini_api_key: Optional[str] = None
    groq_api_key: Optional[str] = None
    openrouter_api_key: Optional[str] = None
    fireworks_api_key: Optional[str] = None
    tavily_api_key: Optional[str] = None
    huggingface_token: Optional[str] = None
    agora_app_id: Optional[str] = None
    agora_app_certificate: Optional[str] = None
    agora_customer_id: Optional[str] = None
    agora_customer_secret: Optional[str] = None
    agora_tree_inbox_ssh: Optional[str] = None
    agora_tree_inbox_dir: Optional[str] = None

@app.get("/", response_class=HTMLResponse)
async def serve_index():
    index_file = STATIC_DIR / "index.html"
    if not index_file.exists():
        raise HTTPException(status_code=404, detail="index.html not found")

    # Each script and stylesheet gets ?v=<its file's change time>, so a changed file is always fetched fresh
    # (after an update, or an edit) and an unchanged one stays cached. No version to bump by hand.
    def stamp(m: "re.Match") -> str:
        try:
            return f"{m.group(1)}?v={int((STATIC_DIR / m.group(2)).stat().st_mtime)}"
        except OSError:
            return m.group(0)
    return re.sub(r'(/static/([^"?\s]+\.(?:js|css)))\?v=[\w.-]+', stamp, index_file.read_text(encoding="utf-8"))

@app.get("/api/sessions")
async def get_sessions():
    """Returns list of all saved research sessions."""
    return {"sessions": list_sessions()}

@app.post("/api/sessions")
async def create_new_session(req: CreateSessionRequest):
    """Creates a new persistent research session."""
    session = create_session(title=req.title or "New Research Session", persona=req.persona or "ultimate_researcher")
    return session

@app.get("/api/sessions/{session_id}")
async def get_session_detail(session_id: str):
    """Returns session info and its full message history."""
    session = get_session(session_id)
    if not session:
        raise HTTPException(status_code=404, detail="Session not found")
    messages = get_session_messages(session_id)
    return {"session": session, "messages": messages}

@app.patch("/api/sessions/{session_id}")
async def update_session_endpoint(session_id: str, req: UpdateSessionRequest):
    """Updates session title or persona."""
    update_session(session_id, title=req.title, persona=req.persona)
    return {"status": "success"}

@app.delete("/api/sessions/{session_id}")
async def delete_session_endpoint(session_id: str):
    """Deletes a session and its saved messages."""
    delete_session(session_id)
    return {"status": "success"}

@app.get("/api/messages/{message_id}/trace")
async def get_message_trace(message_id: str):
    """Returns deep observability trace and tool payloads for a specific assistant message."""
    msg = get_message(message_id)
    if not msg:
        raise HTTPException(status_code=404, detail="Message not found")
    
    content = msg.get("content") or ""
    reasoning = msg.get("reasoning") or ""
    tools = msg.get("tool_events") or []
    
    char_count = len(content) + len(reasoning)
    approx_tokens = int(char_count / 3.8) if char_count > 0 else 0
    
    # Extract swarm intelligence if present
    is_swarm = False
    swarm_plan = None
    swarm_results = []
    subagent_tool_calls = []
    all_tools = []

    if isinstance(tools, list):
        for ev in tools:
            ev_type = ev.get("type")
            if ev_type == "swarm_plan":
                is_swarm = True
                swarm_plan = ev
            elif ev_type == "swarm_complete":
                is_swarm = True
                swarm_results = ev.get("results", [])
            elif ev_type in ("tool_call", "subagent_tool_call"):
                t_name = ev.get("name") or ev.get("tool") or "unknown"
                all_tools.append(t_name)
                if ev_type == "subagent_tool_call":
                    subagent_tool_calls.append(ev)
            elif ev_type == "tool_result":
                t_name = ev.get("name") or ev.get("tool") or "unknown"
                if t_name not in all_tools:
                    all_tools.append(t_name)

    return {
        "message": msg,
        "metrics": {
            "model": settings.llm_model,
            "provider": settings.llm_provider,
            "reasoning_chars": len(reasoning),
            "content_chars": len(content),
            "estimated_tokens": approx_tokens,
            "tool_count": len(all_tools),
            "tools_used": all_tools,
            "is_swarm": is_swarm,
            "subagents_count": len(swarm_plan.get("subagents", [])) if swarm_plan else len(swarm_results),
            "subagent_tools_count": len(subagent_tool_calls),
            "swarm_plan": swarm_plan,
            "swarm_results": swarm_results
        }
    }

@app.get("/api/sessions/{session_id}/trace")
async def get_session_trace(session_id: str):
    """Returns the full execution trace and telemetry breakdown across all messages in a session."""
    session = get_session(session_id)
    if not session:
        raise HTTPException(status_code=404, detail="Session not found")
    messages = get_session_messages(session_id)
    
    total_tools = 0
    all_tools_used = []
    total_reasoning_chars = 0
    total_content_chars = 0
    turn_traces = []
    
    for m in messages:
        t_events = m.get("tool_events") or []
        reasoning = m.get("reasoning") or ""
        content = m.get("content") or ""
        
        t_count = len(t_events) if isinstance(t_events, list) else 0
        total_tools += t_count
        total_reasoning_chars += len(reasoning)
        total_content_chars += len(content)
        
        if isinstance(t_events, list):
            for t in t_events:
                t_name = t.get("tool") or t.get("name") or "unknown"
                all_tools_used.append(t_name)
        
        turn_traces.append({
            "id": m.get("id"),
            "role": m.get("role"),
            "created_at": m.get("created_at"),
            "has_reasoning": bool(reasoning),
            "reasoning_chars": len(reasoning),
            "content_chars": len(content),
            "tool_count": t_count,
            "tools": t_events
        })
    
    approx_tokens = int((total_reasoning_chars + total_content_chars) / 3.8)
    
    return {
        "session": session,
        "metrics": {
            "model": settings.llm_model,
            "provider": settings.llm_provider,
            "total_messages": len(messages),
            "total_tools": total_tools,
            "tools_breakdown": {t: all_tools_used.count(t) for t in set(all_tools_used)},
            "estimated_tokens": approx_tokens,
            "total_reasoning_chars": total_reasoning_chars,
            "total_content_chars": total_content_chars
        },
        "turns": turn_traces
    }

# --------------------------------------------------------------
# Saved website logins (passwords stay in the macOS Keychain)
# --------------------------------------------------------------
class SaveLoginRequest(BaseModel):
    site: str
    username: str
    password: str


@app.get("/api/vault/logins")
async def list_saved_logins():
    from app.services import credential_vault
    return {"logins": credential_vault.list_logins()}


@app.post("/api/vault/logins")
async def save_saved_login(req: SaveLoginRequest):
    from app.services import credential_vault
    try:
        return {"success": True, **credential_vault.save_login(req.site, req.username, req.password, source="added by you")}
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))


@app.delete("/api/vault/logins/{site:path}")
async def delete_saved_login(site: str):
    from app.services import credential_vault
    return {"success": credential_vault.delete_login(site)}


# 1Password (services/onepassword.py): API keys as op:// references, and website logins from 1Password.
class OnePasswordLink(BaseModel):
    name: str
    reference: str


class OnePasswordLogins(BaseModel):
    on: bool


def _op_call(fn, *args):
    from app.services import onepassword
    try:
        return fn(*args)
    except onepassword.OnePasswordError as e:
        return {"success": False, "error": str(e)}


@app.get("/api/1password")
async def onepassword_status():
    from app.services import onepassword
    return await asyncio.to_thread(onepassword.status)


@app.post("/api/1password/connect")
async def onepassword_connect():
    from app.services import onepassword
    return await asyncio.to_thread(_op_call, onepassword.connect)


@app.post("/api/1password/disconnect")
async def onepassword_disconnect():
    from app.services import onepassword
    return onepassword.disconnect()


@app.post("/api/1password/logins")
async def onepassword_logins(req: OnePasswordLogins):
    from app.services import onepassword
    return onepassword.set_logins(req.on)


@app.get("/api/1password/items")
async def onepassword_items(q: str = ""):
    from app.services import onepassword
    res = await asyncio.to_thread(_op_call, onepassword.items, q)
    return res if isinstance(res, dict) else {"success": True, "items": res}


@app.get("/api/1password/items/{item_id}/fields")
async def onepassword_fields(item_id: str):
    from app.services import onepassword
    res = await asyncio.to_thread(_op_call, onepassword.fields, item_id)
    return res if isinstance(res, dict) else {"success": True, "fields": res}


@app.post("/api/1password/link")
async def onepassword_link(req: OnePasswordLink):
    """Uses a 1Password field for one of Xod's API keys: the vault keeps the op:// reference, not the key."""
    from app.services import onepassword, secret_store
    from app.config import update_env_variable, settings
    if not secret_store.is_secret(req.name) or not onepassword.is_reference(req.reference):
        raise HTTPException(status_code=400, detail="Pick one of Xod's keys and a 1Password field.")
    value = await asyncio.to_thread(onepassword.read, req.reference)
    if not value:
        return {"success": False, "error": "1Password didn't hand over that field. Is 1Password unlocked?"}
    field = secret_store.canonical(req.name)
    update_env_variable(field, req.reference)
    setattr(settings, field, value)        # in use now; the vault keeps only the reference
    return {"success": True, "name": field, "masked": secret_store.mask(req.reference)}


@app.get("/api/secrets")
async def secrets_list():
    """Which keys are saved (masked), and which come from 1Password."""
    from app.config import maybe_heal_secrets
    await asyncio.to_thread(maybe_heal_secrets)   # keep the settings snapshot in step with the live vault read below
    from app.services import secret_store
    return {"keys": await asyncio.to_thread(secret_store.status), **secret_store.health()}


# --------------------------------------------------------------
# Task inbox: jobs that run in the background (see services/task_queue.py)
# --------------------------------------------------------------
class NewTaskRequest(BaseModel):
    active_workspace_path: Optional[str] = None
    request: str
    external_ref: Optional[str] = None     # another agent's id for this task, kept for matching (a later Xod-Tree sync)
    origin: Optional[str] = None          # "user" for real work; scratch/test/proving for Playground jobs


class TaskAnswerRequest(BaseModel):
    text: str


@app.get("/api/tasks")
async def list_tasks():
    return await asyncio.to_thread(_task_snapshot)


def _task_snapshot():
    from app.services.task_queue import task_queue
    from app.services import orchestrator
    tasks = task_queue.list()
    for t in tasks:
        if t.get("mode") == "stepwise":
            # The inbox as it stands: a queued steer is shown as queued, never as applied.
            t["steers"] = [{k: s[k] for k in ("id", "kind", "body", "state", "applied_note", "created_at", "applied_at")}
                           for s in orchestrator.inbox(t["id"])[-6:]]
    return {"tasks": tasks, "counts": task_queue.counts()}


@app.get("/api/tasks/counts")
async def task_counts():
    """How many tasks are waiting, working, queued… (the desktop app's tray shows it)."""
    from app.services.task_queue import task_queue
    return await asyncio.to_thread(task_queue.counts)


@app.get("/api/tasks/{task_id}")
async def get_task(task_id: str):
    """Fetch a single task by id (with its recent steers if stepwise)."""
    from app.services.task_queue import task_queue
    from app.services import orchestrator
    t = task_queue.get(task_id)
    if not t:
        raise HTTPException(status_code=404, detail="No such task")
    if t.get("mode") == "stepwise":
        t["steers"] = [
            {k: s[k] for k in ("id", "kind", "body", "state", "applied_note", "created_at", "applied_at")}
            for s in orchestrator.inbox(t["id"])[-6:]
        ]
    return {"success": True, "task": t}


@app.post("/api/tasks")
async def create_task(req: NewTaskRequest):
    from app.services.task_queue import task_queue
    try:
        from app.services.orchestrator import requests_fleet
        origin = req.origin or "user"
        mode = "stepwise" if origin == "user" and requests_fleet(req.request) else None
        return {"success": True, "task": task_queue.create(req.request, origin=origin, mode=mode, active_workspace_path=req.active_workspace_path)}
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))


class SteerRequest(BaseModel):
    kind: str
    body: str = ""
    now: bool = False


@app.post("/api/orchestrator/tasks")
async def orchestrator_submit(req: NewTaskRequest):
    """Starts an orchestrated task (services/orchestrator.py) and returns its ack at once:
    the task id and the scope, before anything has run."""
    from app.services import orchestrator
    try:
        return {"success": True, "ack": orchestrator.submit(req.request, external_ref=req.external_ref, active_workspace_path=req.active_workspace_path)}
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))


@app.post("/api/tasks/{task_id}/steer")
async def steer_task(task_id: str, req: SteerRequest):
    """Pause, resume, steer, redirect, cancel or note: queued in the task's inbox, applied by its loop."""
    from app.services import orchestrator
    return orchestrator.steer(task_id, req.kind, req.body, source="user", now=req.now)


@app.get("/api/workers")
async def list_workers_api(parent: Optional[str] = None):
    """Workers and coordinators with honest states (running, quiet, done, failed, interrupted)."""
    from app.services import workers
    return {"workers": workers.list_workers(parent)}


class WorkerSteerRequest(BaseModel):
    body: str = ""
    now: bool = False
    kind: str = "steer"


@app.post("/api/workers/{worker_id}/steer")
async def steer_worker(worker_id: str, req: WorkerSteerRequest):
    from app.services import workers
    return workers.steer(worker_id, req.body, now=req.now, source="user", kind=req.kind)


if os.environ.get("XOD_TEST_HOOKS") == "1":
    # Acceptance-test hooks: only on a dev instance started with XOD_TEST_HOOKS=1.
    class _TestSpawn(BaseModel):
        parent: str = "acceptance"
        jobs: List[Dict[str, Any]]

    @app.post("/api/test/workers/spawn")
    async def _test_spawn_workers(req: _TestSpawn):
        from app.services import workers
        return {"ids": [workers.spawn(req.parent, j["task"], needs=j.get("needs")) for j in req.jobs]}

    @app.post("/api/test/workers/{worker_id}/freeze")
    async def _test_freeze_worker(worker_id: str, on: bool = True):
        from app.services import workers
        (workers._frozen.add if on else workers._frozen.discard)(worker_id)
        return {"frozen": sorted(workers._frozen)}

    @app.post("/api/test/workers/watchdog")
    async def _test_worker_watchdog(stall_sec: float, stop_sec: float):
        from app.services import workers
        return await workers.run_watchdog(stall_sec=stall_sec, stop_sec=stop_sec)

    class _TestScripted(BaseModel):
        request: str
        tool: str
        args: Dict[str, Any]

    @app.post("/api/test/scripted_task")
    async def _test_scripted_task(req: _TestScripted):
        """An orchestrated task whose one step is a scripted tool call (the model is not asked)."""
        from app.services import orchestrator
        ack = orchestrator.submit(req.request)
        orchestrator.SCRIPTED[ack["task_id"]] = [(req.tool, req.args)]
        c = orchestrator._conn()
        c.execute("UPDATE tasks SET plan_json = ?, plan_version = 1 WHERE id = ?",
                  (json.dumps({"items": [orchestrator._item(req.request)], "instructions": []}), ack["task_id"]))
        c.commit()
        c.close()
        return {"ack": ack}

    @app.post("/api/test/workers/{worker_id}/kill")
    async def _test_kill_worker(worker_id: str):
        """A worker that dies without cleaning up: its run is cancelled, its claims are NOT released
        (the heartbeat simply stops), exactly like a crashed holder."""
        from app.services import workers, resources
        run = workers._runs.get(worker_id)
        orig = resources.release_holder
        resources.release_holder = lambda holder: 0
        try:
            if run is not None:
                run.cancel()
                try:
                    await run
                except BaseException:
                    pass
        finally:
            resources.release_holder = orig
        return {"killed": worker_id}


class DesktopActivity(BaseModel):
    sleeping: bool


@app.post("/api/mode/activity")
async def desktop_activity(req: DesktopActivity):
    from app.services import run_mode
    run_mode.desktop_state(req.sleeping)
    return {"background_active": run_mode.background_active()}


class ModeChange(BaseModel):
    background: Optional[bool] = None
    light_background: Optional[bool] = None
    told_background: Optional[bool] = None
    headless: Optional[bool] = None
    lightweight: Optional[bool] = None


@app.get("/api/mode")
async def get_run_mode():
    """The headless / lightweight switch (shared with the desktop tray and `xod mode`)."""
    from app.services import run_mode
    return run_mode.server_status()


@app.post("/api/mode")
async def set_run_mode(req: ModeChange):
    from app.services import run_mode
    run_mode.set(headless=req.headless, lightweight=req.lightweight, background=req.background,
                 light_background=req.light_background, told_background=req.told_background)
    return run_mode.server_status()


@app.get("/api/resources")
async def resources_status():
    from app.services import resources
    return {"resources": resources.status()}


@app.get("/api/tasks/{task_id}/plan")
async def task_plan(task_id: str):
    from app.services import orchestrator
    from app.services.task_queue import task_queue
    t = task_queue.get(task_id)
    if not t:
        raise HTTPException(status_code=404, detail="No such task")
    return {**orchestrator.public_plan(task_id), "status": t["status"], "now": t.get("now"),
            "last_progress_at": t.get("last_progress_at"), "result": t.get("result")}


@app.post("/api/tasks/{task_id}/approve")
async def approve_task(task_id: str):
    from app.services.task_queue import task_queue
    return task_queue.approve(task_id)


@app.post("/api/tasks/{task_id}/answer")
async def answer_task(task_id: str, req: TaskAnswerRequest):
    from app.services.task_queue import task_queue
    return task_queue.answer(task_id, req.text)


@app.post("/api/tasks/{task_id}/retry")
async def retry_task(task_id: str):
    from app.services.task_queue import task_queue
    return task_queue.retry(task_id)


@app.post("/api/tasks/{task_id}/cancel")
async def cancel_task(task_id: str):
    from app.services.task_queue import task_queue
    return await task_queue.cancel(task_id)


@app.delete("/api/tasks/{task_id}")
async def delete_task(task_id: str):
    from app.services.task_queue import task_queue
    return {"success": task_queue.delete(task_id)}


@app.get("/api/tasks/{task_id}/screenshot")
async def task_screenshot(task_id: str):
    from fastapi.responses import FileResponse
    from app.services.task_queue import task_queue
    path = task_queue.screenshot_path(task_id)
    if not path:
        raise HTTPException(status_code=404, detail="No screenshot")
    return FileResponse(path, media_type="image/jpeg", headers={"Cache-Control": "no-store"})


@app.post("/api/tasks/{task_id}/show")
async def show_task_page(task_id: str):
    """Brings a task's own tab to the front (e.g. to clear a bot check with Take Over)."""
    from app.services.task_queue import task_queue
    from app.services.browser_sandbox import browser_sandbox_service as sb
    t = task_queue.get(task_id)
    if not t or not t.get("tab_id"):
        return {"success": False, "error": "This task has no open page."}
    draft_url = (t.get("mission_json") or {}).get("draft_url")
    if not draft_url:
        return await sb.manage_tabs("switch", target_id=t["tab_id"])
    busy = {"success": False, "error": "The browser is working on another task. Try again when it pauses."}
    missing = {"success": False, "error": "The original draft page is no longer available."}
    if sb._mission_lock is None:
        return missing
    if sb._mission_lock.locked():
        return busy
    async with sb._mission_lock:
        if sb.claimed_tab_id and sb.claimed_tab_id != t["tab_id"]:
            return busy
        pages = (await sb.manage_tabs("list")).get("tabs", [])
        if not any(p["id"] == t["tab_id"] and p.get("url") == draft_url for p in pages):
            return missing
        result = await sb.manage_tabs("switch", target_id=t["tab_id"])
        if not result.get("success") or sb.current_url != draft_url or sb.active_tab_id != t["tab_id"]:
            return missing
        return result


# --------------------------------------------------------------
# Missions: the parent orchestrator (see services/missions.py)
# --------------------------------------------------------------
class NewMissionRequest(BaseModel):
    active_workspace_path: Optional[str] = None
    goal: str
    continue_on_failure: bool = False
    origin: Optional[str] = None          # "user" for real work; scratch/test/proving for Playground jobs


@app.post("/api/missions")
async def create_mission(req: NewMissionRequest):
    from app.services import missions
    try:
        return {"success": True, "mission": missions.create_mission(req.goal, req.continue_on_failure, origin=req.origin or "user", active_workspace_path=req.active_workspace_path)}
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))


class MissionPlanRequest(BaseModel):
    goal: str


@app.post("/api/missions/plan")
async def preview_mission_plan(req: MissionPlanRequest):
    """The plan for a goal, as plain step titles, without starting
    anything (Phase 1: the one composer shows this before a big or
    sensitive job runs)."""
    from app.services import missions
    try:
        return {"success": True, **await missions.preview_plan(req.goal)}
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except missions.PlanRejected as e:
        return {"success": False, "error": "Xod couldn't plan that one yet.", "problems": e.problems}


@app.get("/api/missions")
async def list_missions():
    from app.services import missions
    return {"missions": missions.list_missions()}


@app.get("/api/missions/counts")
async def missions_counts():
    from app.services import missions
    return await asyncio.to_thread(missions.mission_counts)


@app.get("/api/missions/{mission_id}")
async def get_mission(mission_id: str):
    from app.services import missions
    m = missions.get_mission(mission_id)
    if not m:
        raise HTTPException(status_code=404, detail="No such mission")
    return {"mission": m}


@app.get("/api/missions/{mission_id}/report")
async def get_mission_report(mission_id: str):
    from app.services import missions
    if not missions.get_mission(mission_id):
        raise HTTPException(status_code=404, detail="No such mission")
    report = missions.get_report(mission_id)
    if report is None:
        raise HTTPException(status_code=409, detail="This mission has not finished yet")
    return {"report": report}


# ------------------------------------------------------------------ Agora Voice Brief (local-first BYOK)
class VoiceBriefStartRequest(BaseModel):
    channel_name: str
    agent_uid: int
    user_uid: int
    preset: str = "call"
    instructions: Optional[str] = None
    greeting: Optional[str] = None
    output_audio_codec: Optional[str] = None


class VoiceBriefStopRequest(BaseModel):
    agent_id: str


class VoiceBriefLaunchRequest(BaseModel):
    continue_on_failure: bool = True


@app.get("/api/voice-brief/status")
async def voice_brief_status():
    from app.services import agora_voice
    return {
        "configured": agora_voice.is_configured(),
        "active": agora_voice.agora_voice_service.active_sessions(),
        "briefs": agora_voice.list_briefs(limit=20),
        "muse": agora_voice.get_connected_muse_info(),
    }


@app.get("/api/voice-brief/config")
async def voice_brief_config(channel: Optional[str] = None, uid: Optional[int] = None):
    from app.services import agora_voice
    try:
        data = agora_voice.agora_voice_service.generate_client_config(channel=channel, uid=uid)
        return {"success": True, "data": data}
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))


@app.post("/api/voice-brief/start")
async def voice_brief_start(req: VoiceBriefStartRequest):
    from app.services import agora_voice
    try:
        result = await agora_voice.agora_voice_service.start_session(
            channel_name=req.channel_name,
            agent_uid=req.agent_uid,
            user_uid=req.user_uid,
            preset=req.preset,
            instructions=req.instructions,
            greeting=req.greeting,
            output_audio_codec=req.output_audio_codec,
        )
        return {"success": True, "data": result}
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except RuntimeError as e:
        raise HTTPException(status_code=502, detail=str(e))


@app.post("/api/voice-brief/stop")
async def voice_brief_stop(req: VoiceBriefStopRequest):
    from app.services import agora_voice
    try:
        result = await agora_voice.agora_voice_service.stop_session(req.agent_id)
        return {"success": True, "data": result}
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))


@app.get("/api/voice-brief/briefs")
async def voice_brief_list(limit: int = 20):
    from app.services import agora_voice
    return {"briefs": agora_voice.list_briefs(limit=limit)}


@app.post("/api/voice-brief/briefs/{brief_id}/launch")
async def voice_brief_launch(brief_id: str, req: Optional[VoiceBriefLaunchRequest] = None):
    from app.services import agora_voice
    try:
        out = agora_voice.launch_brief_as_mission(
            brief_id,
            continue_on_failure=req.continue_on_failure if req else True,
        )
        return {"success": True, **out}
    except ValueError as e:
        raise HTTPException(status_code=404, detail=str(e))


@app.post("/api/voice-brief/briefs/{brief_id}/dismiss")
async def voice_brief_dismiss(brief_id: str):
    from app.services import agora_voice
    ok = agora_voice.dismiss_brief(brief_id)
    return {"success": ok}


# ------------------------------------------------------------------ Desktop Quick Actions (shared with phone_api)

class DesktopChromeFocusRequest(BaseModel):
    query: Optional[str] = None
    window: Optional[int] = None
    tab: Optional[int] = None


class DesktopOpenUrlRequest(BaseModel):
    url: str


class DesktopLaunchAppRequest(BaseModel):
    app: str


@app.get("/api/desktop/chrome-tabs")
async def desktop_chrome_tabs_endpoint():
    from app.services import phone_api
    return await asyncio.to_thread(phone_api._desktop_chrome_tabs, {})


@app.post("/api/desktop/chrome-focus")
async def desktop_chrome_focus_endpoint(req: DesktopChromeFocusRequest):
    from app.services import phone_api
    try:
        return await asyncio.to_thread(phone_api._desktop_chrome_focus, req.model_dump(exclude_none=True))
    except phone_api.ApiError as e:
        raise HTTPException(status_code=400, detail=str(e))


@app.post("/api/desktop/open-url")
async def desktop_open_url_endpoint(req: DesktopOpenUrlRequest):
    from app.services import phone_api
    try:
        return await asyncio.to_thread(phone_api._desktop_open_url, {"url": req.url})
    except phone_api.ApiError as e:
        raise HTTPException(status_code=400, detail=str(e))


@app.post("/api/desktop/launch-app")
async def desktop_launch_app_endpoint(req: DesktopLaunchAppRequest):
    from app.services import phone_api
    try:
        return await asyncio.to_thread(phone_api._desktop_launch_app, {"app": req.app})
    except phone_api.ApiError as e:
        raise HTTPException(status_code=400, detail=str(e))


class DesktopChromeReadRequest(BaseModel):
    query: Optional[str] = None
    window: Optional[int] = None
    tab: Optional[int] = None
    max_chars: int = 8000


class DesktopPermissionPaneRequest(BaseModel):
    pane: str


class ControlCenterSettingsRequest(BaseModel):
    smart_mcp_routing: Optional[bool] = None
    prefer_live_chrome: Optional[bool] = None


@app.post("/api/desktop/chrome-read")
async def desktop_chrome_read_endpoint(req: DesktopChromeReadRequest):
    from app.services import desktop
    return await asyncio.to_thread(desktop.chrome_read_tab, req.query or "", req.window, req.tab, req.max_chars)


@app.post("/api/desktop/open-permissions")
async def desktop_open_permissions_endpoint(req: DesktopPermissionPaneRequest):
    from app.services import control_center
    return await asyncio.to_thread(control_center.open_mac_permission_pane, req.pane)


@app.get("/api/control-center")
async def control_center_endpoint():
    from app.services import control_center
    return await asyncio.to_thread(control_center.snapshot)


@app.post("/api/control-center/settings")
async def control_center_settings_endpoint(req: ControlCenterSettingsRequest):
    from app.services.storage import set_setting
    if req.smart_mcp_routing is not None:
        set_setting("smart_mcp_routing", "1" if req.smart_mcp_routing else "0")
    if req.prefer_live_chrome is not None:
        set_setting("prefer_live_chrome", "1" if req.prefer_live_chrome else "0")
    from app.services import control_center
    return await asyncio.to_thread(control_center.snapshot)


class TrainingVaultExportRequest(BaseModel):
    dest_dir: Optional[str] = ""
    scrub_pii: bool = True


@app.get("/api/training-vault/status")
async def training_vault_status_endpoint():
    from app.services import training_vault
    return await asyncio.to_thread(training_vault.status)


@app.post("/api/training-vault/export")
async def training_vault_export_endpoint(req: TrainingVaultExportRequest):
    from app.services import training_vault
    return await asyncio.to_thread(training_vault.export_vault, req.dest_dir or "", bool(req.scrub_pii))


@app.get("/api/checkpoints")
async def checkpoints_list_endpoint(limit: int = 25):
    from app.services import checkpoints
    return {"checkpoints": await asyncio.to_thread(checkpoints.list_checkpoints, limit)}


@app.post("/api/checkpoints/{checkpoint_id}/undo")
async def checkpoints_undo_endpoint(checkpoint_id: str):
    from app.services import checkpoints
    return await asyncio.to_thread(checkpoints.undo_checkpoint, checkpoint_id)


class TerminalInstallRequest(BaseModel):
    tool_name: str
    manager: Optional[str] = "auto"


@app.get("/api/terminal/toolchain")
async def terminal_toolchain_endpoint():
    from app.services import terminal_pro
    return await asyncio.to_thread(terminal_pro.toolchain_status)


@app.post("/api/terminal/install")
async def terminal_install_endpoint(req: TerminalInstallRequest):
    from app.services import terminal_pro
    return await terminal_pro.install_cli_tool(req.tool_name, req.manager or "auto")


@app.get("/api/terminal/pty")
async def terminal_pty_list_endpoint():
    from app.services import terminal_pro
    return {"sessions": await asyncio.to_thread(terminal_pro.pty_manager.list)}


class SuperpowerInstallRequest(BaseModel):
    power_id: str


class TailscaleActionRequest(BaseModel):
    action: str


@app.get("/api/superpowers")
async def superpowers_status_endpoint():
    from app.services import superpowers
    return await asyncio.to_thread(superpowers.status)


@app.post("/api/superpowers/install")
async def superpowers_install_endpoint(req: SuperpowerInstallRequest):
    from app.services import superpowers
    return await superpowers.install_superpower(req.power_id)


@app.post("/api/superpowers/tailscale")
async def superpowers_tailscale_endpoint(req: TailscaleActionRequest):
    from app.services import superpowers
    return await asyncio.to_thread(superpowers.tailscale_action, req.action)


@app.get("/api/remote-devices")
async def remote_devices_list_endpoint():
    from app.services import remote_devices
    return await asyncio.to_thread(remote_devices.list_devices)


@app.get("/api/home-device")
async def home_device_get_endpoint():
    from app.services import remote_devices
    return await asyncio.to_thread(remote_devices.get_home_device)


@app.post("/api/home-device")
async def home_device_set_endpoint(request: Request):
    from app.services import remote_devices
    body = await request.json()
    device = str((body or {}).get("device") or "").strip()
    return await asyncio.to_thread(remote_devices.set_home_device, device)


@app.get("/api/xod-infra/status")
async def xod_infra_status_endpoint():
    from app.services import xod_infra_bridge
    return await asyncio.to_thread(xod_infra_bridge.status)


@app.post("/api/xod-infra/tune")
async def xod_infra_tune_endpoint():
    from app.services import xod_infra_bridge
    return await asyncio.to_thread(xod_infra_bridge.tune_ollama)


@app.post("/api/xod-infra/benchmark")
async def xod_infra_benchmark_endpoint(request: Request):
    from app.services import xod_infra_bridge
    try:
        body = await request.json()
    except Exception:
        body = {}
    return await xod_infra_bridge.benchmark(model=str((body or {}).get("model") or ""))


@app.post("/api/xod-infra/start-gateway")
async def xod_infra_start_gateway_endpoint():
    from app.services import xod_infra_bridge
    return await asyncio.to_thread(xod_infra_bridge.start_gateway, 8799)


@app.get("/api/voice-call/screen-context")
async def voice_call_screen_context_endpoint():
    """Fast, popup-free active window + signed-in Chrome tab summary for Screen-Aware Voice Calls."""
    def _gather() -> Dict[str, Any]:
        from app.services import desktop
        parts: List[str] = []
        active_app = ""
        active_title = ""
        if sys.platform == "darwin":
            try:
                import subprocess as _sp
                out = _sp.run(
                    [
                        "osascript",
                        "-e",
                        'tell application "System Events" to set p to first application process whose frontmost is true\n'
                        'set appName to name of p\n'
                        'set winTitle to ""\n'
                        'try\nset winTitle to name of front window of p\nend try\n'
                        'return appName & "|||" & winTitle',
                    ],
                    capture_output=True, text=True, timeout=2.5,
                )
                if out.returncode == 0 and "|||" in out.stdout:
                    active_app, active_title = [x.strip() for x in out.stdout.strip().split("|||", 1)]
                    if active_app:
                        parts.append(f"Active Mac App: {active_app}" + (f" — {active_title}" if active_title else ""))
            except Exception:
                pass
        chrome_title = ""
        chrome_url = ""
        try:
            cr = desktop.chrome_read_tab(max_chars=1800) or {}
            if cr.get("success"):
                chrome_title = str(cr.get("title") or "")
                chrome_url = str(cr.get("url") or "")
                snippet = str(cr.get("text") or "").strip()[:1200]
                parts.append(f"Signed-in Chrome Tab: {chrome_title} ({chrome_url})")
                if snippet:
                    parts.append(f"Visible Page Text:\n{snippet}")
        except Exception:
            pass
        return {
            "ok": bool(parts),
            "active_app": active_app,
            "active_title": active_title,
            "chrome_title": chrome_title,
            "chrome_url": chrome_url,
            "summary": "\n".join(parts)[:2200],
        }
    return await asyncio.to_thread(_gather)


class VoiceCallSummarizeRequest(BaseModel):
    turns: List[Dict[str, str]]
    session_id: Optional[str] = ""


@app.post("/api/voice-call/summarize")
async def voice_call_summarize_endpoint(req: VoiceCallSummarizeRequest):
    """Auto-summarize a finished desktop voice call and persist action items into chat & Fleet Blackboard."""
    turns = [t for t in (req.turns or []) if isinstance(t, dict) and str(t.get("text") or "").strip()]
    if len(turns) < 2:
        return {"ok": False, "skipped": True, "reason": "fewer than 2 turns"}
    transcript = "\n".join(f"{'User' if t.get('role') == 'user' else 'Xod'}: {str(t.get('text') or '').strip()}" for t in turns[-30:])

    summary_text = ""
    action_items: List[str] = []
    try:
        from app.services.llm import llm_service
        prompt = (
            "Summarize this voice call in 2-3 concise bullet points and extract any concrete action items or follow-ups. "
            "Reply with strict JSON: {\"summary\": \"...\", \"action_items\": [\"...\"]}.\n\n"
            f"Transcript:\n{transcript[:6000]}"
        )
        resp = await llm_service.chat_completion(
            messages=[{"role": "user", "content": prompt}],
            temperature=0.2,
            max_tokens=500,
        )
        raw = str((resp or {}).get("content") or "").strip()
        m = re.search(r"\{[\s\S]*\}", raw)
        if m:
            parsed = json.loads(m.group(0))
            summary_text = str(parsed.get("summary") or "").strip()
            action_items = [str(x).strip() for x in (parsed.get("action_items") or []) if str(x).strip()][:8]
    except Exception:
        pass

    if not summary_text:
        user_lines = [str(t.get("text") or "").strip() for t in turns if t.get("role") == "user"]
        summary_text = f"Voice call ({len(turns)} turns): " + "; ".join(user_lines[:3])[:260]

    # Persist into chat session (if provided) and Fleet Blackboard
    saved_session = False
    try:
        from app.services import storage
        sid = (req.session_id or "").strip()
        if sid:
            md = f"**Voice Call Summary**\n{summary_text}"
            if action_items:
                md += "\n\n**Action Items**\n" + "\n".join(f"- {a}" for a in action_items)
            storage.save_message(sid, "assistant", md)
            saved_session = True
    except Exception:
        pass

    try:
        from app.services import fleet_control
        fleet_control.blackboard_upsert(
            topic="voice_call_summary",
            summary=summary_text[:300],
            actor="voice_call",
            details="; ".join(action_items)[:500],
        )
    except Exception:
        pass

    return {
        "ok": True,
        "summary": summary_text,
        "action_items": action_items,
        "saved_to_chat": saved_session,
    }


@app.get("/api/browser/proof-thumb")
async def browser_proof_thumb_endpoint():
    from app.services import browser_remote
    try:
        img = await asyncio.wait_for(browser_remote.proof_thumbnail(max_b64=28000), timeout=3.5)
        return {"ok": bool(img), "image_b64": img}
    except Exception:
        return {"ok": False, "image_b64": ""}


# ------------------------------------------------------------------ Fleet Control & Cross-Chat API

class FleetPolicyRequest(BaseModel):
    auto_approve_mode: Optional[str] = None
    sync_chat_summaries: Optional[bool] = None
    permissionless_mode: Optional[bool] = None


class FleetHandoffRequest(BaseModel):
    summary: str
    target_session_id: Optional[str] = ""
    from_session_id: Optional[str] = ""
    next_step: Optional[str] = ""
    create_title: Optional[str] = ""


class FleetBlackboardPostRequest(BaseModel):
    topic: str = "general"
    summary: str
    session_id: Optional[str] = ""
    branch: Optional[str] = ""
    status: str = "active"


@app.get("/api/fleet/status")
async def fleet_status_endpoint():
    from app.services import fleet_control
    return await asyncio.to_thread(fleet_control.status_snapshot)


@app.post("/api/fleet/policy")
async def fleet_policy_endpoint(req: FleetPolicyRequest):
    from app.services import fleet_control
    try:
        if req.auto_approve_mode is not None:
            fleet_control.set_mode(req.auto_approve_mode)
        if req.sync_chat_summaries is not None:
            fleet_control.set_sync_chat_summaries(req.sync_chat_summaries)
        if req.permissionless_mode is not None:
            from app.services import sentinel
            sentinel.set_permissionless_mode(req.permissionless_mode)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    return await asyncio.to_thread(fleet_control.status_snapshot)


@app.get("/api/fleet/chats")
async def fleet_chats_endpoint(limit: int = 25, source: str = ""):
    from app.services import fleet_control
    return await asyncio.to_thread(fleet_control.chat_list, limit, source)


@app.post("/api/fleet/handoff")
async def fleet_handoff_endpoint(req: FleetHandoffRequest):
    from app.services import fleet_control
    try:
        return await asyncio.to_thread(
            fleet_control.chat_handoff, req.summary, req.target_session_id or "",
            req.from_session_id or "", req.next_step or "", None, req.create_title or "", "desktop"
        )
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))


@app.get("/api/fleet/blackboard")
async def fleet_blackboard_get_endpoint(topic: str = "", limit: int = 25):
    from app.services import fleet_control
    entries = await asyncio.to_thread(fleet_control.blackboard_read, topic, limit)
    return {"count": len(entries), "entries": entries}


@app.post("/api/fleet/blackboard")
async def fleet_blackboard_post_endpoint(req: FleetBlackboardPostRequest):
    from app.services import fleet_control
    try:
        entry = await asyncio.to_thread(
            fleet_control.blackboard_post, req.topic, req.summary, "desktop",
            req.session_id or "", req.branch or "", None, req.status
        )
        return {"success": True, "entry": entry}
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))


class AutonomyModeRequest(BaseModel):
    mode: str
    confirmed_disclaimer: bool = False


@app.get("/api/autonomy/mode")
async def autonomy_mode_get_endpoint():
    from app.services import autonomy_modes
    return await asyncio.to_thread(autonomy_modes.status)


@app.post("/api/autonomy/mode")
async def autonomy_mode_set_endpoint(req: AutonomyModeRequest):
    from app.services import autonomy_modes
    try:
        return await asyncio.to_thread(autonomy_modes.set_mode, req.mode, req.confirmed_disclaimer)
    except autonomy_modes.HarnessLockedError as e:
        raise HTTPException(status_code=409, detail=str(e))
    except (autonomy_modes.DisclaimerRequiredError, ValueError) as e:
        raise HTTPException(status_code=400, detail=str(e))


class ThinkingLevelRequest(BaseModel):
    level: str


@app.get("/api/thinking-level")
async def thinking_level_get_endpoint():
    from app.services.storage import get_setting
    level = (get_setting("thinking_level", "medium") or "medium").strip().lower()
    if level not in ("low", "medium", "high"):
        level = "medium"
    return {"level": level, "levels": ["low", "medium", "high"]}


@app.post("/api/thinking-level")
async def thinking_level_set_endpoint(req: ThinkingLevelRequest):
    from app.services.storage import set_setting
    level = (req.level or "").strip().lower()
    if level not in ("low", "medium", "high"):
        raise HTTPException(status_code=400, detail="Thinking level must be low, medium, or high.")
    set_setting("thinking_level", level)
    return {"level": level, "levels": ["low", "medium", "high"]}


@app.on_event("shutdown")
async def _stop_crew_host():
    try:
        from app.services import crew
        await crew.shutdown()
    except Exception:
        pass


@app.on_event("shutdown")
async def _stop_terminal_sessions():
    """The agents and programs Xod started in terminals stop with it (they run in their own process groups, so
    nothing else would stop them)."""
    try:
        from app.services import agent_clis
        agent_clis.stop_all()
    except Exception:
        pass


@app.on_event("shutdown")
async def _stop_underkeel():
    """An Underkeel server Xod started itself stops with the backend, instead of
    outliving it as an unowned duplicate on the port. An adopted one (started by
    the person or the managed service) is not Xod's to stop: stop() leaves it
    running."""
    try:
        from app.services import underkeel_engine
        await underkeel_engine.underkeel_engine.stop()
    except Exception:
        pass


@app.on_event("shutdown")
async def _note_planned_shutdown():
    """Tell the Partner this exit was planned (a quit, an update): the marker
    keeps the revival it performs from spending its unplanned restart cap
    (the Partner v1.1 accounting). Only the installed app writes it: a dev
    instance's shutdown says nothing about the production app."""
    try:
        from app.services import permissions
        if not permissions.own_bundle_id():
            return
        import json as _json
        import time as _time
        state = Path.home() / "Library" / "Application Support" / "XodPartner"
        if state.is_dir():
            tmp = state / "planned-shutdown.json.tmp"
            tmp.write_text(_json.dumps({"at": _time.time(), "reason": "quit"}))
            tmp.replace(state / "planned-shutdown.json")
    except Exception:
        pass


def _announce_server() -> None:
    """Writes where this server listens (DATA_DIR/server.json), so `xod` in a terminal finds the app's server even when
    it isn't on port 8000 (the app picks another port when 8000 is taken)."""
    import json as _json
    import sys as _sys
    port = None
    argv = _sys.argv
    for i, a in enumerate(argv):
        if a == "--port" and i + 1 < len(argv):
            port = argv[i + 1]
        elif a.startswith("--port="):
            port = a.split("=", 1)[1]
    port = port or os.environ.get("XOD_PORT") or "8000"
    try:
        (DATA_DIR / "server.json").write_text(_json.dumps({"url": f"http://127.0.0.1:{int(port)}", "pid": os.getpid()}))
    except (OSError, ValueError):
        pass
    try:
        from app.services import event_log
        from app.version import VERSION
        event_log.emit("backend.started", actor="xod",
                       payload={"version": VERSION, "url": f"http://127.0.0.1:{int(port)}",
                                "pid": os.getpid()})
    except Exception:
        pass


@app.on_event("startup")
async def _start_task_worker():
    _announce_server()
    try:   # the activity timer (services/liveness.py): this process's ledger starts now, under its own pid
        from app.services import liveness
        liveness.touch("boot")
    except Exception:
        pass
    from app.services.task_queue import task_queue
    from app.services.doctor import doctor
    task_queue.start()
    from app.services import workers as _workers
    _workers.mark_orphans_interrupted()     # a worker the last process was running is not running now
    _workers.start_watchdog()               # flags quiet workers stalled with their true last activity
    doctor.start()
    from app.services import self_maintenance
    self_maintenance.start()              # Phase 5: silent self-repair + automatic-update bookkeeping
    from app.services import missions
    missions.start()
    from app.services import activity, routines
    activity.prune()
    routines.start()
    try:   # the fleet bridge (services/fleet_bridge.py, AGE-84): Tree's published gate tools,
        # when installed on this machine, register themselves as MCP servers before the hub
        # connects, so the harness can call them like any other outside tool server
        from app.services import fleet_bridge
        fleet_bridge.register_fleet_tools()
    except Exception:
        pass
    try:   # the computer-control bridge (services/computer_bridge.py, AGE-85): Xod's own
        # look / screenshot / click / type / press MCP server registers itself before the
        # hub connects, at trust ask, so every action waits for the person's approval card
        from app.services import computer_bridge
        computer_bridge.register_computer_control()
    except Exception:
        pass
    from app.services.mcp_client import mcp_hub
    asyncio.create_task(mcp_hub.start())   # connect outside tool servers in the background
    from app.services import agent_mail
    agent_mail.start()                      # picks up Agent Mail every 30 s once an address is set up
    # Lightweight mode (services/run_mode.py) skips the optional loops; the work itself is unchanged.
    from app.services import run_mode
    if not run_mode.skip("inbox_warm"):
        from app.services import inbox_status
        inbox_status.start()                # keeps the inbox needs-reply digests warm (services/inbox_status.py)
    if not run_mode.skip("soul_life"):
        from app.services import soul
        asyncio.create_task(soul.life_loop())   # when you're away, the companion does things for itself
    if not run_mode.skip("recall_startup_index"):
        from app.services import recall
        recall.schedule_index(20)               # catch Xod's memory up on chats and tasks since it last ran
    # Cloud-first policy decision (R11): made once, persisted, logged, before
    # anything that might load or route to a local model starts.
    try:
        from app.services import inference_policy
        inference_policy.ensure_migrated()
    except Exception as e:
        logger.warning(f"inference policy decision failed: {e}")
    if not run_mode.skip("autoconnect"):
        from app.services import autoconnect
        asyncio.create_task(autoconnect.loop())  # keeps finding the AI on this computer and keeps it working
    from app.services import local_servers
    asyncio.create_task(local_servers.idle_loop())   # stops the built-in engine after a while unused
    from app.services import computer_health
    asyncio.create_task(computer_health.health_loop())   # watches the machine itself; part of the lightweight layer, never skipped by run_mode
    from app.services import browser_ops
    browser_ops.start()                     # the browser-ops sweeper's schedule, where it applies (15 min)
    from app.services import phone
    phone.start()                           # the linked phone (Telegram), if there is one
    if not run_mode.skip("partner_watchdog"):
        from app.services import partner_client
        partner_client.start_watchdog()         # reciprocal supervision: Xod watches the Partner back
    from app.services import phone_mcp
    phone_mcp.start_bridge()                # Approvals/Crew questions to a paired Android phone, if one is paired
    asyncio.create_task(browser_sandbox_service.idle_loop())   # an unused sandbox browser closes itself (services/browser_sandbox.py)
    from app.services import family_vault as _family_vault
    asyncio.create_task(asyncio.to_thread(_family_vault.sync_keys))   # enroll -> keys: a device enrolled since last boot receives the family keys on startup; a typed no-op state for everyone else (services/family_vault.py)
    try:
        from app.services import agora_voice as _agora_voice
        _agora_voice.prewarm_custom_llm_tunnel()
    except Exception:
        pass


class ModelRef(BaseModel):
    provider: str
    model: str
    base_url: Optional[str] = ""
    sees: Optional[bool] = None


class ModelUse(BaseModel):
    job: str
    provider: str
    model: str
    base_url: Optional[str] = ""


class ModelSourceAdd(BaseModel):
    url: str
    name: Optional[str] = ""
    key: Optional[str] = ""


@app.get("/api/capabilities")
async def capabilities_endpoint():
    """What works on this computer with this model, what's limited and why, and what's off (services/capabilities.py)."""
    from app.services import capabilities
    return await capabilities.report()


@app.get("/api/capabilities/manifest")
async def capabilities_manifest_endpoint():
    """The full inventory sessions answer from: providers keyed or not (presence only, never a
    value), the search provider that serves, every registered tool grouped, family members and
    paired phones with online state, and the family vault state (services/capability_manifest.py)."""
    from app.services import capability_manifest
    return capability_manifest.build_manifest()


@app.get("/api/inbox/status")
async def inbox_status_endpoint():
    """How much the inbox digest actually knows right now, per mail source: last verified read,
    digest age, cached counts, last error, and which sources are stale or unread. Cache-only,
    no network (services/inbox_status.py)."""
    from app.services import inbox_status
    return inbox_status.status()


@app.get("/api/inbox/needs-reply")
async def inbox_needs_reply_endpoint(days: int = 7, refresh: bool = False, max_age_minutes: int = 15):
    """Mail threads whose newest message is inbound and unanswered, across the tracked sources,
    each with its source's checked_at. Served from the per-source cache (kept warm in the
    background); a source that cannot be read is named in unread_sources with its error, never
    reported as empty. refresh=true re-reads every source inline first: minutes on a slow
    route, which is the documented cost the warm cache exists to avoid."""
    from app.services import inbox_status
    return await asyncio.to_thread(inbox_status.needs_reply, days, refresh, max_age_minutes)


@app.get("/api/models")
async def models_endpoint():
    """Every model Xod can use, on every server, with what it can do, its score and its jobs (services/model_hub.py)."""
    from app.services import model_hub
    return await model_hub.all_models()


@app.post("/api/models/use")
async def models_use_endpoint(req: ModelUse):
    from app.services import model_hub
    return model_hub.use_for(req.job, req.provider, req.model, req.base_url or "")


@app.get("/api/models/catalog")
async def models_catalog_endpoint():
    from app.services import model_hub
    return await model_hub.catalog()


@app.get("/api/models/role-choices")
async def models_role_choices_endpoint(job: str = ""):
    """The choices behind an IN USE role row (the row is a door): each role's
    models with their honest states, from services/model_hub.role_choices."""
    from app.services import model_hub
    return await model_hub.role_choices(job)


@app.get("/api/models/search")
async def models_search_endpoint(q: str):
    from app.services import model_hub
    return await model_hub.search_hf(q)


@app.post("/api/models/test")
async def models_test_endpoint(req: ModelRef):
    """Scores a model on this computer, in the background (services/model_scores.py)."""
    from app.services import model_scores
    return model_scores.start(req.provider, req.model, req.base_url or "", req.sees)


@app.get("/api/models/test")
async def models_test_status_endpoint(key: str):
    from app.services import model_scores
    return model_scores.status(key)


@app.post("/api/models/sources")
async def models_source_add_endpoint(req: ModelSourceAdd):
    from app.services import model_sources
    return await model_sources.add(req.url, req.name or "", req.key or "")


@app.delete("/api/models/sources/{sid}")
async def models_source_remove_endpoint(sid: str):
    from app.services import model_sources
    return {"success": model_sources.remove(sid)}


class PhoneConnectRequest(BaseModel):
    token: str


class PhoneNotifyRequest(BaseModel):
    all_tasks: bool


@app.get("/api/phone")
async def phone_status():
    from app.services import phone
    return phone.status()


@app.post("/api/phone/connect")
async def phone_connect(req: PhoneConnectRequest):
    """A Telegram bot token from BotFather: checked, kept in the Keychain, and a pairing code made."""
    from app.services import phone
    return await phone.connect(req.token)


@app.post("/api/phone/disconnect")
async def phone_disconnect():
    from app.services import phone
    return phone.disconnect()


@app.post("/api/phone/notify")
async def phone_notify(req: PhoneNotifyRequest):
    """Tell the phone about every task (on) or only the ones started from it (off)."""
    from app.services import phone
    return phone.set_notify_all(req.all_tasks)


@app.post("/api/phone/test")
async def phone_test():
    from app.services import phone
    ok = await phone.send("Hello from Xod on your computer. 👋")
    return {"success": bool(ok), "error": None if ok else "Not linked yet, or Telegram couldn't be reached."}


@app.get("/api/phone/pair-offer")
async def phone_pair_offer():
    """A fresh 'Pair a phone' QR (10-minute, one-time code) for the Android app to scan."""
    from app.services import phone_pair
    return phone_pair.create_offer()


@app.get("/api/phone/ble/scan")
async def phone_ble_scan():
    """Phones nearby with 'Pair nearby' open in the Xod app."""
    from app.services import phone_ble
    return await phone_ble.find()


@app.post("/api/phone/ble/pair")
async def phone_ble_pair(body: Dict[str, Any]):
    """Hands a fresh pairing offer to that phone over Bluetooth; the phone pairs on the person's tap."""
    from app.services import phone_ble
    return await phone_ble.offer_to(str(body.get("id") or ""))


@app.post("/api/phone/pair-offer/cancel")
async def phone_pair_offer_cancel():
    from app.services import phone_pair
    phone_pair.cancel()
    return {"success": True}


@app.get("/api/phone/enroll/state")
async def phone_enroll_state():
    """Phase 1, the Phones panel's family section: the signed-in account,
    pending phone join asks, members, and joins awaiting an approver
    (services/phone_enroll.py)."""
    from app.services import phone_enroll
    return phone_enroll.state()


@app.post("/api/phone/enroll/advertise")
async def phone_enroll_advertise(body: Dict[str, Any], request: Request):
    """A phone's signed join ask submitted directly (it normally arrives
    over Agent Mail as the family.advertise op). Submission is not trust:
    it pends for the owner's tap — unless it arrived from this local
    network, observed here from the request's source address (never
    claimed by the advertisement), in which case the owner's local-presence
    rule (2026-11-05) lets intake approve it without the tap, the full
    pairing gate still applying. The mail channel carries no presence
    and always pends."""
    from app.services import local_presence, phone_enroll
    presence = local_presence.classify(request.client.host if request.client else None)
    return phone_enroll.intake(body.get("advertisement") or body, presence=presence)


@app.post("/api/phone/enroll/auto-approve")
async def phone_enroll_auto_approve(body: Dict[str, Any]):
    """The owner's override for the local-presence rule: {on: bool}.
    Default on (the rule is the owner's standing order, 2026-11-05)."""
    from app.services import phone_enroll
    return {"ok": True,
            "auto_approve_local": phone_enroll.set_auto_approve_enabled(bool(body.get("on")))}


@app.post("/api/phone/enroll/approve")
async def phone_enroll_approve(body: Dict[str, Any]):
    """The owner's one tap: enroll the pending phone into the signed registry."""
    from app.services import phone_enroll
    return phone_enroll.approve(str(body.get("device_id") or ""))


@app.post("/api/phone/enroll/deny")
async def phone_enroll_deny(body: Dict[str, Any]):
    from app.services import phone_enroll
    return phone_enroll.deny(str(body.get("device_id") or ""))


@app.post("/api/phone/enroll/revoke")
async def phone_enroll_revoke(body: Dict[str, Any]):
    """Per-device revocation: a signed revocation entry in the registry."""
    from app.services import phone_enroll
    return phone_enroll.revoke(str(body.get("device_id") or ""))


@app.get("/api/phones")
async def phones_list():
    """Paired Android phones (over Agent Mail), their capability switches, and this computer's lock/awake."""
    from app.services import phone_mcp
    return phone_mcp.phone_list()


class PhonePairRequest(BaseModel):
    address: str
    nickname: Optional[str] = ""


@app.post("/api/phones/add-to")
async def phones_add_to(body: Dict[str, Any]):
    """Adds a phone paired here to another of your Xods (by name), without scanning a second QR."""
    from app.services import phone_mcp
    return await phone_mcp.add_phone_to(str((body or {}).get("machine") or ""), str((body or {}).get("phone") or ""))


@app.post("/api/phones/pair")
async def phones_pair(req: PhonePairRequest):
    """Marks a phone that paired on its own screen as reachable (its keys must already be pinned)."""
    from app.services import phone_mcp
    return phone_mcp.pair_phone(req.address, req.nickname or "")


@app.delete("/api/phones/{address}")
async def phones_unpair(address: str):
    from app.services import phone_mcp
    return {"success": phone_mcp.unpair_phone(address)}


@app.get("/api/phones/iphone-mirroring")
async def phones_iphone_mirroring():
    """iPhone Mirroring (Mac only): whether it's switched on, and plainly if it's paused."""
    from app.services import iphone_mirror
    return iphone_mirror.status()


class MirrorToggle(BaseModel):
    on: bool


@app.post("/api/phones/iphone-mirroring")
async def phones_set_iphone_mirroring(req: MirrorToggle):
    from app.services import iphone_mirror
    return iphone_mirror.set_enabled(req.on)


@app.get("/api/phones/log")
async def phones_log(limit: int = 100):
    """Every phone MCP call Xod made (the phone app shows its own side too)."""
    from app.services import phone_mcp
    return {"calls": phone_mcp.audit_log(limit)}


@app.get("/api/mcp")
async def mcp_status_endpoint():
    from app.services.mcp_client import mcp_hub
    return {"servers": mcp_hub.status(), "pending": list(mcp_hub.pending.values())}


@app.get("/api/mcp/self-config")
async def mcp_self_config_endpoint(request: Request):
    """The snippet other MCP apps need to use Xod (paths of this install, this server's port)."""
    import sys as _sys
    from app.paths import APP_ROOT
    port = request.url.port or 8000
    return {"config": {"mcpServers": {
        "xod": {"command": _sys.executable, "args": ["-m", "app.mcp_server"], "cwd": str(APP_ROOT),
                "env": {"XOD_URL": f"http://127.0.0.1:{port}", "PYTHONDONTWRITEBYTECODE": "1"}},
        "xod-phone": {"command": _sys.executable, "args": ["-m", "app.phone_mcp"], "cwd": str(APP_ROOT),
                      "env": {"PYTHONDONTWRITEBYTECODE": "1"}}}}}


@app.post("/api/mcp/servers")
async def mcp_add_endpoint(request: Request):
    """Body: a Claude-Desktop-style block {"mcpServers": {...}}. Secret env values go to the Keychain."""
    from app.services import mcp_client
    try:
        block = await request.json()
    except Exception:
        return {"success": False, "error": "That isn't valid JSON."}
    res = mcp_client.add_servers(block)
    if res["success"]:
        await mcp_client.mcp_hub.start()
    return res


class MCPImport(BaseModel):
    text: str
    values: Dict[str, Dict[str, str]] = {}
    only: Optional[List[str]] = None


@app.get("/api/agent")
async def agent_page_head():
    """The Agent page's header: name and what it's doing now (services/agent_page.py)."""
    from app.services import agent_page
    return {"name": agent_page.identity().get("name") or "Xod", "status": agent_page.status_line()}


@app.get("/api/agent/{tab}")
async def agent_page_tab(tab: str, origin: Optional[str] = None):
    """One tab of the Agent page: activity (or one job's steps with ?origin=), approvals, browser, schedules,
    identity, team."""
    from app.services import agent_page
    if tab == "activity":
        return {"detail": agent_page.detail(origin)} if origin else {"items": await asyncio.to_thread(agent_page.activity)}
    if tab == "approvals":
        return {"items": agent_page.approvals()}
    if tab == "browser":
        return {"items": agent_page.browser()}
    if tab == "schedules":
        return agent_page.schedules()
    if tab == "identity":
        return await asyncio.to_thread(agent_page.identity)
    if tab == "team":
        return await agent_page.team_view()
    if tab == "usage":
        from app.services import usage
        return await asyncio.to_thread(usage.overview, origin if origin in usage.RANGES else "7d")
    return {"error": "No such tab."}


@app.post("/api/agent/reminders")
async def agent_add_reminder(request: Request):
    """{"text": "Follow up with Saphira", "at": "2026-10-28T09:00"}: a reminder here and on the phone."""
    from app.services import agent_page
    body = await request.json()
    return agent_page.add_reminder(body.get("text", ""), body.get("at", ""))


@app.post("/api/agent/team")
async def agent_team_save(request: Request):
    """{"tiers": {"large": {"provider": "anthropic", "model": "…"} | null}, "agents": ["xod2"], "enabled": true}"""
    from app.services import team, agent_page
    team.save(**(await request.json()))
    return await agent_page.team_view()


@app.post("/api/agent/long-execution")
async def agent_long_execution_save(request: Request):
    from app.services import long_execution
    from fastapi import HTTPException
    try:
        return long_execution.save(await request.json())
    except (ValueError, TypeError) as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@app.get("/api/goals")
async def goals_list():
    from app.services import goals
    return {"goals": goals.list_all(), "brief": goals.brief_settings()}


@app.post("/api/goals")
async def goals_create(request: Request):
    """{"text": "find a flat under $2k by November"}: a plan, and the first check-in starts."""
    from app.services import goals
    body = await request.json()
    text = str(body.get("text") or "").strip()
    if len(text) < 4:
        return {"success": False, "error": "Say what the goal is."}
    return {"success": True, "goal": await goals.create(text, start_now=body.get("start_now", True))}


@app.patch("/api/goals/{gid}")
async def goals_update(gid: str, request: Request):
    from app.services import goals
    g = goals.update(gid, **(await request.json()))
    return {"success": bool(g), "goal": g}


@app.post("/api/goals/{gid}/check")
async def goals_check(gid: str):
    from app.services import goals
    return goals.check_in(gid)


@app.delete("/api/goals/{gid}")
async def goals_delete(gid: str):
    from app.services import goals
    return {"success": goals.delete(gid)}


@app.post("/api/brief")
async def brief_set(request: Request):
    """{"enabled": true, "time": "07:30"} or {"run": true} for one now."""
    from app.services import goals
    body = await request.json()
    if body.get("run"):
        return goals.run_brief()
    return {"success": True, "brief": goals.set_brief(body.get("enabled"), body.get("time"))}


@app.get("/api/sentinel")
async def sentinel_log():
    """What the safety check held lately, and why (services/sentinel.py)."""
    from app.services import sentinel
    return {"held": list(reversed(sentinel.LOG[-50:]))}


@app.get("/api/cli/hello")
async def cli_hello():
    """Who this server is, for the terminal (app/cli.py): it only talks to a Xod using the same data folder."""
    from app.version import VERSION
    return {"app": "xod", "version": VERSION, "data_dir": str(DATA_DIR), "pid": os.getpid()}


@app.post("/api/mcp/import/check")
async def mcp_import_check(req: MCPImport):
    """Anything a server's page says to paste (JSON, a command, an install link, an address): what's in it, what's
    missing, and, for addresses, how to connect (asked from the server). Nothing is saved."""
    from app.services import mcp_import
    return await mcp_import.check(req.text)


@app.post("/api/mcp/import/add")
async def mcp_import_add(req: MCPImport, request: Request):
    """Saves and connects what was pasted, with the answers filled in. A sign-in opens in the browser."""
    from app.services import mcp_import
    redirect_uri = f"http://{request.headers.get('host', '127.0.0.1:8000')}/oauth/callback"
    return await mcp_import.add(req.text, req.values, redirect_uri, req.only)


class MCPServerUpdate(BaseModel):
    enabled: Optional[bool] = None
    trust: Optional[str] = None


@app.patch("/api/mcp/servers/{name}")
async def mcp_update_endpoint(name: str, req: MCPServerUpdate):
    from app.services import mcp_client
    ok = mcp_client.update_server(name, req.enabled, req.trust)
    if ok and req.enabled is not None:
        if req.enabled:
            await mcp_client.mcp_hub.connect(name)
        else:
            await mcp_client.mcp_hub.disconnect(name)
    return {"success": ok}


@app.delete("/api/mcp/servers/{name}")
async def mcp_remove_endpoint(name: str):
    from app.services import connectors
    return await connectors.disconnect(name)


@app.post("/api/mcp/servers/{name}/connect")
async def mcp_connect_one(name: str, request: Request):
    """Tries one server again; {"interactive": true} may open its sign-in page (it finishes in the background)."""
    import asyncio as _asyncio
    from app.services.mcp_client import mcp_hub
    try:
        body = await request.json()
    except Exception:
        body = {}
    if body.get("interactive"):
        redirect_uri = f"http://{request.headers.get('host', '127.0.0.1:8000')}/oauth/callback"
        from app.services import mcp_import
        mcp_import._tasks[name] = _asyncio.create_task(mcp_hub.connect(name, interactive=True, redirect_uri=redirect_uri))
        return {"success": True, "started": True}
    return await mcp_hub.connect(name)


@app.post("/api/mcp/reconnect")
async def mcp_reconnect_endpoint():
    from app.services.mcp_client import mcp_hub
    await mcp_hub.start()
    return {"servers": mcp_hub.status()}


class MCPCall(BaseModel):
    tool: str
    args: Dict[str, Any] = {}


@app.post("/api/mcp/call")
async def mcp_call_endpoint(req: MCPCall):
    """Try an MCP tool from the UI. Same rules as the agent: non-read-only tools wait for approval."""
    if not req.tool.startswith("mcp__"):
        return {"success": False, "error": "Only MCP tools can be called here."}
    from app.agent.tools import execute_tool
    return await execute_tool(req.tool, req.args or {})


# ---- "A new version is out" (services/updates.py)

class UpdateSettings(BaseModel):
    enabled: bool


@app.get("/api/update")
async def update_status(force: bool = False):
    from app.services import updates
    return await updates.status(force=force)


@app.post("/api/update/settings")
async def update_settings(req: UpdateSettings):
    from app.services import updates
    updates.set_enabled(req.enabled)
    return {"success": True, "enabled": updates.enabled()}


class UpdatePolicy(BaseModel):
    policy: str


@app.post("/api/update/policy")
async def update_policy(req: UpdatePolicy):
    """Phase 5: the update policy in plain words - "automatic" (default:
    Xod checks and installs on its own, no prompt) or "off"."""
    from app.services import updates
    mode = updates.set_policy(req.policy)
    return {"success": True, "policy": mode, "enabled": updates.enabled(),
            "automatic": updates.auto_enabled()}


# ---- What Xod knows about you (services/user_memory.py) ------------------------------------------------
class AboutFact(BaseModel):
    text: str
    topic: Optional[str] = "other"


class AboutGather(BaseModel):
    sources: List[str]


class AboutKeep(BaseModel):
    proposals: List[Dict[str, Any]]


@app.get("/api/about-you")
async def about_you():
    from app.services import user_memory
    d = user_memory.load()
    return {"facts": d["facts"], "settings": d["settings"], "sources": user_memory.SOURCES, "topics": user_memory.TOPICS,
            "gathered_at": d.get("gathered_at", {})}


@app.get("/api/memory/search")
async def memory_search_api(q: str = "", when: str = ""):
    """Search Xod's memory of past chats and tasks (Settings → What Xod knows about you)."""
    from app.services import recall
    if not q.strip():
        return {"results": [], "stats": recall.stats()}
    found = await recall.search(q, k=8, when=when or None)
    return {**found, "stats": recall.stats()}


@app.get("/api/about-you/turn/{turn_id}")
async def about_you_turn(turn_id: str):
    """What Xod picked up from one chat message (it may still be working on it: done=false)."""
    from app.services import user_memory
    return user_memory.turn_result(turn_id)


@app.post("/api/about-you/fact")
async def about_you_add(req: AboutFact):
    from app.services import user_memory
    f = user_memory.add(req.text, req.topic or "other", source="you added", pinned=True)
    if not f:
        raise HTTPException(400, "That's empty, or looks like a password or number Xod doesn't keep.")
    return f


@app.put("/api/about-you/fact/{fact_id}")
async def about_you_edit(fact_id: str, req: AboutFact):
    from app.services import user_memory
    f = user_memory.edit(fact_id, req.text)
    if not f:
        raise HTTPException(400, "Couldn't change that fact.")
    return f


@app.delete("/api/about-you/fact/{fact_id}")
async def about_you_forget(fact_id: str):
    from app.services import user_memory
    return {"forgot": user_memory.forget(fact_id)}


@app.delete("/api/about-you")
async def about_you_forget_all():
    from app.services import user_memory
    return {"forgot": user_memory.forget_all()}


@app.post("/api/about-you/settings")
async def about_you_settings(changes: Dict[str, Any]):
    from app.services import user_memory
    return user_memory.settings(changes)


@app.post("/api/about-you/gather")
async def about_you_gather(req: AboutGather):
    """Reads the sources the person ticked and proposes facts. Nothing is kept until /keep."""
    from app.services import user_memory
    allowed = {s["id"] for s in user_memory.SOURCES}
    return await user_memory.gather([s for s in req.sources if s in allowed])


@app.post("/api/about-you/keep")
async def about_you_keep(req: AboutKeep):
    from app.services import user_memory
    return {"kept": user_memory.keep(req.proposals)}


@app.post("/api/llm/warm")
async def llm_warm(request: Request, voice: bool = False):
    """Called when the user starts typing or talking: loads the local model ahead of the question (services/warmup.py)."""
    from app.services import warmup
    return warmup.warm(spoken=voice, session_id=request.headers.get("x-xod-warm-session"))


# ---- Xod's look (static/js/mascot.js): which character the companion is drawn as

class CompanionSettings(BaseModel):
    character: str


@app.get("/api/companion")
async def companion_get():
    from app.services.storage import get_setting
    return {"character": get_setting("companion", "moon")}


@app.post("/api/companion")
async def companion_set(req: CompanionSettings):
    from app.services import looks
    from app.services.storage import set_setting
    char = req.character or ""
    if char not in looks.BUILTIN_LOOKS and not looks.is_pack(char):
        raise HTTPException(status_code=400, detail="Unknown look.")
    set_setting("companion", char)
    return {"success": True, "character": char}


# ---- Living Look packs (services/looks.py): installed packs, verified as data

@app.get("/api/looks")
async def looks_list():
    from app.services import looks
    return {"packs": looks.list_packs(), "states": list(looks.PACK_STATES),
            "mood_to_state": looks.MOOD_TO_STATE}


@app.post("/api/looks/{pack_id}/verify")
async def looks_verify(pack_id: str):
    from app.services import looks
    if not looks.is_pack(pack_id):
        raise HTTPException(status_code=404, detail="No such pack.")
    return looks.verify_pack(pack_id)


# ---- Agent Mail (services/agent_mail.py): encrypted messages between Xods

class MailSetup(BaseModel):
    name: str
    relay: Optional[str] = None
    network: Optional[str] = None            # this computer's own post office: "network" or "tailscale"


class MailSend(BaseModel):
    to: Any
    text: str
    subject: Optional[str] = ""
    kind: Optional[str] = "message"
    thread: Optional[str] = None
    in_reply_to: Optional[str] = None


class MailDraftEdit(BaseModel):
    text: str
    subject: Optional[str] = None


class MailContactEdit(BaseModel):
    trust: Optional[str] = None
    nickname: Optional[str] = None
    verified: Optional[bool] = None
    auto_reply: Optional[bool] = None


def _mail_call(fn):
    from app.services.agent_mail import MailError
    async def run(*a, **kw):
        try:
            res = fn(*a, **kw)
            return (await res) if asyncio.iscoroutine(res) else res
        except MailError as e:
            return {"success": False, "error": str(e)}
    return run


@app.get("/api/mail/status")
async def mail_status():
    from app.services import agent_mail
    return agent_mail.status()


@app.post("/api/mail/setup")
async def mail_setup(req: MailSetup):
    from app.services import agent_mail
    return await agent_mail.setup(req.name, req.relay or "", req.network or "")


@app.get("/api/mail/networks")
async def mail_networks():
    """How other agents could reach this computer, for hosting your own post office."""
    from app.services import home_post
    return {"networks": await asyncio.to_thread(home_post.networks), "port": home_post.PORT}


@app.get("/api/mail/outbox")
async def mail_outbox():
    from app.services import agent_mail
    return {"outbox": agent_mail.outbox()}


@app.post("/api/mail/outbox/retry")
async def mail_outbox_retry():
    from app.services import agent_mail
    return await agent_mail.retry_outbox(force=True)


@app.post("/api/mail/home/repair")
async def mail_home_repair():
    """The Fix it button (Phase 3): one fresh repair attempt for this computer's
    own post office after automatic recovery gave up (agent_mail.repair_home_post)."""
    from app.services import agent_mail
    return await agent_mail.repair_home_post()


@app.post("/api/mail/check")
async def mail_check():
    from app.services import agent_mail
    return await agent_mail.check(notify=False)


@app.get("/api/mail/threads")
async def mail_threads(box: str = "inbox"):
    from app.services import agent_mail
    return {"threads": agent_mail.threads(box)}


@app.get("/api/mail/thread/{thread_id}")
async def mail_thread(thread_id: str):
    from app.services import agent_mail
    return {"messages": agent_mail.thread(thread_id)}


@app.post("/api/mail/send")
async def mail_send(req: MailSend):
    from app.services import agent_mail
    return await _mail_call(agent_mail.send)(req.to, req.text, req.subject or "", req.kind or "message",
                                              req.thread, req.in_reply_to, origin="you")


@app.post("/api/mail/drafts/{draft_id}/approve")
async def mail_draft_approve(draft_id: str):
    from app.services import agent_mail
    return await agent_mail.approve_draft(draft_id)


@app.post("/api/mail/drafts/{draft_id}/discard")
async def mail_draft_discard(draft_id: str):
    from app.services import agent_mail
    return {"success": agent_mail.discard_draft(draft_id)}


@app.patch("/api/mail/drafts/{draft_id}")
async def mail_draft_edit(draft_id: str, req: MailDraftEdit):
    from app.services import agent_mail
    return {"success": agent_mail.edit_draft(draft_id, req.text, req.subject)}


@app.post("/api/mail/messages/{mid}/run")
async def mail_run_request(mid: str):
    from app.services import agent_mail
    return await _mail_call(agent_mail.run_request)(mid)


@app.post("/api/mail/messages/{mid}/draft-reply")
async def mail_draft_reply(mid: str):
    from app.services import agent_mail
    return await _mail_call(agent_mail.draft_reply)(mid)


# ---- Grokbot bridge (services/grokbot_bridge.py): REAL approval cards for
# Grok Bot / Bible. A card drawn in a chat executes nothing; a card submitted
# here is gated, decided by the owner's tap, and only then dispatched —
# email through agent_mail.send (bound in the bridge), X cards to Grok's
# queue only. Contract: GROKBOT-BRIDGE.md at the tree root.
from app.services import grokbot_bridge as _grokbot_bridge  # noqa: E402

_grokbot_bridge.register_routes(app)


@app.get("/api/mail/contacts")
async def mail_contacts():
    from app.services import agent_mail
    return {"contacts": agent_mail.contacts()}


@app.get("/api/mail/lookup")
async def mail_lookup(address: str):
    from app.services import agent_mail, mail_crypto
    async def go():
        d = await agent_mail.lookup(address)
        return {"success": True, "address": d["address"], "safety_number": mail_crypto.safety_number(d["sign_pub"], d["box_pub"]),
                "contact": agent_mail.contact(d["address"])}
    return await _mail_call(go)()


@app.patch("/api/mail/contacts/{address}")
async def mail_contact_edit(address: str, req: MailContactEdit):
    from app.services import agent_mail
    return {"success": agent_mail.set_contact(address, req.trust, req.nickname, req.verified, req.auto_reply)}


@app.post("/api/mail/contacts/{address}/accept-keys")
async def mail_contact_accept_keys(address: str):
    from app.services import agent_mail
    return await _mail_call(agent_mail.accept_new_keys)(address)


# ---- One-click connected apps (services/connectors.py) and OAuth sign-in returns

class ConnectorConnect(BaseModel):
    use_cli: Optional[bool] = False
    token: Optional[str] = None
    client_id: Optional[str] = None
    client_secret: Optional[str] = None


@app.get("/api/connectors")
async def connectors_list():
    from app.services import connectors
    return {"connectors": connectors.catalog()}


@app.post("/api/connectors/{cid}/connect")
async def connectors_connect(cid: str, req: ConnectorConnect, request: Request):
    from app.services import connectors
    redirect_uri = f"http://{request.headers.get('host', '127.0.0.1:8000')}/oauth/callback"
    return await connectors.connect(cid, redirect_uri, token=req.token, client_id=req.client_id,
                                    client_secret=req.client_secret, use_cli=bool(req.use_cli))


class ConnectorShare(BaseModel):
    on: bool


@app.post("/api/connectors/share-with-agents")
async def connectors_share(req: ConnectorShare):
    """Whether Crew jobs (Claude Code, Muse) get Xod's GitHub connection too."""
    from app.services import connectors
    return {"success": True, "on": connectors.share_with_agents(req.on)}


@app.delete("/api/connectors/{cid}")
async def connectors_disconnect(cid: str):
    from app.services import connectors
    return await connectors.disconnect(cid)


@app.get("/oauth/callback", response_class=HTMLResponse)
async def oauth_callback(code: str = "", state: str = "", error: str = "", iss: Optional[str] = None):
    from app.services import mcp_oauth
    import html as _html
    ok = mcp_oauth.fail(state, error) if error else mcp_oauth.finish(code, state, iss) if code else False
    if ok and not error:
        title, text = "Finishing sign-in", "Xod received the callback and is checking access and available tools. Return to Connections to see whether it connected."
    elif error:
        title, text = "Not connected", f"The sign-in was cancelled or refused ({_html.escape(error[:80])}). You can close this tab."
    else:
        title, text = "Nothing to finish", "This sign-in link has expired or was already used. Start again from Xod."
    return HTMLResponse(f"""<!doctype html><meta charset="utf-8"><title>Xod · {title}</title>
<style>body{{margin:0;height:100vh;display:grid;place-items:center;background:#0f1222;color:#fffaf0;font:16px system-ui}}
div{{text-align:center;max-width:420px}}h1{{font:600 40px Georgia,serif;margin:.2em 0}}p{{color:#a39e97}}</style>
<div><div style="font-size:48px">🌙</div><h1>{title}</h1><p>{text}</p></div>""")


@app.post("/api/mcp/approve/{pid}")
async def mcp_approve_endpoint(pid: str, session_allow: bool = False):
    from app.services.mcp_client import mcp_hub
    return await mcp_hub.approve(pid, session_allow=session_allow)


@app.post("/api/mcp/decline/{pid}")
async def mcp_decline_endpoint(pid: str):
    from app.services.mcp_client import mcp_hub
    return {"success": mcp_hub.decline(pid)}


class RoutineCreate(BaseModel):
    name: Optional[str] = None
    instructions: str
    schedule: Optional[Dict[str, Any]] = None
    source: Optional[str] = None      # "chat:<session id>" or "task:<task id>": learn the steps from it
    kind: str = "task"                # "watch": silent when it finds nothing (services/delivery.py)
    notify_on: Optional[List[str]] = None   # outcomes that reach you: changed, done, failed, decision


class RoutineUpdate(BaseModel):
    name: Optional[str] = None
    instructions: Optional[str] = None
    schedule: Optional[Dict[str, Any]] = None
    enabled: Optional[bool] = None
    steps: Optional[List[str]] = None


class RoutineFromTemplate(BaseModel):
    template_id: str


@app.get("/api/routines")
async def routines_list_endpoint():
    from app.services import routines
    return {"routines": routines.list_all()}


@app.post("/api/routines")
async def routines_create_endpoint(req: RoutineCreate):
    from app.services import routines
    try:
        return {"success": True, "routine": routines.create(req.name or "", req.instructions, req.schedule, req.source,
                                                            kind=req.kind, notify_on=req.notify_on)}
    except ValueError as e:
        return {"success": False, "error": str(e)}


@app.patch("/api/routines/{rid}")
async def routines_update_endpoint(rid: str, req: RoutineUpdate):
    from app.services import routines
    r = routines.update(rid, **req.model_dump())
    return {"success": bool(r), "routine": r}


@app.get("/api/routines/{rid}/runs")
async def routine_runs_endpoint(rid: str):
    """Every run's record: started, finished, outcome, and whether (and how) it reached you."""
    from app.services import delivery
    return {"runs": delivery.runs(rid, 100)}


@app.post("/api/routines/{rid}/run")
async def routines_run_endpoint(rid: str):
    from app.services import routines
    return routines.run_now(rid)


@app.delete("/api/routines/{rid}")
async def routines_delete_endpoint(rid: str):
    from app.services import routines
    return {"success": routines.delete(rid)}


@app.get("/api/routines/templates")
async def routines_templates_endpoint():
    """Ready-made routines to start from (services/routines.py TEMPLATES)."""
    from app.services import routines
    return {"templates": routines.list_templates()}


@app.post("/api/routines/from-template")
async def routines_from_template_endpoint(req: RoutineFromTemplate):
    from app.services import routines
    try:
        return {"success": True, "routine": routines.create_from_template(req.template_id)}
    except ValueError as e:
        return {"success": False, "error": str(e)}


@app.get("/api/routines/suggest")
async def routines_suggest_endpoint(source: str):
    """Prefill for "Save as routine": the request and the steps that worked."""
    from app.services import routines
    from app.services.task_queue import task_queue
    instructions, name = "", ""
    if source.startswith("task:"):
        t = task_queue.get(source.split(":", 1)[1]) or {}
        instructions, name = t.get("request", ""), t.get("title", "")
    elif source.startswith("chat:"):
        msgs = get_session_messages(source.split(":", 1)[1])
        first = next((m for m in msgs if m.get("role") == "user"), None)
        instructions = (first or {}).get("content", "")
        name = (get_session(source.split(":", 1)[1]) or {}).get("title", "")
    return {"name": name[:80], "instructions": instructions, "steps": routines.steps_from(source)}


@app.get("/api/activity")
async def activity_list_endpoint(since: Optional[float] = None, limit: int = 200):
    """What Xod did (newest first), with which entries can be undone."""
    from app.services import activity
    return {"items": activity.recent(limit=min(limit, 1000), since=since)}


class UndoRequest(BaseModel):
    force: bool = False


@app.post("/api/activity/{entry_id}/undo")
async def activity_undo_endpoint(entry_id: str, req: UndoRequest):
    from app.services import activity
    return await asyncio.to_thread(activity.undo, entry_id, req.force)


@app.get("/api/doctor")
async def doctor_check():
    """Health of Xod's machinery (chat model, memory, browser, media, tasks, keys, recent errors)."""
    from app.services.doctor import doctor
    return await doctor.check()


class DoctorFixRequest(BaseModel):
    fix: str


@app.get("/api/self-edit")
async def self_edit_status():
    """Self-editing gate: tiers of the chat/editor model, settings, protected code, and the change history."""
    from app.services import self_edit
    return self_edit.status()


class SelfEditSettingsRequest(BaseModel):
    enabled: Optional[bool] = None
    auto_apply_green: Optional[bool] = None
    editor: Optional[Dict[str, Any]] = None
    clear_editor: Optional[bool] = None
    tier_overrides: Optional[Dict[str, str]] = None


@app.post("/api/self-edit/settings")
async def self_edit_settings(req: SelfEditSettingsRequest):
    from app.services import self_edit
    upd = {k: v for k, v in req.dict().items() if v is not None and k != "clear_editor"}
    if req.clear_editor:
        upd["editor"] = None
    self_edit.save_settings(upd)
    return self_edit.status()


class SelfEditRequest(BaseModel):
    goal: str
    files: Optional[List[str]] = None


@app.post("/api/self-edit/request")
async def self_edit_request(req: SelfEditRequest):
    from app.services import self_edit
    return await self_edit.request_change(req.goal, req.files, requested_by="you")


@app.post("/api/self-edit/{change_id}/{action}")
async def self_edit_action(change_id: str, action: str):
    from app.services import self_edit
    fn = {"approve": self_edit.approve, "reject": self_edit.reject, "revert": self_edit.revert}.get(action)
    if not fn:
        return {"ok": False, "detail": f"Unknown action {action}"}
    return {**fn(change_id), "status": self_edit.status()}


@app.get("/api/self-edit/{change_id}")
async def self_edit_change(change_id: str):
    from app.services import self_edit
    c = self_edit.get_change(change_id)
    return self_edit.public_change(c) if c else {"error": "not found"}


@app.post("/api/doctor/fix")
async def doctor_fix(req: DoctorFixRequest):
    from app.services.doctor import doctor
    res = await doctor.fix(req.fix)
    return {**res, "report": await doctor.check()}


class MaintenanceFixRequest(BaseModel):
    task_id: str


@app.post("/api/maintenance/fix")
async def maintenance_fix(req: MaintenanceFixRequest):
    """Phase 5: the Fix it button on a self-maintenance Needs-you card.
    Runs the manual path the card names (an existing doctor fix or the
    Phase 3 post-office repair) and completes the card on success."""
    from app.services import self_maintenance
    return await self_maintenance.run_manual_fix(req.task_id)


class _ChatResponse(StreamingResponse):
    async def stream_response(self, send):
        # A client can disappear while sending a chunk, with the generator
        # suspended at yield. Close it here in the same task and context.
        async with aclosing(self.body_iterator):
            await super().stream_response(send)


async def _counted(gen):
    """Counts replies in flight, so self-edits wait for quiet before the dev server reloads."""
    from app.services import self_edit
    self_edit.active_streams += 1
    try:
        async with aclosing(gen):
            async for chunk in gen:
                yield chunk
    finally:
        self_edit.active_streams -= 1


@app.get("/api/sessions/{session_id}/work/{work_id}")
async def chat_work_progress(session_id: str, work_id: str):
    from app.services import chat_work
    progress = await asyncio.to_thread(chat_work.sync, work_id, session_id)
    if not progress:
        raise HTTPException(status_code=404, detail="Work not found in this conversation")
    return progress


@app.post("/api/chat")
async def chat_endpoint(request: ChatRequest):
    """Streaming chat endpoint using Server-Sent Events (SSE) with persistent DB storage."""
    comparison_ep = None
    if request.fireworks_model:
        ep = llm_service.get_endpoint_info()
        if (request.source or request.route or ep.get("provider") != "fireworks"
                or request.fireworks_model not in ("glm-5p3-flash","minimax-m3p1-flash")):
            raise HTTPException(400, "Model comparison requires a desktop Fireworks chat.")
        comparison_ep = {**ep,"model":"accounts/fireworks/models/"+request.fireworks_model}
    # Ensure session exists or create new
    session_id = request.session_id
    is_new_session = False
    
    last_msg = request.messages[-1].get("content", "Research Session") if request.messages else "Research Session"
    if isinstance(last_msg, list):
        text_parts = [p.get("text", "") for p in last_msg if isinstance(p, dict) and p.get("type") == "text"]
        prompt_preview = " ".join(text_parts) if text_parts else "Visual Intelligence Audit"
    else:
        prompt_preview = str(last_msg)

    if not session_id or not get_session(session_id):
        title = prompt_preview[:35] + ("..." if len(prompt_preview) > 35 else "")
        session = create_session(title=title, persona=request.persona or "ultimate_researcher",
                                 source="phone" if request.source == "phone" else "desktop")
        session_id = session["id"]
        is_new_session = True
    else:
        session = get_session(session_id)

    # Save user message to persistent storage
    chat_turn_id = None
    if request.messages and request.messages[-1].get("role") == "user":
        user_text = prompt_preview if isinstance(last_msg, str) else json.dumps(last_msg)
        chat_turn_id = add_message(session_id=session_id, role="user", content=user_text)["id"]

    researcher = AgenticResearcher(persona=request.persona or "ultimate_researcher")

    async def event_generator():
        from app.services import activity
        activity.origin.set(f"chat:{session_id}")   # tool calls in this reply are logged against this chat
        activity.chat_turn.set(chat_turn_id)
        from app.services import llm_routing
        from app.services import inference_control
        response = None
        if (not request.source and request.messages and request.messages[-1].get("role") == "user"
                and isinstance(last_msg, str) and not request.attached_document and not request.voice
                and last_msg.strip().lower().startswith("/engine")):
            response = await inference_control.command(last_msg)
        if (response is None and not is_new_session and chat_turn_id and isinstance(last_msg, str)
                and not request.attached_document and not request.voice and not request.route and not request.source
                and request.persona in (None, "", "ultimate_researcher") and not inference_control.paused()):
            from app.services import download_table
            response = await asyncio.to_thread(download_table.followup, session_id, chat_turn_id,
                                               last_msg, request.active_workspace_path)
        researcher.desktop_resume = None
        tab_events = None
        if (response is None and not is_new_session and chat_turn_id and isinstance(last_msg, str)
                and not request.attached_document and not request.source):
            from app.services import browser_signin
            if browser_signin.CANCEL.fullmatch(last_msg.strip()) or browser_signin.signin_reply(last_msg):
                notice = await asyncio.to_thread(browser_signin.interrupt, last_msg)
                if notice:
                    response, cancelled_token = notice
                    if cancelled_token:
                        from app.services.browser_sandbox import browser_sandbox_service as sandbox
                        browser_signin.retire(sandbox, session_id, cancelled_token, response)
                        tab_events = [{"type":"signin_cancelled"}]
        if (response is None and not inference_control.paused() and not is_new_session and not request.source
                and not request.voice and not request.route and not request.attached_document):
            from app.services import desktop_resume
            researcher.desktop_resume = await asyncio.to_thread(desktop_resume.lookup, session_id, chat_turn_id, last_msg)
            if not researcher.desktop_resume and isinstance(last_msg,str) and request.persona in (None, "", "ultimate_researcher"):
                from app.services.browser_choice import tab_reply
                reply = await asyncio.to_thread(tab_reply, session_id, chat_turn_id, last_msg)
                if reply and reply.get("notice"):
                    response, tab_events = reply["notice"], reply.get("events")
                else:
                    researcher.desktop_resume = reply
        if response is not None or inference_control.paused():
            response = response or inference_control.PAUSED
            add_message(session_id=session_id, role="assistant", content=response, tool_events=tab_events)
            for ev in ({"type": "session_info", "session_id": session_id, "is_new": is_new_session},
                       {"type": "content", "content": response}, {"type": "done"}):
                yield f"data: {json.dumps(ev)}\n\n"
            return
        if (not researcher.desktop_resume and chat_turn_id and isinstance(last_msg, str) and not request.attached_document
                and not request.voice and not request.route and not request.source
                and request.persona in (None, "", "ultimate_researcher")):
            from app.services import chat_work
            follow_events = []
            follow = await chat_work.followup(session_id, chat_turn_id, last_msg.strip(), events=follow_events) if not is_new_session else None
            from app.services import job_inspection
            route_work = None if follow else job_inspection.route(last_msg, session_id)
            if route_work and route_work.get("error"):
                follow = route_work["error"]
            if not follow and not route_work:
                route_work = chat_work.classify(last_msg, request.active_workspace_path)
            if follow or route_work:
                mid = None
                if not follow:
                    try:
                        mid = chat_work.start(session_id, chat_turn_id, last_msg, request.active_workspace_path, route_work)
                    except ValueError as exc:
                        follow = str(exc)
                if follow:
                    add_message(session_id, "assistant", follow, tool_events=follow_events)
                yield f"data: {json.dumps({'type': 'session_info', 'session_id': session_id, 'is_new': is_new_session})}\n\n"
                yield f"data: {json.dumps({'type': 'content', 'content': follow or chat_work.START})}\n\n"
                if mid:
                    yield f"data: {json.dumps(chat_work.event(mid))}\n\n"
                yield 'data: {"type":"done"}\n\n'
                return
        from app.services import execution_context
        cloud_ep = llm_routing.cloud_endpoint() if request.route == "cloud" else None
        if comparison_ep:
            cloud_ep = comparison_ep
        if request.route == "cloud" and not cloud_ep:
            yield f"data: {json.dumps({'type': 'error', 'content': 'No cloud model is set up. Add an API key in Settings first.'})}\n\n"
            return
        route = llm_routing.start_turn(cloud_ep)
        yield f"data: {json.dumps({'type': 'session_info', 'session_id': session_id, 'is_new': is_new_session})}\n\n"
        from app.services import telemetry
        tele_token, tele_collector = telemetry.start_collection(client="phone" if request.source == "phone" else "desktop")
        from app.services import soul
        soul.note_busy(+1)
        try:   # what you said is how the companion learns (thanks, corrections, your interests, your name)
            felt = soul.learn_from_message(prompt_preview if isinstance(last_msg, str) else "")
            if request.voice:
                felt = soul.event("spoke") or felt
            if felt:
                yield f"data: {json.dumps({'type': 'soul', 'kind': felt.get('kind'), 'state': {k: felt[k] for k in ('stage', 'stage_name', 'bond', 'feeling', 'mood', 'stardust')}, 'evolved': felt.get('evolved')})}\n\n"
        except Exception as e:
            logger.debug(f"soul: {e}")

        # What you say about yourself is how Xod gets to know you (services/user_memory.py). On a cloud model the
        # small fact-finding call runs alongside the answer; on a local one it waits until the answer is done,
        # so it doesn't slow it down.
        from app.services import user_memory
        said = last_msg if isinstance(last_msg, str) else ""
        researcher.job_intro_reply = None
        if (not request.attached_document and not request.active_workspace_path and not request.voice
                and request.persona in (None, "", "ultimate_researcher")):
            from app.services import job_context
            researcher.job_intro_reply = await asyncio.to_thread(
                job_context.chat_introduction, session_id, chat_turn_id, said)
        learn_wanted, learn_turn, local_model = False, None, True
        try:
            from app.services import application_reply
            learn_wanted = (bool(user_memory.FORGET_ALL_RE.match(said)) or
                            (user_memory.worth_a_look(said) and not application_reply.is_form_answer(said)))
            from app.services.llm import LOCAL_PROVIDERS as _LOCAL_PROVIDERS
            local_model = llm_service.get_endpoint_info().get("provider") in _LOCAL_PROVIDERS and not route.endpoint
            if researcher.job_intro_reply:
                learn_wanted = False
            if learn_wanted and not local_model:
                learn_turn = user_memory.start_learning(said, via="phone" if request.source == "phone" else "")
        except Exception as e:
            logger.debug(f"memory: {e}")

        assistant_content = ""
        assistant_reasoning = ""
        tool_events = []
        # This turn's model calls get labelled by how it goes (services/turn_quality.py): your next message
        # (a correction, thanks, the same question again) and Xod's own check of the answer.
        from app.services import turn_quality
        turn = None
        try:
            turn = turn_quality.begin(session_id, said)
        except Exception as e:
            logger.debug(f"turn: {e}")

        try:
            from app.services import longform_context
            # Match against the actual thread before a checkpoint or the four-turn
            # router window can remove the only relevant line.
            from app.agent import thread_answer
            excerpt = None
            if (not request.attached_document and not request.active_workspace_path and not request.voice
                    and isinstance(last_msg, str) and request.persona in (None, "", "ultimate_researcher")):
                from app.agent import comparison_reply
                researcher.comparison_reply = await asyncio.to_thread(
                    comparison_reply.select, session_id, chat_turn_id, last_msg, request.messages)
                excerpt = thread_answer.select(request.messages)
            if researcher.desktop_resume:
                chat_messages = [{"role": "user", "content": researcher.desktop_resume["content"]}]
            elif researcher.job_intro_reply or getattr(researcher, "comparison_reply", None):
                chat_messages = request.messages[-1:]
            elif excerpt:
                researcher.thread_excerpt = excerpt
                chat_messages = request.messages[-1:]
            else:
                researcher.thread_reference = longform_context.window_reference(request.messages)
                if not request.source and not request.voice:
                    researcher.thread_reference += await asyncio.to_thread(
                        execution_context.reference, session_id, chat_turn_id, last_msg)
                chat_messages = await longform_context.prepare_chat(session_id, request.messages)
                if session_id and isinstance(last_msg, str):
                    try:
                        from app.services.user_memory import requested_history
                        researcher.thread_reference += await asyncio.to_thread(requested_history, last_msg, session_id)
                    except Exception:
                        logger.debug("Cross-chat lookup unavailable", exc_info=True)
            async with aclosing(researcher.run_research_stream(
                messages=chat_messages,
                active_workspace_path=request.active_workspace_path,
                attached_document=request.attached_document,
                spoken=bool(request.voice),
            )) as events:
                async for event in events:
                    event_type = event.get("type")
                    if event_type in ("lookup_clarification", "tab_clarification", "tab_reprompt", "desktop_retry", "lookup_export_retry"):
                        tool_events.append(event)
                        continue
                    if event_type == "content":
                        assistant_content += event.get("content", "")
                    elif event_type == "reasoning":
                        assistant_reasoning += event.get("content", "")
                    elif event_type in (
                        "tool_call", "tool_result", "scorecard",
                        "swarm_plan", "subagent_status", "subagent_tool_call",
                        "subagent_tool_result", "swarm_complete", "build_done", "jobs"
                    ):
                        tool_events.append(event)
                    if event_type == "build_done" and (event.get("check") or {}).get("ok"):
                        try:
                            grown = soul.event("built", event.get("title") or "")
                            if grown.get("evolved"):
                                yield f"data: {json.dumps({'type': 'soul', 'state': {k: grown[k] for k in ('stage', 'stage_name', 'bond', 'feeling', 'mood')}, 'evolved': grown['evolved']})}\n\n"
                        except Exception:
                            pass
                    if event_type == "build_done" and (event.get("project") or {}).get("slug"):
                        try:
                            from app.services.project_storage import project_storage_service as project_storage
                            project_storage.assign_session_to_project(session_id, event["project"]["slug"])
                        except Exception as e:
                            logger.warning(f"couldn't file the chat under the new project: {e}")

                    yield f"data: {json.dumps(event)}\n\n"

                    # Starting delegated work is a receipt, not a result. Close the
                    # planner stream before it can independently perform the same job.
                    if event_type == "tool_result" and event.get("name") == "xod_task":
                        receipt = event.get("data")
                        if (isinstance(receipt, dict) and receipt.get("success")
                                and receipt.get("type") == "ack" and receipt.get("task_id")):
                            notice = ("I queued this in Tasks (" + str(receipt["task_id"]) +
                                      "). The result is still pending.")
                            assistant_content += notice
                            yield f"data: {json.dumps({'type':'content','content':notice})}\n\n"
                            break

            note = execution_context.footer(tool_events)
            if note:
                assistant_content += note
                yield f"data: {json.dumps({'type':'content','content':note})}\n\n"

            # A finished answer leaves a little stardust (js/joy.js: give it back to Xod as a treat).
            if assistant_content.strip():
                try:
                    done = soul.event("success")
                    if done.get("earned") or done.get("evolved"):
                        yield f"data: {json.dumps({'type': 'soul', 'state': {k: done[k] for k in ('stage', 'stage_name', 'bond', 'feeling', 'mood', 'stardust')}, 'earned': done.get('earned', 0), 'evolved': done.get('evolved')})}\n\n"
                except Exception:
                    pass

            if learn_wanted:
                # Never holds up the chat: a cloud model has usually finished by now (it ran alongside the answer);
                # a local one starts now. Either way the page asks for the result and shows it when it's in.
                try:
                    if learn_turn is None:
                        learn_turn = user_memory.start_learning(said, via="phone" if request.source == "phone" else "")
                    else:
                        task = user_memory._turns.get(learn_turn, {}).get("task")
                        if task is not None:
                            await asyncio.wait([task], timeout=2)
                    got = user_memory.turn_result(learn_turn)
                    if got.get("done"):
                        if got.get("learned") or got.get("forgot"):
                            yield f"data: {json.dumps({'type': 'memory', **got})}\n\n"
                    else:
                        yield f"data: {json.dumps({'type': 'memory_pending', 'turn': learn_turn})}\n\n"
                except Exception as e:
                    logger.debug(f"memory: {e}")

            # Telemetry (slice 1): the record of the call that actually served
            # this answer rides back as the final event; the same record is
            # already appended to the local telemetry store.
            try:
                if request.fireworks_model:
                    usage = execution_context.usage(route.call_records or tele_collector["records"])
                    yield f"data: {json.dumps({'type':'model_usage','models':usage})}\n\n"
                served = telemetry.last_record(tele_collector)
                if served:
                    yield f"data: {json.dumps({'type': 'telemetry', 'record': served})}\n\n"
            except Exception as e:
                logger.debug(f"telemetry emit: {e}")

            # Smart routing: say which model answered and what it cost, or offer a stronger one.
            if route.endpoint:
                yield f"data: {json.dumps({'type': 'route_info', 'model': route.endpoint.get('label') or route.endpoint['model'], 'reason': route.escalated_reason, 'cost_usd': round(route.cost_usd, 4), 'calls': route.cloud_calls})}\n\n"
            elif llm_routing.should_offer():
                ep = llm_routing.cloud_endpoint()
                yield f"data: {json.dumps({'type': 'escalation_offer', 'model': ep['label'], 'est_cost_usd': llm_routing.estimate_turn_cost(request.messages, ep), 'failures': route.failures})}\n\n"

        except Exception as e:
            logger.exception(f"Chat stream exception: {e}")
            err_event = {"type": "error", "content": f"Server error: {str(e)}"}
            yield f"data: {json.dumps(err_event)}\n\n"
        finally:
            soul.note_busy(-1)
            telemetry.end_collection(tele_token)
            try:
                turn_quality.finish(turn, assistant_content, [e.get("name") for e in tool_events if e.get("type") == "tool_call" and e.get("name")])
            except Exception as e:
                logger.debug(f"turn: {e}")
            try:   # this turn becomes part of Xod's memory of your chats (services/recall.py)
                from app.services import recall
                recall.schedule_index(4)
            except Exception:
                pass
            # Get ready for the next question while this answer is read: re-read the router's prompt if a long
            # prompt pushed it out of the model server's cache, and keep the browser up (services/warmup.py).
            try:
                from app.services import warmup
                warmup.after_turn(tool_events, spoken=bool(request.voice), session_id=session_id)
            except Exception:
                pass
            # Persist assistant response to SQLite database
            if assistant_content or assistant_reasoning or tool_events:
                add_message(
                    session_id=session_id,
                    role="assistant",
                    content=assistant_content,
                    reasoning=assistant_reasoning,
                    tool_events=tool_events
                )
                try:
                    from app.services.trace_recorder import record_trace
                    last_user_query = ""
                    for m in reversed(request.messages):
                        if m.get("role") == "user":
                            last_user_query = m.get("content", "")
                            break
                    record_trace(
                        source="chat",
                        query=last_user_query,
                        tool_calls=[{"name": e.get("name") or e.get("tool", "unknown"), "event": e} for e in tool_events if e.get("type") in ("tool_call", "subagent_tool_call")],
                        outcome=assistant_content[:1000],
                        success=True,
                        model=settings.llm_model
                    )
                except Exception:
                    pass

    return _ChatResponse(
        _counted(event_generator()),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no"
        }
    )

@app.get("/api/hosts")
async def hosts_list_endpoint():
    """Saved hosts with live state merged in (DEVICE-ROUTING-SPEC slice 1).
    On first run the registry imports the backends this install already has
    configured, so a pre-existing backend is listed with no setup action."""
    from app.services import hosts
    return await hosts.list_hosts_with_state()


class HostActiveRequest(BaseModel):
    host_id: str


@app.post("/api/hosts/active")
async def hosts_set_active_endpoint(req: HostActiveRequest):
    """Switches the backend new chats use, through the same persistence the
    endpoint resolution reads. An unreachable local host fails with a plain
    error and changes nothing; nothing is ever silently substituted."""
    from app.services import hosts
    return await hosts.set_active(req.host_id)


@app.get("/api/config")
async def get_config():
    """Returns safe masked configuration and status."""
    from app.config import maybe_heal_secrets
    from app.services import setup_wizard
    await asyncio.to_thread(maybe_heal_secrets)   # a snapshot built during a key store outage heals itself first
    key = settings.trustmrr_api_key
    masked_key = ""
    if key:
        masked_key = key[:7] + "..." + key[-4:] if len(key) > 11 else "******"

    you_key = settings.you_api_key
    masked_you_key = ""
    if you_key:
        masked_you_key = you_key[:7] + "..." + you_key[-4:] if len(you_key) > 11 else "******"

    yt_key = settings.youtube_api_key
    masked_yt_key = ""
    if yt_key:
        masked_yt_key = yt_key[:7] + "..." + yt_key[-4:] if len(yt_key) > 11 else "******"

    tav_key = settings.tavily_api_key
    masked_tav_key = ""
    if tav_key:
        masked_tav_key = tav_key[:7] + "..." + tav_key[-4:] if len(tav_key) > 11 else "******"

    from app.services.storage import get_setting

    return {
        "trustmrr_configured": bool(key),
        "trustmrr_masked_key": masked_key,
        "you_configured": bool(you_key),
        "you_masked_key": masked_you_key,
        "tavily_configured": bool(tav_key),
        "tavily_masked_key": masked_tav_key,
        "youtube_configured": bool(yt_key),
        "youtube_masked_key": masked_yt_key,
        "llm_provider": settings.llm_provider,
        "llm_base_url": settings.llm_base_url,
        "llm_model": settings.llm_model,
        "model_configuration": setup_wizard.configuration(),
        "inference_paused": settings.inference_paused,
        "llm_auto_model": auto_model_enabled(),
        "allow_local_inference": inference_policy.allowed(),
        "inference": inference_policy.route_state(),
        "has_openai_key": llm_service._tier_key_ready("openai"),
        "has_anthropic_key": llm_service._tier_key_ready("anthropic"),
        "has_gemini_key": llm_service._tier_key_ready("gemini"),
        "has_groq_key": llm_service._tier_key_ready("groq"),
        "has_openrouter_key": llm_service._tier_key_ready("openrouter"),
        "has_fireworks_key": llm_service._tier_key_ready("fireworks"),
        "has_tavily_key": bool(tav_key),
        "has_huggingface_token": bool(settings.huggingface_token),
        "huggingface_masked_token": (settings.huggingface_token[:4] + "..." + settings.huggingface_token[-4:]) if len(settings.huggingface_token) > 8 else ("Configured" if settings.huggingface_token else ""),
        "agora_configured": bool(settings.agora_app_id and settings.agora_app_certificate),
        "agora_app_id_configured": bool(settings.agora_app_id),
        "agora_app_id_masked": (settings.agora_app_id[:4] + "..." + settings.agora_app_id[-4:]) if len(settings.agora_app_id) > 8 else ("Configured" if settings.agora_app_id else ""),
        "agora_app_certificate_configured": bool(settings.agora_app_certificate),
        "agora_customer_id_configured": bool(settings.agora_customer_id),
        "agora_customer_id_masked": (settings.agora_customer_id[:4] + "..." + settings.agora_customer_id[-4:]) if len(settings.agora_customer_id) > 8 else ("Configured" if settings.agora_customer_id else ""),
        "agora_customer_secret_configured": bool(settings.agora_customer_secret),
        "agora_tree_inbox_ssh": get_setting("agora_tree_inbox_ssh", ""),
        "agora_tree_inbox_dir": get_setting("agora_tree_inbox_dir", ""),
    }

def _vault_refusal() -> HTTPException:
    """The Keychain refused a save: answer with the vault's own explanation
    (the same words the model switcher banner uses) instead of a bare 500."""
    from app.services import keychain
    return HTTPException(status_code=400, detail=keychain.problem()
                         or "macOS isn't letting Xod reach its saved keys right now.")


@app.post("/api/config")
async def update_config(req: ConfigUpdateRequest):
    """Updates settings and persists to .env. A Keychain refusal on a key
    save answers with the vault's problem text instead of a bare 500."""
    from app.services import keychain
    try:
        out = await _update_config_apply(req)
    except keychain.Unreadable:
        raise _vault_refusal()
    try:
        # Observability (services/event_log.py): which configuration fields were
        # set, by name only. Values never enter the log: a key field's name says
        # a key was set, never what it is.
        from app.services import event_log
        changed = sorted(k for k, v in req.model_dump().items() if v is not None)
        if changed:
            event_log.emit("config.changed", actor="user", payload={"fields": changed})
    except Exception:
        pass
    return out


async def _update_config_apply(req: ConfigUpdateRequest):
    """Updates settings and persists to .env."""
    from app.services import setup_wizard
    choice = None
    if any(v is not None for v in (req.llm_provider, req.llm_model, req.llm_base_url)):
        provider = req.llm_provider if req.llm_provider is not None else settings.llm_provider
        changed_provider = provider != settings.llm_provider
        defaults = setup_wizard.configuration()["defaults"].get(provider, {})
        model = req.llm_model if req.llm_model is not None else (
            defaults.get("model", "") if changed_provider else settings.llm_model)
        base_url = req.llm_base_url if req.llm_base_url is not None else (
            "" if changed_provider else settings.llm_base_url)
        choice = setup_wizard.validate_choice(provider, model, base_url)
        if not choice["success"]:
            # Reject before saving any keys or unrelated settings.
            raise HTTPException(status_code=400, detail=choice["error"])
    if req.trustmrr_api_key is not None:
        key_val = req.trustmrr_api_key.strip()
        update_env_variable("TRUSTMRR_API_KEY", key_val)
        trustmrr_client.set_api_key(key_val)

    if req.you_api_key is not None:
        you_val = req.you_api_key.strip()
        update_env_variable("YOU_API_KEY", you_val)
        you_client.set_api_key(you_val)

    if req.tavily_api_key is not None:
        tav_val = req.tavily_api_key.strip()
        update_env_variable("TAVILY_API_KEY", tav_val)
        tavily_client.set_api_key(tav_val)

    if req.youtube_api_key is not None:
        yt_val = req.youtube_api_key.strip()
        update_env_variable("YOUTUBE_API_KEY", yt_val)
        youtube_client.set_api_key(yt_val)

    if req.llm_auto_model is not None:
        from app.services import auto_model
        auto_model.set_auto_enabled(bool(req.llm_auto_model))

    if req.allow_local_inference is not None:
        # The cloud-first opt-in itself (R11): a person flipping this is the
        # choice; the decision is persisted and logged by the policy module.
        inference_policy.set_allowed(bool(req.allow_local_inference), source="user_setting")

    if req.openai_api_key is not None:
        update_env_variable("OPENAI_API_KEY", req.openai_api_key.strip())

    if req.gemini_api_key is not None:
        update_env_variable("GEMINI_API_KEY", req.gemini_api_key.strip())

    if req.groq_api_key is not None:
        update_env_variable("GROQ_API_KEY", req.groq_api_key.strip())

    if req.anthropic_api_key is not None:
        update_env_variable("ANTHROPIC_API_KEY", req.anthropic_api_key.strip())

    if req.agora_app_id is not None:
        update_env_variable("AGORA_APP_ID", req.agora_app_id.strip())

    if req.agora_app_certificate is not None:
        update_env_variable("AGORA_APP_CERTIFICATE", req.agora_app_certificate.strip())

    if req.agora_customer_id is not None:
        update_env_variable("AGORA_CUSTOMER_ID", req.agora_customer_id.strip())

    if req.agora_customer_secret is not None:
        update_env_variable("AGORA_CUSTOMER_SECRET", req.agora_customer_secret.strip())

    if req.agora_tree_inbox_ssh is not None:
        from app.services.storage import set_setting
        set_setting("agora_tree_inbox_ssh", req.agora_tree_inbox_ssh.strip())

    if req.agora_tree_inbox_dir is not None:
        from app.services.storage import set_setting
        set_setting("agora_tree_inbox_dir", req.agora_tree_inbox_dir.strip())

    if req.openrouter_api_key is not None:
        update_env_variable("OPENROUTER_API_KEY", req.openrouter_api_key.strip())

    if req.fireworks_api_key is not None:
        update_env_variable("FIREWORKS_API_KEY", _clean_api_key(req.fireworks_api_key))

    if req.huggingface_token is not None:
        hf_val = req.huggingface_token.strip()
        update_env_variable("HUGGINGFACE_TOKEN", hf_val)
        update_env_variable("HF_TOKEN", hf_val)
        media_model_manager.set_hf_token(hf_val)

    if choice and any(choice[k] != getattr(settings, f"llm_{k}") for k in ("provider", "model", "base_url")):
        result = setup_wizard.choose(choice["provider"], choice["model"], choice["base_url"])
        if not result["success"]:
            raise HTTPException(status_code=400, detail=result["error"])
    switched = setup_wizard.prefer_key()                  # a key just saved wins while the model is still Xod's pick
    msg = f"Settings updated. Xod now answers with {switched['label']} (your API key)." if switched["switched"] else "Settings updated successfully."
    return {"status": "success", "message": msg, "switched_to": switched.get("provider") if switched["switched"] else None}

class TavilyTestRequest(BaseModel):
    tavily_api_key: Optional[str] = None

@app.post("/api/tavily/test")
async def test_tavily_connection(payload: Optional[TavilyTestRequest] = None):
    """Tests Tavily AI API key and connectivity."""
    k = payload.tavily_api_key if payload else None
    res = await tavily_client.verify_key(k)
    if res.get("valid") and (k or tavily_client.api_key):
        clean_key = (k or tavily_client.api_key).strip()
        settings.tavily_api_key = clean_key
        update_env_variable("TAVILY_API_KEY", clean_key)
        tavily_client.set_api_key(clean_key)
    return res

class TavilySearchRequest(BaseModel):
    query: str
    count: int = 5
    search_depth: str = "basic"
    include_answer: bool = True

@app.post("/api/tavily/search")
async def search_tavily_endpoint(req: TavilySearchRequest):
    """Direct search endpoint for Tavily AI."""
    return await tavily_client.search(
        query=req.query,
        count=req.count,
        search_depth=req.search_depth,
        include_answer=req.include_answer
    )

class YouTubeTestRequest(BaseModel):
    youtube_api_key: Optional[str] = None

@app.post("/api/youtube/test")
async def test_youtube_key_endpoint(req: Optional[YouTubeTestRequest] = None):
    """Tests YouTube Data API v3 key validity."""
    k = req.youtube_api_key if req else None
    return await youtube_client.test_key(k)

@app.get("/api/youtube/channel/{identifier}")
async def youtube_channel_endpoint(identifier: str):
    """Inspects YouTube channel statistics and recent uploads."""
    return await youtube_client.inspect_channel(identifier)

class MediaDownloadRequest(BaseModel):
    url_or_query: str
    format_type: str = "auto"
    output_dir: Optional[str] = None

@app.post("/api/media/download")
async def media_download_endpoint(req: MediaDownloadRequest):
    """Downloads YouTube video or extracts audio song directly to host ~/Downloads."""
    from app.services.media_downloader import media_downloader_service
    return await media_downloader_service.download(
        url_or_query=req.url_or_query,
        format_type=req.format_type,
        output_dir=req.output_dir
    )

@app.post("/api/media/info")
async def media_info_endpoint(req: MediaDownloadRequest):
    """Fetches media metadata (title, uploader, duration, thumbnail) without downloading."""
    from app.services.media_downloader import media_downloader_service
    return await media_downloader_service.get_info(req.url_or_query)

@app.get("/api/swarm/status")
async def get_swarm_status_endpoint():
    """Returns available model tiers and subagent specialist profiles."""
    from app.agent.swarm import SPECIALIST_ARCHETYPES
    tiers = llm_service.get_available_tiers()
    return {
        "conductor": "Xod",
        "tiers": tiers,
        "specialists": SPECIALIST_ARCHETYPES
    }

def _clean_api_key(key: str) -> str:
    """A pasted key, minus what copying tends to add: spaces and line breaks anywhere, invisible characters,
    quotes (straight or curly), and a leading "Bearer " or "NAME=" from a config line."""
    k = re.sub(r"[\s\u200b-\u200f\u2028\u2029\u2060\ufeff\u00a0]", "", key or "")
    k = k.strip("'\"\u2018\u2019\u201c\u201d`")
    if k.lower().startswith("bearer"):
        k = k[6:]
    m = re.match(r"^[A-Z_]+=(.+)$", k)
    if m:
        k = m.group(1).strip("'\"")
    return k


@app.post("/api/fireworks/test")
async def test_fireworks_connection(payload: Optional[Dict[str, str]] = None):
    """Tests the Fireworks AI API key and model connectivity."""
    key = (payload.get("fireworks_api_key") if payload else None) or settings.fireworks_api_key
    if not key or not key.strip():
        return {"valid": False, "message": "No Fireworks API key provided."}

    clean_key = _clean_api_key(key)
    if not clean_key:
        return {"valid": False, "message": "No Fireworks API key provided."}
    tested_saved = not (payload and (payload.get("fireworks_api_key") or "").strip())
    # What was tested, without showing the key: its first characters and its length.
    shape = f"the {'saved' if tested_saved else 'pasted'} key starts with \"{clean_key[:3]}\" and is {len(clean_key)} characters long"
    if not clean_key.startswith("fw_"):
        return {"valid": False, "message": (
            f"That doesn't look like a Fireworks API key: {shape}, but Fireworks keys start with \"fw_\" and are about 25-50 "
            "characters. You may have copied the key's name or ID instead of the key itself. On fireworks.ai open "
            "Settings → API Keys, create a key and copy the secret it shows (it's only shown once).")}

    try:
        async with httpx.AsyncClient(timeout=10.0) as client:
            res = await client.get(
                "https://api.fireworks.ai/inference/v1/models",
                headers={"Authorization": f"Bearer {clean_key}"}
            )
            if res.status_code == 200:
                data = res.json()
                models = data.get("data", [])
                if not tested_saved:     # the saved one stays as it is (it may be a 1Password reference)
                    settings.fireworks_api_key = clean_key
                    update_env_variable("FIREWORKS_API_KEY", clean_key)
                return {
                    "valid": True,
                    "message": f"Connected to Fireworks AI! ({len(models)} models available)",
                    "models_count": len(models)
                }
            elif res.status_code in (401, 403):
                err_detail = ""
                try:
                    err_json = res.json()
                    err_detail = err_json.get("error", {}).get("message") or err_json.get("message", "")
                except Exception:
                    pass
                msg = f"Fireworks turned this key down (HTTP {res.status_code}"
                msg += f": {err_detail.rstrip('.')}). " if err_detail else "). "
                msg += (f"For reference, {shape}. If that matches your key, it may have been deleted or not finished "
                        "creating on fireworks.ai; create a new one under Settings → API Keys and paste the whole secret.")
                return {"valid": False, "message": msg}
            else:
                err_detail = ""
                try:
                    err_json = res.json()
                    err_detail = err_json.get("error", {}).get("message") or err_json.get("message", "")
                except Exception:
                    err_detail = res.text[:120]
                return {"valid": False, "message": f"Fireworks returned HTTP {res.status_code}: {err_detail}"}
    except Exception as e:
        return {"valid": False, "message": f"Connection error: {str(e)}"}

@app.post("/api/trustmrr/test")
async def test_trustmrr_connection():
    """Tests the TrustMRR API key."""
    res = await trustmrr_client.verify_key()
    return res

class YouTestRequest(BaseModel):
    you_api_key: Optional[str] = None

@app.post("/api/you/test")
async def test_you_connection(payload: Optional[YouTestRequest] = None):
    """Tests the You.com API key. A pasted key is verified before it is stored and saved
    only if it works, so a typo can't overwrite a working saved key (the Tavily test has
    always worked this way; the Settings page used to save first and test second)."""
    k = payload.you_api_key if payload else None
    res = await you_client.verify_key(k)
    if res.get("valid") and (k or you_client.api_key):
        clean_key = (k or you_client.api_key).strip()
        settings.you_api_key = clean_key
        update_env_variable("YOU_API_KEY", clean_key)
        you_client.set_api_key(clean_key)
    return res

@app.get("/api/trustmrr/categories")
async def list_categories():
    return {"categories": VALID_CATEGORIES, "sorts": VALID_SORTS}

@app.get("/api/trustmrr/deals")
async def get_deals(category: Optional[str] = None, max_multiple: Optional[float] = None):
    """Direct deal screening endpoint."""
    res = await trustmrr_client.get_acquisition_deals(category=category, max_multiple=max_multiple)
    return res

@app.get("/api/llm/models")
async def get_llm_models(provider: Optional[str] = None, key_profile: Optional[str] = None):
    """Lists models available from the currently configured or requested provider.

    With key_profile, detection runs against that key profile's key, and the model ids it
    returns are stored on the profile as that key's allowed models."""
    models = await llm_service.list_models(provider_override=provider, key_profile_id=key_profile)
    loaded_model = None
    for m in models:
        if m.get("is_loaded"):
            loaded_model = m.get("id")
            break
    if key_profile:
        from app.services import key_profiles
        prov = provider or settings.llm_provider
        if key_profiles.is_key_provider(prov):
            try:
                key_profiles.set_models(prov, key_profile, [m.get("id") for m in models if m.get("id")])
            except ValueError as e:
                raise HTTPException(status_code=400, detail=str(e))
    return {
        "models": models,
        "current_model": settings.llm_model,
        "loaded_model": loaded_model
    }


# ---- API key profiles (services/key_profiles.py) -------------------------------------
# Named keys per cloud provider. Responses only ever carry masked keys.

class KeyProfileCreate(BaseModel):
    provider: str
    name: str
    key: Optional[str] = None


class KeyProfileRename(BaseModel):
    provider: str
    name: str


class KeyProfileKey(BaseModel):
    provider: str
    key: str


class KeyProfileRef(BaseModel):
    provider: str


@app.get("/api/llm/key-profiles")
async def get_key_profiles(provider: str):
    from app.services import key_profiles
    if not key_profiles.is_key_provider(provider):
        raise HTTPException(status_code=400, detail=f"{provider} does not use API keys.")
    return key_profiles.list_profiles(provider)


@app.post("/api/llm/key-profiles")
async def create_key_profile(req: KeyProfileCreate):
    from app.services import key_profiles, keychain
    try:
        return key_profiles.create_profile(req.provider, req.name, req.key or "")
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except keychain.Unreadable:
        raise _vault_refusal()


@app.post("/api/llm/key-profiles/{profile_id}/rename")
async def rename_key_profile(profile_id: str, req: KeyProfileRename):
    from app.services import key_profiles, keychain
    try:
        return key_profiles.rename_profile(req.provider, profile_id, req.name)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except keychain.Unreadable:
        raise _vault_refusal()


@app.post("/api/llm/key-profiles/{profile_id}/key")
async def set_key_profile_key(profile_id: str, req: KeyProfileKey):
    from app.services import key_profiles, keychain
    try:
        return key_profiles.set_profile_key(req.provider, profile_id, req.key)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except keychain.Unreadable:
        raise _vault_refusal()


@app.post("/api/llm/key-profiles/{profile_id}/activate")
async def activate_key_profile(profile_id: str, req: KeyProfileRef):
    from app.services import key_profiles, keychain
    try:
        return key_profiles.set_active(req.provider, profile_id)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except keychain.Unreadable:
        raise _vault_refusal()


@app.delete("/api/llm/key-profiles/{profile_id}")
async def delete_key_profile(profile_id: str, provider: str):
    from app.services import key_profiles, keychain
    try:
        return key_profiles.delete_profile(provider, profile_id)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except keychain.Unreadable:
        raise _vault_refusal()


# ---- Usage ledger (services/usage_ledger.py) ------------------------------------------

@app.get("/api/usage/summary")
async def get_usage_summary(range: str = "today"):
    """Token and cost totals from the per-call ledger: by model, by key profile, by day.
    Costs are estimates from the dated reference price table; records whose tokens were
    estimated (the provider reported no usage) are counted separately from api-reported ones."""
    from app.services import usage_ledger
    if range not in usage_ledger.RANGES:
        raise HTTPException(status_code=400, detail="range must be one of: today, 7d, all")
    return await asyncio.to_thread(usage_ledger.summary, range)


class UsageEstimateRequest(BaseModel):
    provider: Optional[str] = None
    model: Optional[str] = None
    messages: Optional[List[Dict[str, Any]]] = None
    text: Optional[str] = None
    max_tokens: Optional[int] = None


@app.post("/api/usage/estimate")
async def post_usage_estimate(req: UsageEstimateRequest):
    """A pre-flight estimate for a call that has not run: input tokens from the prompt's
    size, output tokens from the call's budget, cost from the reference price table.
    Everything returned is labeled an estimate."""
    from app.services import usage_ledger
    info = llm_service.get_endpoint_info()
    provider = req.provider or info["provider"]
    model = req.model or info["model"]
    if req.messages is not None:
        prompt_chars = len(json.dumps(req.messages))
    else:
        prompt_chars = len(req.text or "")
    return usage_ledger.estimate(provider, model, prompt_chars, req.max_tokens)

@app.get("/api/llm/auto-pick")
async def get_llm_auto_pick(provider: Optional[str] = None):
    """Auto mode's current pick for a provider, with the full ranked list and the
    reason for every rank. Ranks the same models the Detect Models flow returns."""
    from app.services import auto_model
    models = await llm_service.list_models(provider_override=provider)
    ids = [m.get("id") for m in models if m.get("id")]
    result = auto_model.rank_models(provider or settings.llm_provider, ids)
    result["enabled"] = auto_model.auto_enabled()
    result["current_model"] = settings.llm_model
    return result


@app.get("/api/llm/vibench")
async def get_llm_vibench():
    """The bundled ViBench snapshot Auto ranks from, served so the Settings page
    can show the basis of every pick (dated, attributed, never live data)."""
    from app.services import auto_model
    return auto_model.load_snapshot()


@app.get("/api/lmstudio/status")
async def get_lmstudio_status():
    """Fetches real-time status and loaded instances from LM Studio native v1 API. "active" says which model answers
    chats: with a cloud provider set up, that one (the header shows it as ready even when LM Studio is off)."""
    info = llm_service.get_endpoint_info()
    # LM Studio's details only matter when it's the provider (asking a port nobody listens on takes ~2 s on Windows).
    status = await llm_service.get_lmstudio_status() if info.get("provider") in ("lm_studio", "xod") else {
        "online": False, "server_url": llm_service.get_lmstudio_native_base(), "loaded_model": None, "models": [], "total_models": 0}
    from app.services.llm import CLOUD_PROVIDERS
    if info.get("provider") in CLOUD_PROVIDERS:
        from app.services import keychain
        status = {**status, "active": {"cloud": True, "provider": info["provider"], "ready": info.get("api_key") not in ("", "missing", None),
                                       "model": str(info.get("model") or "").split("/")[-1], "keys_locked": bool(keychain.problem())}}
    elif info.get("provider") == "ollama":
        from app.services.ollama_context import status as ollama_status
        status = {**status, "active": await ollama_status(info["base_url"], info["model"])}
    elif info.get("provider") == "local":
        from app.services.autoconnect import local_status
        status = {**status, "active": await local_status(info["base_url"], info["model"])}
    elif info.get("provider") == "underkeel":
        # Underkeel answers through its own status, never LM Studio's: this is
        # what the header renders, and without the branch an Underkeel brain
        # fell through to LM Studio's (unqueried, offline) state and the header
        # read "AI offline" while a model was picked and loaded. The state is
        # setup_wizard.brain_state() — the same one every surface renders.
        from app.services import setup_wizard
        brain = await setup_wizard.brain_state()
        status = {**status, "active": {"provider": "underkeel", "server": "Underkeel",
                                       "model": brain.get("answering_model") or info.get("model"),
                                       "ready": brain.get("state") == "ready",
                                       "state": brain.get("state"),
                                       "online": brain.get("online"),
                                       "problem": brain.get("problem")}}
    elif info.get("provider") == "xod":
        # The built-in engine: ready when its model is on this computer (it starts on the first chat). LM Studio's state
        # isn't this one's, so it doesn't decide what the header says.
        from app.services import local_engine as le
        repo = str(info.get("model") or "")
        entry = le.catalog_entry(repo) or {}
        ready = le.is_downloaded(repo)
        status = {**status, "active": {"provider": "local", "server": "Built-in", "model": entry.get("label") or repo.split("/")[-1],
                                       "ready": ready, "problem": None if ready else "The built-in model isn't downloaded yet (Settings → Models)."}}
    return status

@app.get("/api/crew")
async def crew_list(waiting: int = 0):
    """The Crew (services/crew.py): jobs Xod hands to coding agents (Muse, natively), their steps and what they ask.
    waiting=1 is the needs-your-OK chip's poll: only jobs waiting on you, not
    the whole board (tens of KB) every four seconds."""
    from app.services import crew
    jobs = crew.jobs(active_only=True) if waiting else crew.jobs()
    return {"jobs": [j for j in jobs if j["status"] == "waiting"] if waiting else jobs}


class CrewStart(BaseModel):
    task: str
    folder: Optional[str] = ""
    title: Optional[str] = ""
    agent: Optional[str] = ""
    isolate: Optional[bool] = None


@app.post("/api/crew")
async def crew_start(req: CrewStart):
    from app.services import crew
    try:
        return {"success": True, "job": await crew.start(req.task, req.folder or "", req.title or "", agent=req.agent or "", isolate=req.isolate)}
    except crew.CrewError as e:
        return {"success": False, "error": str(e)}


@app.get("/api/crew/settings/muse-tools")
async def crew_muse_tools():
    """Muse's own tools (MCP servers in its settings) and which ones Crew jobs get (each slows Muse's start)."""
    from app.services import crew
    return crew.muse_tools()


class CrewTools(BaseModel):
    names: List[str]


@app.post("/api/crew/settings/muse-tools")
async def crew_set_muse_tools(req: CrewTools):
    from app.services import crew
    return crew.set_muse_tools(req.names)


class CrewAutoApprove(BaseModel):
    on: Optional[bool] = None
    mode: Optional[str] = None            # off | always | away | pause | resume
    pause_minutes: Optional[float] = None
    away_minutes: Optional[int] = None


@app.get("/api/crew/settings/auto-approve")
async def crew_auto_approve():
    """Whether Xod approves everything Muse asks (its own Muse jobs and the Muse app's cards), and the last one."""
    from app.services import muse_app
    return muse_app.status()


@app.post("/api/crew/settings/auto-approve")
async def crew_set_auto_approve(req: CrewAutoApprove):
    from app.services import muse_app
    if req.away_minutes is not None:
        muse_app.set_away_minutes(req.away_minutes)
    if req.mode:
        try:
            return muse_app.set_mode(req.mode, req.pause_minutes)
        except ValueError as e:
            raise HTTPException(status_code=400, detail=str(e))
    if req.on is not None:
        return muse_app.set_enabled(req.on)
    return muse_app.status()


@app.post("/api/crew/settings/auto-approve/accessibility/open-settings")
async def crew_accessibility_open_settings():
    """Guided repair, user-triggered: open the exact Settings pane for Xod's Accessibility grant."""
    from app.services import permissions
    return permissions.open_accessibility_settings()


@app.post("/api/crew/settings/auto-approve/accessibility/reset-grant")
async def crew_accessibility_reset_grant():
    """Guided repair, user-triggered: clear Xod's OWN stale Accessibility entry and ask macOS again.
    Refuses when the running process cannot prove which app it is (see services/permissions.py)."""
    from app.services import permissions
    return permissions.reset_own_grant()


@app.post("/api/crew/settings/auto-approve/accessibility/reset-partner-grant")
async def crew_accessibility_reset_partner_grant():
    """Guided repair, user-triggered: clear the XOD PARTNER's stale Accessibility entry.
    Xod performs it because Xod survives it; the Partner (the grant holder) is
    expected to be killed by macOS at the reset, and launchd revives it. Step 2
    of the ceremony runs as this reset's follow-up: once the Partner answers
    again, Xod asks it to ask macOS again, which creates the fresh Xod Partner
    row. The user finishes with one flip of that row (see services/permissions.py)."""
    from app.services import permissions
    out = permissions.reset_partner_grant()
    if out.get("ok"):
        import threading
        from app.services import partner_client
        threading.Thread(target=partner_client.ask_after_reset, daemon=True).start()
    return out


@app.post("/api/crew/settings/auto-approve/partner/note-planned-restart")
async def crew_partner_note_planned_restart():
    """Operator note: a Partner restart in the next ten minutes is planned (a
    rebuild, an install, a manual restart). Xod's watchdog still revives the
    Partner if it stays down, but that revival does not spend the mirrored
    unplanned cap (reciprocal supervision, Partner v1.1 era)."""
    from app.services import partner_client
    return {"watchdog": partner_client.note_planned_restart("settings API")}


class PartnerBrainKey(BaseModel):
    provider: str
    profile_id: str


@app.post("/api/crew/settings/auto-approve/partner/brain-key")
async def crew_partner_brain_key(req: PartnerBrainKey):
    """Give the Partner brain its own key (Partner v1.2): the user picks one
    of their existing key profiles; Xod reads that profile's key from its own
    vault and sends it once over the token-authenticated loopback channel,
    and the Partner stores it in its own Keychain item so it can think while
    Xod is down. The key is never returned, never logged, and never written
    to a file on either side."""
    from app.services import key_profiles, keychain, partner_client
    if not key_profiles.is_key_provider(req.provider):
        raise HTTPException(status_code=400, detail=f"{req.provider} does not use API keys.")
    try:
        key = key_profiles.key_for_profile(req.provider, req.profile_id)
    except keychain.Unreadable:
        raise _vault_refusal()
    if not key:
        raise HTTPException(status_code=400, detail="That key profile has no key stored.")
    out = partner_client.provision_brain_key(key, profile=f"{req.provider}:{req.profile_id}")
    if out is None:
        raise HTTPException(status_code=502, detail="The Partner did not answer.")
    if out.get("_status"):
        raise HTTPException(status_code=502,
                            detail=f"The Partner refused the brain key ({out.get('error') or out['_status']}).")
    return {"ok": True, "stored": bool(out.get("stored")), "has_key": bool(out.get("has_key"))}


class PartnerBrainUsage(BaseModel):
    provider: Optional[str] = "openai"
    model: str
    prompt_tokens: int = 0
    completion_tokens: int = 0
    trigger: Optional[str] = ""
    decision: Optional[str] = ""


@app.post("/api/partner/brain/usage")
async def partner_brain_usage(req: PartnerBrainUsage):
    """Metering for the Partner brain (v1.2): the Partner reports each of its
    LLM calls here and Xod ledgers it under the partner context, so the cost
    of supervision is visible next to every other call. When Xod is down the
    Partner writes the same fields to its own log as a brain_usage line
    instead, so nothing is unmetered."""
    from app.services import partner_client
    return partner_client.record_brain_usage(req.provider or "openai", req.model,
                                             req.prompt_tokens, req.completion_tokens,
                                             req.trigger or "", req.decision or "")


class HandoffRepos(BaseModel):
    repos: List[str]


@app.get("/api/crew/settings/handoff-dispatch")
async def crew_handoff_dispatch():
    """The repos whose docs/AI_HANDOFF.md Xod watches, and the Muse jobs it started from them."""
    from app.services import handoff_dispatch
    return handoff_dispatch.status()


@app.post("/api/crew/settings/handoff-dispatch")
async def crew_set_handoff_dispatch(req: HandoffRepos):
    from app.services import handoff_dispatch
    return handoff_dispatch.set_repos(req.repos)


@app.get("/api/crew/usage")
async def crew_usage(refresh: bool = False):
    """How much of Muse's subscription is left (window and weekly, with reset times), from `muse usage`."""
    from app.services import agent_usage
    return await asyncio.to_thread(agent_usage.muse, refresh)


class CrewModels(BaseModel):
    default: Optional[str] = None
    cheap: Optional[str] = None
    cheap_for: Optional[List[str]] = None
    cheap_above_weekly: Optional[int] = None
    clear_cheap_above_weekly: Optional[bool] = False


@app.get("/api/crew/settings/models")
async def crew_models():
    from app.services import crew
    return crew.models()


@app.post("/api/crew/settings/models")
async def crew_set_models(req: CrewModels):
    from app.services import crew
    try:
        above = None if req.clear_cheap_above_weekly else (req.cheap_above_weekly if req.cheap_above_weekly is not None else "unchanged")
        return {"success": True, **crew.set_models(req.default, req.cheap, req.cheap_for, above)}
    except crew.CrewError as e:
        return {"success": False, "error": str(e)}


class CrewBoardModel(BaseModel):
    model: Optional[str] = None


@app.get("/api/crew/settings/board-model")
async def crew_board_model():
    """The board seat pin: which model the Claude participant in a board meeting is seated on."""
    from app.services import crew
    return {"model": crew.board_model()}


@app.post("/api/crew/settings/board-model")
async def crew_set_board_model(req: CrewBoardModel):
    from app.services import crew
    try:
        return {"success": True, "model": crew.set_board_model(req.model or "")}
    except crew.CrewError as e:
        return {"success": False, "error": str(e)}


class SocialItemIn(BaseModel):
    platform: str
    kind: str = "mention"
    target_id: str
    target_url: Optional[str] = ""
    author: Optional[str] = ""
    text_in: Optional[str] = ""


class SocialDraftIn(BaseModel):
    text: str


class SocialRunIn(BaseModel):
    dry_run: Optional[bool] = None


class WhatsAppItemIn(BaseModel):
    contact: str
    text: str
    phone: Optional[str] = ""


class WhatsAppReadIn(BaseModel):
    contact: str
    phone: Optional[str] = ""


class SocialFetchIn(BaseModel):
    platform: str


class SocialSettingsIn(BaseModel):
    auto_x: Optional[bool] = None
    auto_linkedin: Optional[bool] = None
    dry_run: Optional[bool] = None


@app.get("/api/social/queue")
async def social_queue(state: Optional[str] = None, platform: Optional[str] = None):
    """The social reply queue: counts plus the items themselves. This is
    the human surface over the same store the harness social_read tool
    summarizes; the two can never drift."""
    from app.services import social_reply
    store = social_reply.default_store()
    return {"summary": store.summary(), "items": store.list(state=state, platform=platform)}


@app.get("/api/whatsapp/queue")
async def whatsapp_queue():
    """The WhatsApp send queue plus the per-surface state the capability
    manifest reports (services/whatsapp.py)."""
    from app.services import whatsapp
    return {"success": True, **whatsapp.surface_state(), "queue": whatsapp.queue_summary()}


@app.post("/api/whatsapp/items")
async def whatsapp_prepare(req: WhatsAppItemIn):
    """Prepare a message for approval. This sends nothing: the item waits
    in state awaiting_approval until the owner approves it here or on the
    chat card, and only then does the send run."""
    from app.services import whatsapp
    return whatsapp.default_store().prepare(req.contact, req.text, req.phone or "", actor="owner")


@app.post("/api/whatsapp/items/{item_id}/approve")
async def whatsapp_approve(item_id: str):
    """The owner's approval lane: approve the prepared message and run
    the send through the phone, verified in the chat afterwards."""
    from app.services import whatsapp
    ok = whatsapp.default_store().approve(item_id, actor="owner")
    if not ok.get("success"):
        return ok
    return await whatsapp.run_send(item_id, actor="owner")


@app.post("/api/whatsapp/items/{item_id}/decline")
async def whatsapp_decline(item_id: str):
    from app.services import whatsapp
    return whatsapp.default_store().decline(item_id, actor="owner")


@app.post("/api/whatsapp/read")
async def whatsapp_read(req: WhatsAppReadIn):
    """Recent messages from one named chat, for drafting a reply with
    context. Reading sends nothing."""
    from app.services import whatsapp
    return await whatsapp.read_chat(req.contact, req.phone or "")


@app.post("/api/social/items")
async def social_add_item(req: SocialItemIn):
    """Queue an inbound item by hand (the fetch lane fills this
    automatically when the browser route is live)."""
    from app.services import social_reply
    try:
        item = social_reply.default_store().add_item(
            platform=req.platform, kind=req.kind, target_id=req.target_id,
            target_url=req.target_url or "", author=req.author or "",
            text_in=req.text_in or "", actor="owner")
        return {"success": True, "item": item}
    except ValueError as e:
        return {"success": False, "error": str(e)}


@app.post("/api/social/items/{item_id}/draft")
async def social_set_draft(item_id: str, req: SocialDraftIn):
    """Attach a reply draft. The encoded copy rules run here: an em dash,
    the reserved signature, or private data shapes are refused outright."""
    from app.services import social_reply
    try:
        item = social_reply.default_store().set_draft(item_id, req.text, actor="owner")
        return {"success": True, "item": item}
    except ValueError as e:
        return {"success": False, "error": str(e)}


@app.post("/api/social/items/{item_id}/request-approval")
async def social_request_approval(item_id: str):
    from app.services import social_reply
    try:
        item = social_reply.default_store().request_approval(item_id, actor="owner")
        return {"success": True, "item": item}
    except ValueError as e:
        return {"success": False, "error": str(e)}


@app.post("/api/social/items/{item_id}/approve")
async def social_approve(item_id: str):
    """The approval a draft needs before it may post (unless the
    platform's auto mode is on). Posting itself is the run endpoint."""
    from app.services import social_reply
    try:
        item = social_reply.default_store().approve(item_id, actor="owner")
        return {"success": True, "item": item}
    except ValueError as e:
        return {"success": False, "error": str(e)}


@app.post("/api/social/items/{item_id}/run")
async def social_run(item_id: str, req: SocialRunIn):
    """Post one approved item through the local browser executor and
    verify it at the destination. The dry-run setting (default on)
    stops before the final click until the owner turns it off."""
    from app.services import social_reply
    try:
        res = await social_reply.run_post(item_id, actor="owner", dry_run=req.dry_run)
        return {"success": True, **res}
    except ValueError as e:
        return {"success": False, "error": str(e)}


@app.post("/api/social/items/{item_id}/verify")
async def social_verify(item_id: str):
    """Re-read the destination for a posted or unknown item."""
    from app.services import social_reply
    try:
        res = await social_reply.run_verify(item_id, actor="owner")
        return {"success": True, **res}
    except ValueError as e:
        return {"success": False, "error": str(e)}


@app.post("/api/social/fetch")
async def social_fetch(req: SocialFetchIn):
    """Pull a platform's inbox into the queue through the browser
    executor. A busy machine or a closed browser is reported, never
    fought."""
    from app.services import social_reply
    try:
        res = await social_reply.fetch(req.platform, actor="owner")
        return {"success": True, **res}
    except social_reply.ExecutorUnavailable as e:
        return {"success": False, "error": str(e)}
    except ValueError as e:
        return {"success": False, "error": str(e)}


@app.get("/api/social/settings")
async def social_settings():
    from app.services import social_reply
    return {"auto_x": social_reply.auto_mode("x"),
            "auto_linkedin": social_reply.auto_mode("linkedin"),
            "dry_run": social_reply.dry_run_default()}


@app.post("/api/social/settings")
async def social_set_settings(req: SocialSettingsIn):
    from app.services import storage
    if req.auto_x is not None:
        storage.set_setting("social_auto_x", "on" if req.auto_x else "off")
    if req.auto_linkedin is not None:
        storage.set_setting("social_auto_linkedin", "on" if req.auto_linkedin else "off")
    if req.dry_run is not None:
        storage.set_setting("social_dry_run", "on" if req.dry_run else "off")
    return {"success": True, **(await social_settings())}


@app.get("/api/crew/loop")
async def crew_loop():
    """Everything about the background loop in one place: is it handing work over, to which repos, what each repo's
    last job did and when the next can start, Muse's usage, which model jobs get, approvals, and the display."""
    import time as _t
    from app.services import agent_usage, crew, handoff_dispatch, muse_app
    hd = handoff_dispatch.status()
    repos = []
    for r in hd["repos"]:
        st = hd["dispatched"].get(r) or {}
        job = None
        if st.get("job"):
            try:
                j = crew.job(st["job"])
                job = {"id": j["id"], "status": j["status"], "steps": len(j.get("steps") or []), "model": j.get("model") or "",
                       "error": j.get("error"), "started": j.get("started")}
            except crew.CrewError:
                job = {"id": st["job"], "status": "gone"}
        wait = st.get("wait_until") or 0
        repos.append({"repo": r, "name": r.rstrip("/").split("/")[-1], "last_job": job, "handed_over": st.get("heading"),
                      "next_start": wait if wait > _t.time() else None, "tries": st.get("tries", 0)})
    return {"handoff_on": bool(hd["repos"]), "repos": repos, "usage": await asyncio.to_thread(agent_usage.muse),
            "models": crew.models(), "auto_approve": muse_app.status()}


@app.on_event("startup")
async def _watch_handoffs():
    from app.services import handoff_dispatch, run_mode
    if run_mode.skip("handoff_dispatch"):
        return
    if handoff_dispatch.repos():
        handoff_dispatch.start()


@app.on_event("startup")
async def _memory_guardrail():
    # The backend watches its own footprint and sheds watchers over budget, so a
    # leak can never again swap the machine to death quietly (services/footprint.py).
    from app.services import footprint
    footprint.start()


@app.on_event("startup")
async def _watch_muse_app():
    from app.services import muse_app, run_mode
    if run_mode.skip("muse_app"):
        return
    muse_app.start()
    try:
        # Arm the sibling watchers (Grok Bot cards, chat options,
        # Chrome surface) from the persisted switch at boot.
        # _apply() is what set_mode() runs on a mode change; boot
        # previously never called it, so the siblings stayed dark
        # until the owner re-applied the mode (the Grok Bot
        # watcher no-op wart fixed in 1.1.64).
        muse_app._apply()
    except Exception:
        pass


_xod_network_task = None


@app.on_event("startup")
async def _xod_network():
    global _xod_network_task
    from app.services import xod_network, run_mode
    if run_mode.skip("xod_network"):
        return
    _xod_network_task = asyncio.get_running_loop().create_task(xod_network.run_forever())


@app.on_event("startup")
async def _memory_sync():
    from app.services import memory_sync, run_mode
    if run_mode.skip("memory_sync"):
        return
    memory_sync._state["task"] = asyncio.get_running_loop().create_task(memory_sync.run_forever())


@app.get("/api/memory-sync")
async def memory_sync_status():
    """Shared memory across your Xods: on or off, the computers it shares with, and what came in lately."""
    from app.services import memory_sync
    return memory_sync.status()


@app.post("/api/memory-sync")
async def memory_sync_set(body: Dict[str, Any]):
    """{on}: switch it; {share: machine}: ask that Xod to share; {stop|remove: key}: stop sharing / drop what came from it."""
    from app.services import memory_sync
    try:
        if "on" in body:
            memory_sync.set_enabled(bool(body["on"]))
        if body.get("share"):
            r = await memory_sync.share_with(str(body["share"]))
            return {"success": True, **r, **memory_sync.status()}
        if body.get("stop"):
            memory_sync.stop_sharing(str(body["stop"]))
        if body.get("remove"):
            n = memory_sync.remove_received(str(body["remove"]))
            return {"success": True, "removed": n, **memory_sync.status()}
    except memory_sync.SyncError as e:
        return {"success": False, "error": str(e), **memory_sync.status()}
    return {"success": True, **memory_sync.status()}


@app.get("/api/xods")
async def xods_list():
    """Your Xods: Tailscale sign-in state, and the other Xods on your tailnet."""
    from app.services import xod_network
    st = await asyncio.to_thread(xod_network.status)
    return {"success": True, "status": st, **(await xod_network.find() if st.get("signed_in") else {"xods": []})}


@app.get("/api/family/control")
async def family_control():
    """SSO control (services/sso_control.py): the Family panel's one
    aggregate — account header (who am I, which family, sign-in state
    per the pairing gate), the two-leg gate verdict, devices, keys &
    providers presence, approvals counts, the fresh-install checklist
    and the vault recovery state. No token or key value is in it."""
    from app.services import sso_control
    return await asyncio.to_thread(sso_control.control_state)


@app.post("/api/family/control/device/begin")
async def family_control_device_begin():
    """Start GitHub device-flow sign-in (services/github_device.py):
    the panel shows the returned user code; the owner's only action
    is the browser Authorize tap. No client_secret exists here."""
    from app.services import github_device, sso_control
    cid = await asyncio.to_thread(sso_control.client_id)
    return await asyncio.to_thread(github_device.begin, cid)


@app.post("/api/family/control/device/poll")
async def family_control_device_poll():
    """One poll of the running device flow. On success the GitHub
    token is stored in the keychain by the service and never
    returned here."""
    from app.services import github_device
    return await asyncio.to_thread(github_device.poll)


@app.post("/api/family/control/github-client-id")
async def family_control_github_client_id(body: Dict[str, Any]):
    """Save Xod's GitHub app Client ID (public) so 'Sign in with GitHub' works here and on your phones."""
    from app.services import sso_control
    return await asyncio.to_thread(sso_control.set_github_client_id, str(body.get("client_id") or ""))


@app.post("/api/family/control/session")
async def family_control_session(body: Dict[str, Any]):
    """The rdrive session handoff slot: software hands Xod a session
    token (never the user — there is no paste-a-token box in the UI).
    Stored in the keychain; the response echoes nothing."""
    from app.services import sso_control
    ok = await asyncio.to_thread(sso_control.store_rdrive_token, str(body.get("token") or ""))
    return {"success": ok}


@app.post("/api/family/control/service-secret")
async def family_control_service_secret(body: Dict[str, Any]):
    """Secure-entry staging of the one vault-carried service secret
    (services/sso_control.py). The value goes straight to the
    keystore and is never echoed or logged."""
    from app.services import sso_control
    return await asyncio.to_thread(
        sso_control.stage_service_secret,
        str(body.get("name") or ""), str(body.get("value") or ""))


@app.post("/api/family/control/service-secret/publish")
async def family_control_service_secret_publish():
    """Publish the family vault bundle carrying provider keys plus
    any staged service secrets. Field names only in the response."""
    from app.services import family_registry, family_vault, sso_control
    my_id = family_registry.my_device_id()
    if not my_id:
        return {"success": False, "state": "no_device_id",
                "message": "This device has no family device id yet (setting family_device_id)."}
    try:
        out = await asyncio.to_thread(sso_control.publish_service_secrets, my_id)
    except family_vault.VaultError as e:
        return {"success": False, "state": "refused", "message": str(e)}
    return {"success": True, **out}


@app.get("/api/family")
async def family_list():
    """Family Link F0: the read-only family registry view (services/family_registry.py).

    Lists the signed-in machines and their capabilities from the registry in the
    synced bus space. Read-only: joining, sync and task handoff are later phases.
    F0 records are unsigned, so the payload flags them interim; display only."""
    from app.services import family_registry, family_vault
    view = await asyncio.to_thread(family_registry.load_registry)
    view["vault"] = await asyncio.to_thread(
        family_vault.status, view, family_registry.my_device_id() or None)
    return {"success": True, **view}


@app.post("/api/family/vault/publish")
async def family_vault_publish():
    """Family vault (services/family_vault.py): encrypt this device's provider keys
    for the trusted family members and write the ciphertext bundle to the synced
    space. Refused unless this device is itself a trusted member. The response
    carries provider names and the recipient list only, never a key value."""
    from app.services import family_registry, family_vault
    my_id = family_registry.my_device_id()
    if not my_id:
        return {"success": False, "state": "no_device_id",
                "message": "This device has no family device id yet (setting family_device_id)."}
    try:
        out = await asyncio.to_thread(family_vault.publish_from_keystore, my_id)
    except family_vault.VaultError as e:
        return {"success": False, "state": "refused", "message": str(e)}
    return {"success": True, **out}


@app.post("/api/family/vault/apply")
async def family_vault_apply():
    """Family vault: unwrap the synced bundle into THIS device's own keystore, if
    this device is a trusted recipient and the bundle is newer than the one
    already applied. Per-device pins and the local-only pin are honored inside
    the service; the response reports state and provider names only."""
    from app.services import family_registry, family_vault
    my_id = family_registry.my_device_id()
    if not my_id:
        return {"success": False, "state": "no_device_id",
                "message": "This device has no family device id yet (setting family_device_id)."}
    try:
        out = await asyncio.to_thread(family_vault.apply, my_id)
    except family_vault.VaultError as e:
        return {"success": False, "state": "refused", "message": str(e)}
    return {"success": True, **out}


@app.post("/api/family/vault/sync")
async def family_vault_sync():
    """Family vault, enroll -> keys (services/family_vault.py sync_keys):
    the completion step a freshly enrolled device calls — fetch the bundle
    from the family synced space, apply it into this device's own keystore,
    and read back (presence only) that the family default provider's key
    is held. This backend runs in the session that can reach the keystore,
    so a headless caller asking over loopback gets the keystore work done
    for it (the family session rule, 2026-11-09). Enrollment completion
    and startup also run it in-process. Provider names and presence only."""
    from app.services import family_registry, family_vault
    my_id = family_registry.my_device_id()
    if not my_id:
        return {"success": False, "state": "no_device_id",
                "message": "This device has no family device id yet (setting family_device_id)."}
    out = await asyncio.to_thread(family_vault.sync_keys, my_id)
    return {"success": True, **out}


class TreeMessageRequest(BaseModel):
    kind: str = "note"
    text: str


@app.get("/api/muse-connect")
async def muse_connect_status():
    """One-Click Muse Connect (services/muse_connect.py): the offers
    this Xod has made and the Muses connected to it, with states
    folded in from the family tree-inbox (a hello advances a
    connection to live and is receipted by the read itself)."""
    from app.services import muse_connect
    out = await asyncio.to_thread(muse_connect.status)
    return {"success": True, **out}


@app.post("/api/muse-connect/offer")
async def muse_connect_offer():
    """The one click: build and sign a fresh connection offer,
    carrying the capability manifest summary, and return its link,
    paste-able text block and visual code."""
    from app.services import muse_connect
    out = await asyncio.to_thread(muse_connect.create_offer)
    return {"success": True, **out}


@app.post("/api/muse-connect/revoke")
async def muse_connect_revoke(body: Dict[str, Any]):
    """End one connection from this side: the stored state flips at
    once and a revocation note lands in the tree-inbox so the Muse
    closes its side too."""
    from app.services import muse_connect
    offer_id = (body or {}).get("offer_id") or ""
    if not offer_id:
        return {"success": False, "error": "offer_id is required."}
    return await asyncio.to_thread(muse_connect.revoke, offer_id)


@app.get("/api/auto-connect")
async def auto_connect_status():
    """Auto-Connect (services/auto_connect.py): which AIs this
    machine has, which are signed in, and the state of each
    connection. Detection only; nothing is merged or signed."""
    from app.services import auto_connect
    out = await asyncio.to_thread(auto_connect.status)
    return {"success": True, **out}


@app.post("/api/auto-connect/run")
async def auto_connect_run(request: Request):
    """The one click: find the AIs already installed here, merge
    Xod's MCP entry into each signed-in one's config (backup first,
    idempotent), record a signed offer per connection, and verify
    what can be pinged. Signed-out AIs are reported, never logged
    into."""
    from app.services import auto_connect
    out = await asyncio.to_thread(auto_connect.run_sweep, request.url.port)
    return {"success": True, **out}


@app.get("/api/connect/discovery")
async def connect_discovery(request: Request):
    """The local discovery document: everything an AI on this
    machine needs to connect itself to this Xod with no paste from
    its human (endpoints, the MCP entry, the steps in order). A
    copy also sits in the family shared folder as
    xod-connect-discovery.json."""
    from app.services import auto_connect
    doc = await asyncio.to_thread(auto_connect.discovery_doc, request.url.port)
    return {"success": True, **doc}


@app.post("/api/tree/message")
async def tree_message(req: TreeMessageRequest):
    """Xod -> Tree bridge (services/tree_inbox.py): drop a message for Tree
    (the family's Muse agent) into the family tree-inbox in the shared space;
    Tree's watcher delivers it into the conversation. When no shared inbox
    is reachable from this machine the message queues in Xod's local
    outbox and the response says so (state "queued"), never claiming a
    delivery that did not happen."""
    from app.services import tree_inbox
    try:
        out = await asyncio.to_thread(tree_inbox.send_message, req.kind, req.text)
    except ValueError as e:
        return {"success": False, "state": "invalid", "message": str(e)}
    return {"success": True, **out}


@app.post("/api/xods/sign-in")
async def xods_sign_in():
    """One click: opens Tailscale's sign-in page (Google, Microsoft, GitHub or Apple)."""
    from app.services import xod_network
    return await asyncio.to_thread(xod_network.sign_in)


@app.post("/api/xods/findable")
async def xods_findable(body: Dict[str, Any]):
    from app.services import xod_network
    from app.services.storage import set_setting
    set_setting(xod_network.FINDABLE_SETTING, "on" if body.get("on") else "off")
    return {"success": True, "findable": await xod_network.sync_beacon()}


@app.get("/api/crew/{jid}")
async def crew_job(jid: str):
    from app.services import crew
    try:
        return {"success": True, "job": crew._view(crew.job(jid), steps=400)}
    except crew.CrewError as e:
        return {"success": False, "error": str(e)}


class CrewAct(BaseModel):
    text: Optional[str] = ""
    steer: Optional[bool] = False
    approval: Optional[str] = ""
    decision: Optional[str] = ""
    question: Optional[str] = ""
    answers: Optional[List[Dict[str, Any]]] = None


@app.post("/api/crew/{jid}/{action}")
async def crew_act(jid: str, action: str, req: CrewAct):
    """message, decide, answer, interrupt, stop, and for a job's own copy review, merge, pr, discard: what you do on the
    Crew board (it's you, so it goes straight through)."""
    from app.services import crew
    try:
        if action == "message":
            return {"success": True, "job": await crew.message(jid, req.text or "", bool(req.steer))}
        if action == "decide":
            return {"success": True, "job": await crew.decide(jid, req.approval or "", req.decision or "once")}
        if action == "answer":
            return {"success": True, "job": await crew.answer(jid, req.question or "", req.answers or [])}
        if action == "interrupt":
            return {"success": True, "job": await crew.interrupt(jid)}
        if action == "stop":
            return {"success": True, "job": await crew.stop(jid)}
        if action == "review":
            return await crew.review(jid)
        if action == "merge":
            return await crew.merge(jid)
        if action == "pr":
            return await crew.pull_request(jid)
        if action == "discard":
            return await crew.discard(jid)
        return {"success": False, "error": f"Unknown action {action}."}
    except crew.CrewError as e:
        return {"success": False, "error": str(e)}


@app.get("/api/abilities")
async def abilities_status():
    """Everyday abilities on this Mac (services/abilities.py): Messages, Location, Calendar, Home, Reminders, Contacts."""
    from app.services import abilities
    return await asyncio.to_thread(abilities.status)


@app.post("/api/abilities/{aid}/allow")
async def abilities_allow(aid: str):
    """The person's Allow: switches This Mac on and has macOS ask (or opens the right page of System Settings)."""
    from app.services import abilities
    return await abilities.allow(aid)


@app.get("/api/scorecard")
async def scorecard_get(days: int = 7):
    """How Xod is doing (services/scorecard.py): chat turns, model calls, Crew jobs and the routing check."""
    from app.services import scorecard
    return await asyncio.to_thread(scorecard.card, max(1, min(days, 90)))


@app.post("/api/evals/run")
async def evals_run():
    """Replays the routing cases through the router and planner with the model Xod uses (services/evals.py)."""
    from app.services import evals
    if evals.status():
        return {"success": False, "error": "A check is already running."}
    async def all_suites():
        for name in evals.suites():
            await evals.run(name, label="from the Scorecard")
    asyncio.create_task(all_suites())
    return {"success": True, "started": True}


@app.get("/api/agents/{agent}/setup")
async def agent_setup_status(agent: str):
    """Setting up a terminal agent (services/agent_clis.py): installed, signed in, answering, and what's next."""
    from app.services import agent_clis
    try:
        return await asyncio.to_thread(agent_clis.setup_status, agent)
    except agent_clis.CliError as e:
        return {"success": False, "error": str(e)}


class AgentSetupAction(BaseModel):
    code: Optional[str] = ""
    method: Optional[str] = ""


@app.post("/api/agents/{agent}/setup/{action}")
async def agent_setup_action(agent: str, action: str, req: AgentSetupAction):
    """The person's own click in Agent setup: install and update run here because the click is their OK."""
    from app.services import agent_clis as ac
    try:
        if action == "install":
            return await ac.install(agent)
        if action == "login":
            return await ac.login(agent, "console" if req.method == "console" else "")
        if action == "code":
            return await asyncio.to_thread(ac.login_code, agent, req.code or "")
        if action == "test":
            return await ac.test(agent)
        if action == "update":
            return await ac.update(agent)
        if action == "doctor":
            return await ac.doctor(agent)
    except ac.CliError as e:
        return {"success": False, "error": str(e)}
    return {"success": False, "error": f"Unknown step {action!r}."}


@app.get("/api/terminals")
async def terminals_list():
    """Xod's terminal sessions (services/agent_clis.py): agents and programs, with their state, and the agents installed."""
    from app.services import agent_clis
    found = await asyncio.to_thread(agent_clis.find)
    return {"sessions": agent_clis.sessions(), "agents": [{k: a[k] for k in ("id", "name", "installed", "signed_in")} for a in found["agents"]]}


class TerminalStart(BaseModel):
    agent: Optional[str] = ""
    command: Optional[str] = ""
    folder: Optional[str] = ""
    name: Optional[str] = ""
    new: Optional[bool] = False


@app.post("/api/terminals")
async def terminals_start(req: TerminalStart):
    from app.services import agent_clis
    try:
        return await agent_clis.session_start(agent=req.agent or "", command=req.command or "", folder=req.folder or "",
                                              name=req.name or "", new=bool(req.new))
    except agent_clis.CliError as e:
        return {"success": False, "error": str(e)}


@app.get("/api/terminals/{sid}")
async def terminals_screen(sid: str):
    from app.services import agent_clis
    try:
        s = agent_clis._session(sid)
    except agent_clis.CliError as e:
        return {"success": False, "error": str(e)}
    return {"success": True, "session": s.id, "name": s.name, "agent": s.label, "state": s.state(), "running": s.running(),
            "folder": s.cwd, "screen": s.screen()[-20000:]}


class TerminalInput(BaseModel):
    text: Optional[str] = ""
    enter: Optional[bool] = True
    key: Optional[str] = ""


@app.post("/api/terminals/{sid}/input")
async def terminals_input(sid: str, req: TerminalInput):
    """What you type in the Terminals panel goes straight in (it's you typing, so no question is held back)."""
    from app.services import agent_clis
    try:
        s = agent_clis._session(sid)
        if req.key:
            return agent_clis.session_key(s.id, req.key)
        s.write(req.text or "")
        if req.enter:
            await asyncio.sleep(agent_clis.RETURN_PAUSE)
            s.write("\r")
        return {"success": True}
    except agent_clis.CliError as e:
        return {"success": False, "error": str(e)}


@app.delete("/api/terminals/{sid}")
async def terminals_stop(sid: str):
    from app.services import agent_clis
    try:
        return agent_clis.session_stop(sid)
    except agent_clis.CliError as e:
        return {"success": False, "error": str(e)}


@app.get("/api/terminal-command")
async def terminal_command_status():
    """The `xod` command for the terminal (services/terminal_command.py): installed or not, and where."""
    from app.services import terminal_command
    return terminal_command.status()


@app.post("/api/terminal-command")
async def terminal_command_install():
    from app.services import terminal_command
    return terminal_command.install()


@app.delete("/api/terminal-command")
async def terminal_command_uninstall():
    from app.services import terminal_command
    return terminal_command.uninstall()


@app.get("/api/desktop/status")
async def desktop_status():
    """The real screen, mouse and keyboard (services/desktop.py): the platform's permissions (macOS switches, or the Windows desktop session), the apps Xod may use, the task running."""
    from app.services import desktop
    return await asyncio.to_thread(desktop.status)


@app.post("/api/desktop/permissions")
async def desktop_permissions():
    from app.services import desktop
    return desktop.request_permissions()


@app.post("/api/desktop/stop")
async def desktop_stop():
    from app.services import desktop
    return desktop.stop()


class DesktopApp(BaseModel):
    bundle: str


@app.post("/api/desktop/apps/forget")
async def desktop_forget(req: DesktopApp):
    from app.services import desktop
    return desktop.forget_app(req.bundle)


@app.get("/api/local-servers")
async def local_servers_endpoint():
    """What answers chats, and which model servers on this computer are running and hold memory (services/local_servers.py)."""
    from app.services import local_servers
    return await local_servers.report()


class LocalServerStop(BaseModel):
    server: str


@app.post("/api/local-servers/stop")
async def local_servers_stop(req: LocalServerStop):
    from app.services import local_servers
    return await local_servers.stop(req.server)


@app.get("/api/computer-health")
async def computer_health_endpoint():
    """How the computer itself is doing: latest census, findings, actions, and the
    plain-language readout (services/computer_health.py). Read-only."""
    from app.services import computer_health
    return computer_health.status() or {"latest": None, "history": []}


@app.get("/api/model-budget")
async def model_budget_endpoint():
    """FIX C: local models against the memory budget: per-engine state, model and
    footprint, the waiting-for-memory queue, and recent ledger events
    (services/model_budget.py). Read-only."""
    from app.services import model_budget
    st = model_budget.budget_status()
    st["recent"] = model_budget.model_budget.recent_events(20)
    return st


class EngineIdle(BaseModel):
    minutes: int


@app.post("/api/local-servers/idle")
async def local_servers_idle(req: EngineIdle):
    """Minutes unused before the built-in engine stops itself (0 = never)."""
    from app.services.storage import set_setting
    set_setting("engine_idle_minutes", str(max(0, min(req.minutes, 1440))))
    from app.services import local_servers
    return {"success": True, "idle_minutes": local_servers.idle_minutes()}


class ModelActionRequest(BaseModel):
    model_key: Optional[str] = None
    instance_id: Optional[str] = None

@app.post("/api/lmstudio/load")
async def load_lmstudio_model(req: ModelActionRequest):
    """Loads a model into LM Studio memory."""
    if not req.model_key:
        raise HTTPException(status_code=400, detail="model_key is required")
    res = await llm_service.load_lmstudio_model(req.model_key)
    return res

@app.post("/api/lmstudio/unload")
async def unload_lmstudio_model(req: ModelActionRequest):
    """Unloads a model from LM Studio memory to free RAM/VRAM."""
    res = await llm_service.unload_lmstudio_model(req.instance_id)
    return res

@app.post("/api/underkeel/load")
async def load_underkeel_model(req: ModelActionRequest):
    """Loads a model into the Underkeel server's memory, through the server's own
    /api/models/load (feature #3: the picker's load control)."""
    if not req.model_key:
        raise HTTPException(status_code=400, detail="model_key is required")
    res = await llm_service.load_underkeel_model(req.model_key)
    return {k: v for k, v in res.items() if k != "decision"}

@app.post("/api/underkeel/unload")
async def unload_underkeel_model():
    """Unloads the model resident in the Underkeel server (the server keeps running)."""
    return await llm_service.unload_underkeel_model()

class EngineAction(BaseModel):
    action: str
    provider: str = ""
    model: str = ""
    base_url: str = ""


@app.get("/api/inference/control")
async def inference_control_view():
    from app.services.inference_control import view
    return await asyncio.to_thread(view)


class UnderkeelFolder(BaseModel):
    folder: str


@app.post("/api/inference/underkeel/folder")
async def inference_underkeel_folder(req: UnderkeelFolder):
    from app.services.inference_control import save_models_folder
    return await save_models_folder(req.folder)


@app.get("/api/inference/underkeel/models")
async def inference_underkeel_models():
    from app.services.inference_control import underkeel_models
    return await underkeel_models()


@app.post("/api/inference/underkeel/starter")
async def inference_underkeel_starter(req: EngineAction):
    from app.services.inference_control import underkeel_models
    if req.action != "download":
        raise HTTPException(status_code=400, detail="Choose Download to install the starter model.")
    return await underkeel_models(download=True)


@app.post("/api/inference/control")
async def inference_control_change(req: EngineAction):
    from app.services.inference_control import change
    return await change(req.action, req.provider, req.model, req.base_url)


@app.get("/api/inference/stats")
async def inference_stats():
    """Live inference stats from the serving engine's own status report.
    The AI models panel polls this while it is open, so someone testing a
    local model reads its real numbers (decode speed, prefill, context,
    memory) in Xod instead of digging through server logs."""
    return await llm_service.underkeel_live_stats()

class AuditRequest(BaseModel):
    target: str

@app.post("/api/audit")
async def audit_endpoint(req: AuditRequest):
    """Direct live domain tech audit endpoint."""
    return await tech_auditor.audit(req.target)

class OmniSearchRequest(BaseModel):
    goal: str
    target_startup: Optional[str] = None
    domain: Optional[str] = None

@app.post("/api/omni-search")
async def omni_search_endpoint(req: OmniSearchRequest):
    """Proprietary multi-vector query fanout and RRF intelligence search."""
    return await omni_search_engine.search(
        goal=req.goal,
        target_name=req.target_startup,
        target_domain=req.domain
    )

@app.get("/api/knowledge-graph")
async def get_knowledge_graph_entities(limit: int = 50):
    """Returns all researched startups stored in the persistent Knowledge Graph."""
    return {"entities": list_entities(limit=limit)}

@app.get("/api/knowledge-graph/search")
async def search_knowledge_graph_endpoint(q: str):
    """Searches local Knowledge Graph by keyword."""
    return {"results": search_entities(q)}

@app.get("/api/knowledge-graph/{slug}")
async def get_knowledge_graph_entity_detail(slug: str):
    """Returns single startup profile from Knowledge Graph."""
    entity = get_entity(slug)
    if not entity:
        raise HTTPException(status_code=404, detail="Entity not found in Knowledge Graph")
    return {"entity": entity}

class CommunityIntelRequest(BaseModel):
    target: str
    query: Optional[str] = None

@app.post("/api/community-intel")
async def community_intel_endpoint(req: CommunityIntelRequest):
    """Mines developer and user sentiment from Hacker News & forums."""
    return await community_intel_service.mine(target=req.target, query=req.query)

class GitHubAuditRequest(BaseModel):
    target: str
    repo: Optional[str] = None

@app.post("/api/github-audit")
async def github_audit_endpoint(req: GitHubAuditRequest):
    """Audits open-source repository telemetry, stars, forks, and velocity."""
    return await github_auditor_service.audit(target=req.target, repo=req.repo)

class DNSInspectRequest(BaseModel):
    domain: str

@app.post("/api/dns-inspect")
async def dns_inspect_endpoint(req: DNSInspectRequest):
    """Inspects corporate mail host, SPF, DMARC, and SaaS domain verification tokens."""
    return await dns_inspector_service.inspect(domain=req.domain)

class SurfaceExploreRequest(BaseModel):
    domain: str

@app.post("/api/surface-explore")
async def surface_explore_endpoint(req: SurfaceExploreRequest):
    """Probes SaaS product surfaces, APIs, changelogs, and enterprise pages."""
    return await surface_explorer_service.explore(domain=req.domain)

class EntityEnrichRequest(BaseModel):
    slug: str
    tags: Optional[List[str]] = None
    notes: Optional[str] = None
    competitor_slugs: Optional[List[str]] = None
    due_diligence_score: Optional[int] = None

@app.post("/api/knowledge-graph/enrich")
async def enrich_entity_endpoint(req: EntityEnrichRequest):
    """Enriches an entity in the Knowledge Graph with tags, notes, and competitor links."""
    res = update_entity_enrichment(
        slug=req.slug,
        tags=req.tags,
        notes=req.notes,
        competitor_slugs=req.competitor_slugs,
        due_diligence_score=req.due_diligence_score
    )
    if "error" in res:
        raise HTTPException(status_code=404, detail=res["error"])
    return res

class SubdomainReconRequest(BaseModel):
    domain: str

@app.post("/api/subdomain-recon")
async def subdomain_recon_endpoint(req: SubdomainReconRequest):
    """Mines Certificate Transparency logs and passive DNS for shadow infrastructure."""
    return await subdomain_recon_service.recon(domain=req.domain)

class TalentAuditRequest(BaseModel):
    target: str
    domain: Optional[str] = None

@app.post("/api/talent-audit")
async def talent_audit_endpoint(req: TalentAuditRequest):
    """Mines public ATS job boards (Ashby, Greenhouse, Lever) for hiring and headcount velocity."""
    return await talent_intel_service.audit_talent_and_hiring(target=req.target, domain=req.domain)

class PackageAuditRequest(BaseModel):
    target: str
    package_name: Optional[str] = None

@app.post("/api/package-audit")
async def package_audit_endpoint(req: PackageAuditRequest):
    """Audits ground-truth developer adoption and downloads across NPM, PyPI, and Docker Hub."""
    return await package_auditor_service.audit_package_ecosystem(target=req.target, package_name=req.package_name)

class SECFilingsRequest(BaseModel):
    target: str
    entity_name: Optional[str] = None

@app.post("/api/sec-filings")
async def sec_filings_endpoint(req: SECFilingsRequest):
    """Audits SEC EDGAR Form D private placement filings, venture capital, and board directors."""
    return await sec_edgar_service.audit_sec_filings(target=req.target, entity_name=req.entity_name)

class IPAuditRequest(BaseModel):
    target: str
    entity_name: Optional[str] = None

@app.post("/api/ip-audit")
async def ip_audit_endpoint(req: IPAuditRequest):
    """Audits USPTO trademarks, patent moats, and intellectual property."""
    return await ip_intel_service.audit_ip_landscape(target=req.target, entity_name=req.entity_name)

class DomainTrafficRequest(BaseModel):
    domain: str

@app.post("/api/traffic/domain")
async def domain_traffic_endpoint(req: DomainTrafficRequest):
    """Audits ground-truth Tranco Top 1M popularity, monthly visitor estimates, and edge CDN speed."""
    return await traffic_intel_service.audit_domain_traffic(domain=req.domain)

class PathActivityRequest(BaseModel):
    target: str
    path: Optional[str] = None

@app.post("/api/traffic/path")
async def path_activity_endpoint(req: PathActivityRequest):
    """Inspects path-level liveness (e.g. /checkoutaf1), redirects, latency, and Wayback capture frequency."""
    return await traffic_intel_service.audit_path_activity(target=req.target, path=req.path)

class TrafficCompareRequest(BaseModel):
    target_a: str
    target_b: str
    path_a: Optional[str] = None
    path_b: Optional[str] = None

@app.post("/api/traffic/compare")
async def traffic_compare_endpoint(req: TrafficCompareRequest):
    """Executes head-to-head digital traffic, global rank, and path activity comparison."""
    return await traffic_intel_service.compare_traffic_and_paths(
        target_a=req.target_a,
        target_b=req.target_b,
        path_a=req.path_a,
        path_b=req.path_b
    )

class SubdomainActivityRequest(BaseModel):
    domain: str
    max_sample: Optional[int] = 10

@app.post("/api/traffic/subdomains")
async def subdomain_activity_endpoint(req: SubdomainActivityRequest):
    """Tests whether discovered subdomains are actively being used in production vs dead zombies."""
    clean_dom = req.domain.lower().replace("https://", "").replace("http://", "").strip().split("/")[0].lstrip("www.")
    recon_res = await subdomain_recon_service.recon(domain=clean_dom)
    subs = recon_res.get("sample_subdomains", [])
    if not subs:
        subs = [f"api.{clean_dom}", f"app.{clean_dom}", f"shop.{clean_dom}", f"auth.{clean_dom}", f"staging.{clean_dom}"]
    return await traffic_intel_service.probe_subdomains_activity(
        domain=clean_dom,
        subdomains=subs,
        max_sample=req.max_sample or 10
    )

@app.get("/api/trends")
async def get_trends_endpoint(
    platform: Optional[str] = "all",
    query: Optional[str] = None,
    geo: Optional[str] = "US",
    force_refresh: Optional[bool] = False
):
    """Fetches real-time social & internet trends (X/Twitter, TikTok, Google Trends, Hacker News, GitHub) with zero API keys."""
    return await trend_intel_service.get_all_trends(
        platform=platform or "all",
        query=query,
        geo=geo or "US",
        force_refresh=force_refresh or False
    )

class TopicBuzzRequest(BaseModel):
    topic: str
    limit: Optional[int] = 8

@app.post("/api/trends/search")
async def topic_buzz_endpoint(req: TopicBuzzRequest):
    """Searches real-time multi-platform community buzz and discussion across X, Reddit, and Hacker News."""
    return await trend_intel_service.search_topic_buzz(topic=req.topic, limit=req.limit or 8)

@app.get("/api/roadmap")
async def roadmap_endpoint():
    """Returns the backend project capability roadmap, statuses, and zero-key architectural details."""
    return get_project_roadmap()

class FindEmailRequest(BaseModel):
    first_name: str
    last_name: str
    domain: str

@app.post("/api/email/find")
async def find_email_endpoint(req: FindEmailRequest):
    """Discovers and models verified work email candidates without paid Hunter/RocketReach accounts."""
    return await email_intel_service.find_work_email(
        first_name=req.first_name,
        last_name=req.last_name,
        domain=req.domain
    )

class VerifyEmailRequest(BaseModel):
    email: str

@app.post("/api/email/verify")
async def verify_email_endpoint(req: VerifyEmailRequest):
    """Conducts pre-flight bounce-risk verification for an email address."""
    return await email_intel_service.verify_email_bounce_risk(email=req.email)

class JobFirehoseRequest(BaseModel):
    target: str
    domain: Optional[str] = None
    department: Optional[str] = None
    max_age_days: Optional[int] = 45

@app.post("/api/jobs/firehose")
async def job_firehose_endpoint(req: JobFirehoseRequest):
    """Aggregates real-time job requisitions from Ashby, Greenhouse, and Lever with liveness checks."""
    return await talent_intel_service.scan_live_job_firehose(
        target=req.target,
        domain=req.domain,
        max_age_days=req.max_age_days or 45,
        department=req.department
    )

class BatchJobFirehoseRequest(BaseModel):
    targets: Optional[List[str]] = None
    cohort: Optional[str] = None
    role_keyword: Optional[str] = None
    max_age_days: Optional[int] = 45

@app.post("/api/jobs/firehose/batch")
async def batch_job_firehose_endpoint(req: BatchJobFirehoseRequest):
    """Scans real-time job requisitions across multiple startups or curated cohorts concurrently."""
    return await talent_intel_service.scan_batch_job_firehose(
        targets=req.targets,
        cohort=req.cohort,
        role_keyword=req.role_keyword,
        max_age_days=req.max_age_days or 45
    )


class FundingOrgRequest(BaseModel):
    target: str
    domain: Optional[str] = None

@app.post("/api/funding/org")
async def funding_org_endpoint(req: FundingOrgRequest):
    """Audits Y Combinator accelerator batch, verified founders, and federal SEC Form D capital."""
    return await funding_intel_service.audit_funding_and_org(
        target=req.target,
        domain=req.domain
    )

class TriggerEventsRequest(BaseModel):
    target: str
    domain: Optional[str] = None

@app.post("/api/trigger/events")
async def trigger_events_endpoint(req: TriggerEventsRequest):
    """Scans corporate trigger events (funding, launches, hires) to generate warm outreach openers."""
    return await trend_intel_service.scan_trigger_events(
        target=req.target,
        domain=req.domain
    )

# -------------------------------------------------------------
# CREATOR DISCOVERY & ATTENTION ARBITRAGE API
# -------------------------------------------------------------

class CreatorDiscoverRequest(BaseModel):
    niche: str
    platform: Optional[str] = "all"
    follower_min: Optional[int] = 5000
    follower_max: Optional[int] = 500000
    limit: Optional[int] = 10

class CreatorPredictRequest(BaseModel):
    handle: str
    platform: str
    followers: Optional[int] = 50000
    recent_views: Optional[List[int]] = None
    median_views: Optional[int] = None
    avg_likes: Optional[int] = None
    avg_comments: Optional[int] = None

@app.post("/api/creators/discover")
async def creator_discover_endpoint(req: CreatorDiscoverRequest):
    """Autonomous multi-platform creator discovery, Attention Prediction ($V_50$), and CPM Arbitrage scoring."""
    return await creator_intel_service.discover_creators(
        niche=req.niche,
        platform=req.platform or "all",
        follower_min=req.follower_min or 5000,
        follower_max=req.follower_max or 500000,
        limit=req.limit or 10
    )

@app.post("/api/creators/predict")
async def creator_predict_endpoint(req: CreatorPredictRequest):
    """Calculates Expected View Floor ($V_50$), Algorithmic Velocity Ratio ($AVR$), Predicted CPM, and Arbitrage Multiple vs $15 market baseline."""
    return creator_intel_service.model_attention_arbitrage(
        handle=req.handle,
        platform=req.platform,
        followers=req.followers or 50000,
        recent_views=req.recent_views,
        median_views=req.median_views,
        avg_likes=req.avg_likes,
        avg_comments=req.avg_comments
    )

# -------------------------------------------------------------
# LOCAL PROJECT WORKSPACE & OBSERVABILITY API
# -------------------------------------------------------------

class CreateProjectRequest(BaseModel):
    name: str
    slug: Optional[str] = None
    description: Optional[str] = None
    color: Optional[str] = "#6366f1"
    icon: Optional[str] = "folder"
    tags: Optional[List[str]] = None
    custom_path: Optional[str] = None
    origin: Optional[str] = None          # "user" for real work; scratch/test/proving for Playground projects

@app.get("/api/projects")
async def list_projects_endpoint():
    """Lists all physical project folders on disk with files, sessions, and telemetry."""
    projects = project_storage_service.list_projects()
    return {"projects": projects, "unfiled": project_storage_service.list_unfiled_sessions([p["slug"] for p in projects])}

@app.post("/api/projects")
async def create_project_endpoint(req: CreateProjectRequest):
    """Creates a new physical project directory and workspace on the computer."""
    return project_storage_service.create_project(
        name=req.name,
        slug=req.slug,
        description=req.description or "",
        color=req.color or "#6366f1",
        icon=req.icon or "folder",
        tags=req.tags,
        custom_path=req.custom_path,
        origin=req.origin or "user"
    )

class SaveFileRequest(BaseModel):
    filename: str
    content: str
    subfolder: Optional[str] = "dossiers"

@app.post("/api/projects/{slug}/files")
async def save_project_file_endpoint(slug: str, req: SaveFileRequest):
    """Saves or updates a physical file inside a project folder on disk."""
    return project_storage_service.save_project_file(
        project_slug=slug,
        filename=req.filename,
        content=req.content,
        subfolder=req.subfolder or "dossiers"
    )

@app.get("/api/projects/{slug}/files")
async def read_project_file_endpoint(slug: str, filename: str, subfolder: Optional[str] = "dossiers"):
    """Reads a physical file from a project folder."""
    return project_storage_service.read_project_file(
        project_slug=slug,
        subfolder=subfolder or "dossiers",
        filename=filename
    )

@app.delete("/api/projects/{slug}/files")
async def delete_project_file_endpoint(slug: str, filename: str, subfolder: Optional[str] = "dossiers"):
    """Deletes a physical file from a project folder."""
    return project_storage_service.delete_project_file(
        project_slug=slug,
        subfolder=subfolder or "dossiers",
        filename=filename
    )

class AssignSessionRequest(BaseModel):
    session_id: str
    project_slug: Optional[str] = ""   # empty = take it out of its project

@app.post("/api/projects/assign-session")
async def assign_session_endpoint(req: AssignSessionRequest):
    """Assigns an active chat session to a physical project folder."""
    success = project_storage_service.assign_session_to_project(
        session_id=req.session_id,
        project_slug=req.project_slug
    )
    return {"success": success}

class MoveFileRequest(BaseModel):
    from_slug: str
    subfolder: str
    filename: str
    to_slug: str

@app.post("/api/projects/move-file")
async def move_project_file_endpoint(req: MoveFileRequest):
    """Moves a saved file from one project to another (sidebar drag and drop)."""
    return project_storage_service.move_project_file(req.from_slug, req.subfolder, req.filename, req.to_slug)

@app.get("/api/projects/observability")
async def get_observability_endpoint():
    """Returns the full knowledge graph, entity links, and project observability telemetry."""
    return project_storage_service.get_observability_data()

@app.get("/api/projects/search")
async def search_projects_endpoint(q: str):
    """Performs deep global search across all local projects, dossiers, and entities."""
    return project_storage_service.search_all_projects(query=q)

# -------------------------------------------------------------
# COMPUTER FILESYSTEM & FULL MACHINE EXPLORER API
# -------------------------------------------------------------

class FSWriteRequest(BaseModel):
    path: str
    content: str

class FSCreateFileRequest(BaseModel):
    dir_path: str
    filename: str
    content: Optional[str] = ""

class FSCreateFolderRequest(BaseModel):
    parent_path: str
    folder_name: str

class FSRenameRequest(BaseModel):
    source_path: str
    new_name: str

class FSDuplicateRequest(BaseModel):
    source_path: str

class FSDeleteRequest(BaseModel):
    path: str

class FSLinkProjectRequest(BaseModel):
    path: str
    name: Optional[str] = None
    description: Optional[str] = None
    color: Optional[str] = "#10b981"
    icon: Optional[str] = "folder"
    tags: Optional[List[str]] = None

@app.get("/api/fs/browse")
async def fs_browse_endpoint(path: Optional[str] = None, show_hidden: bool = False, sort_by: str = "name"):
    """Lists directories and files anywhere on the user's computer with metadata and shortcuts."""
    return filesystem_service.list_directory(raw_path=path, show_hidden=show_hidden, sort_by=sort_by)

@app.get("/api/fs/read")
async def fs_read_endpoint(path: str):
    """Reads a computer file with safe text/image/size handling."""
    res = filesystem_service.read_file(raw_path=path)
    if "error" in res and not res.get("is_too_large"):
        raise HTTPException(status_code=400, detail=res["error"])
    return res

@app.post("/api/fs/write")
async def fs_write_endpoint(req: FSWriteRequest):
    """Saves edited content to a file on the computer."""
    res = filesystem_service.write_file(raw_path=req.path, content=req.content)
    if "error" in res:
        raise HTTPException(status_code=400, detail=res["error"])
    return res

@app.post("/api/fs/create-file")
async def fs_create_file_endpoint(req: FSCreateFileRequest):
    """Creates a new file in any writable folder on the computer."""
    res = filesystem_service.create_file(raw_dir=req.dir_path, filename=req.filename, content=req.content or "")
    if "error" in res:
        raise HTTPException(status_code=400, detail=res["error"])
    return res

@app.post("/api/fs/create-folder")
async def fs_create_folder_endpoint(req: FSCreateFolderRequest):
    """Creates a new folder on the computer."""
    res = filesystem_service.create_folder(raw_parent=req.parent_path, folder_name=req.folder_name)
    if "error" in res:
        raise HTTPException(status_code=400, detail=res["error"])
    return res

@app.post("/api/fs/rename")
async def fs_rename_endpoint(req: FSRenameRequest):
    """Renames a computer file or folder."""
    res = filesystem_service.rename_item(raw_source=req.source_path, new_name=req.new_name)
    if "error" in res:
        raise HTTPException(status_code=400, detail=res["error"])
    return res

@app.post("/api/fs/duplicate")
async def fs_duplicate_endpoint(req: FSDuplicateRequest):
    """Duplicates a computer file or folder."""
    res = filesystem_service.duplicate_item(raw_source=req.source_path)
    if "error" in res:
        raise HTTPException(status_code=400, detail=res["error"])
    return res

@app.post("/api/fs/delete")
async def fs_delete_endpoint(req: FSDeleteRequest):
    """Deletes a file or directory with system safety protection."""
    res = filesystem_service.delete_item(raw_path=req.path)
    if "error" in res:
        raise HTTPException(status_code=400, detail=res["error"])
    return res

@app.get("/api/fs/search")
async def fs_search_endpoint(path: Optional[str] = None, q: str = ""):
    """Searches files and contents recursively in a computer folder."""
    return filesystem_service.search_filesystem(raw_base=path or "", query=q)

@app.post("/api/fs/link-project")
async def fs_link_project_endpoint(req: FSLinkProjectRequest):
    """Links any existing directory on the computer as a Xod project workspace."""
    try:
        return project_storage_service.link_folder(
            folder_path=req.path,
            name=req.name,
            description=req.description or "",
            color=req.color or "#10b981",
            icon=req.icon or "folder",
            tags=req.tags
        )
    except Exception as e:
        raise HTTPException(status_code=400, detail=str(e))

@app.delete("/api/projects/{slug}/unlink")
async def fs_unlink_project_endpoint(slug: str):
    """Unlinks a project workspace without deleting files on the computer."""
    res = project_storage_service.unlink_project(slug=slug)
    if "error" in res:
        raise HTTPException(status_code=400, detail=res["error"])
    return res


# -------------------------------------------------------------
# Autonomous Browser Sandbox & Computer Control Endpoints
# -------------------------------------------------------------

class BrowserNavigateRequest(BaseModel):
    url: str

class BrowserClickRequest(BaseModel):
    target: str

class BrowserTypeRequest(BaseModel):
    selector: str
    text: str
    press_enter: Optional[bool] = False
    clear_first: Optional[bool] = True

class BrowserClickCoordsRequest(BaseModel):
    preview_token: Optional[str] = None
    x: float
    y: float
    button: Optional[str] = "left"

class BrowserTypeDirectRequest(BaseModel):
    preview_token: Optional[str] = None
    text: str
    press_enter: Optional[bool] = False

class BrowserEvaluateRequest(BaseModel):
    expression: str

class BrowserScrollRequest(BaseModel):
    direction: Optional[str] = "down"
    amount: Optional[int] = 500
    to_selector: Optional[str] = None

class BrowserHoverRequest(BaseModel):
    target: str

class BrowserKeyRequest(BaseModel, extra="forbid"):
    key: str

class BrowserWaitRequest(BaseModel):
    target: Optional[str] = None
    condition: Optional[str] = "selector"
    value: Optional[str] = None
    timeout_sec: Optional[float] = 10.0

class BrowserPdfRequest(BaseModel):
    filename: Optional[str] = None
    landscape: Optional[bool] = False
    print_background: Optional[bool] = True

class BrowserUploadRequest(BaseModel):
    file_paths: List[str]
    selector_or_index: Optional[Any] = None

class BrowserAxTreeRequest(BaseModel):
    max_nodes: Optional[int] = 60

class BrowserMissionRequest(BaseModel):
    goal: str
    start_url: Optional[str] = None
    max_steps: Optional[int] = 6

class BrowserRunRequest(BaseModel):
    steps: list
    owner: Optional[str] = "browser-run"
    stop_on_failure: Optional[bool] = True
    max_recoveries: Optional[int] = 2


class BrowserTabActionRequest(BaseModel):
    action: str = "list"
    target_id: Optional[str] = None
    url: Optional[str] = "about:blank"
    target_index: Optional[int] = None
    target_url_contains: Optional[str] = None
    target_title_contains: Optional[str] = None

class BrowserAdoptRequest(BaseModel):
    port: Optional[int] = None

class BrowserSelectRequest(BaseModel):
    selector: str
    value: str

class BrowserDragRequest(BaseModel):
    source: str
    target: str

class BrowserDialogRequest(BaseModel):
    accept: Optional[bool] = True
    prompt_text: Optional[str] = None

class BrowserParallelJobsRequest(BaseModel):
    jobs: List[Dict[str, Any]]
    close_after: Optional[bool] = False

class BrowserSteerRequest(BaseModel):
    instruction: str
    source: Optional[str] = "user"

class BrowserFindTabRequest(BaseModel):
    site_or_url: str
    adopt_first: Optional[bool] = True
    open_if_missing: bool = False

class BrowserObserveRequest(BaseModel):
    max_elements: Optional[int] = 60
    filter_type: Optional[str] = "all"

class BrowserInteractRequest(BaseModel):
    index: Optional[Any] = None
    selector: Optional[str] = None
    text_target: Optional[str] = None
    action: Optional[str] = "click"
    text: Optional[str] = None
    press_enter: Optional[bool] = False
    clear_first: Optional[bool] = True

class BrowserFormFillRequest(BaseModel):
    fields: List[Dict[str, Any]]
    submit_index: Optional[Any] = None

class BrowserVisibilityRequest(BaseModel):
    visible: bool = True

class BrowserExtractDataRequest(BaseModel):
    instruction: str
    schema_description: Optional[str] = None

class BrowserCookiesRequest(BaseModel):
    action: Optional[str] = "get"
    cookies: Optional[List[Dict[str, Any]]] = None

class BrowserRestartRequest(BaseModel):
    clear_profile: Optional[bool] = False
    visible: Optional[bool] = None

class BrowserUnstuckRequest(BaseModel):
    reload_if_blank: Optional[bool] = True

class BrowserCaptchaSolveRequest(BaseModel):
    auto_click: Optional[bool] = True
    wait_sec: Optional[float] = 12.0

class ComputerRunRequest(BaseModel):
    command: str
    cwd: Optional[str] = None
    timeout_sec: Optional[int] = 45

class ComputerNotifyRequest(BaseModel):
    title: str
    message: str
    sound: Optional[bool] = False

class ComputerRevealRequest(BaseModel):
    path: Optional[str] = None
    target: Optional[str] = None
    folder: Optional[str] = None

class ComputerFindRequest(BaseModel):
    query: str
    root_dir: Optional[str] = None
    max_results: Optional[int] = 30

class ComputerManageFileRequest(BaseModel):
    action: str
    src: str
    dst: Optional[str] = None

class ComputerClipboardRequest(BaseModel):
    text: str

class ComputerProcessKillRequest(BaseModel):
    pid: int
    force: Optional[bool] = False

class ComputerStartJobRequest(BaseModel):
    name: str
    command: str
    cwd: Optional[str] = None

class ComputerAIReviewRequest(BaseModel):
    intent: Optional[str] = None

class ComputerAIExecuteActionRequest(BaseModel):
    action_type: str
    params: Dict[str, Any]

class ComputerFileReadRequest(BaseModel):
    filepath: str
    max_bytes: Optional[int] = 50000

class ComputerFileWriteRequest(BaseModel):
    filepath: str
    content: str
    create_dirs: Optional[bool] = True

class ComputerFilePatchRequest(BaseModel):
    filepath: str
    search_text: str
    replace_text: str


@app.get("/api/browser/status")
async def get_browser_status():
    """Returns current state of the browser controller (sandbox or adopted user Chrome)."""
    return browser_sandbox_service.get_state()

@app.get("/api/browser/identity")
async def get_browser_identity(port: Optional[int] = None):
    """Identifies which Chrome instance Xod currently holds (or on a specific port) — W2/E8 etiquette."""
    try:
        current = await browser_sandbox_service.identify_chrome(port=port)
        return {
            "success": True,
            "browser_mode": browser_sandbox_service.browser_mode,
            "active_port": browser_sandbox_service.active_port(),
            "identity": current,
        }
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))

@app.post("/api/browser/adopt")
async def browser_adopt_endpoint(req: Optional[BrowserAdoptRequest] = None):
    """Safely adopts the user's real signed-in Chrome over CDP (never hijacks another agent or pretends sandbox is user Chrome)."""
    try:
        return await browser_sandbox_service.adopt_user_chrome(port=req.port if req else None)
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))

@app.post("/api/browser/detach")
async def browser_detach_endpoint():
    """Detaches from an adopted user Chrome back to Xod's sandbox without touching the user's Chrome."""
    return browser_sandbox_service.detach_user_chrome()

@app.post("/api/browser/find-tab")
async def browser_find_tab_endpoint(req: BrowserFindTabRequest):
    """Bind an open tab without activating it. Creation is opt-in."""
    try:
        return await browser_sandbox_service.find_tab(
            site_or_url=req.site_or_url, open_if_missing=req.open_if_missing,
            adopt_first=True if req.adopt_first is None else bool(req.adopt_first),
        )
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))

@app.post("/api/browser/mission/steer")
async def browser_mission_steer_endpoint(req: BrowserSteerRequest):
    """Sends a live steering instruction into a running or paused browser mission (Replit/Muse style)."""
    return browser_sandbox_service.steer_mission(instruction=req.instruction, source=req.source or "user")

@app.get("/api/browser/sessions")
async def browser_list_sessions_endpoint():
    """Lists active concurrent browser pool sessions."""
    from app.services.browser_pool import browser_pool_service
    return {"success": True, "sessions": browser_pool_service.list_sessions()}

@app.post("/api/browser/sessions/parallel")
async def browser_parallel_sessions_endpoint(req: BrowserParallelJobsRequest):
    """Runs 2+ browser jobs concurrently across separate independent Chrome instances."""
    from app.services.browser_pool import browser_pool_service
    try:
        return await browser_pool_service.run_parallel(req.jobs, close_after=bool(req.close_after))
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))

@app.delete("/api/browser/sessions/{session_id}")
async def browser_close_session_endpoint(session_id: str):
    """Closes a pooled browser session cleanly."""
    from app.services.browser_pool import browser_pool_service
    return browser_pool_service.close_session(session_id)

@app.post("/api/browser/navigate")
async def browser_navigate_endpoint(req: BrowserNavigateRequest):
    """Navigates the background browser to a URL without moving user cursor."""
    try:
        return await browser_sandbox_service.navigate(url=req.url)
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))

@app.post("/api/browser/click")
async def browser_click_endpoint(req: BrowserClickRequest):
    """Clicks an element by selector or visible text inside the background browser."""
    try:
        return await browser_sandbox_service.click(selector_or_text=req.target)
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))

@app.post("/api/browser/type")
async def browser_type_endpoint(req: BrowserTypeRequest):
    """Types text into an input field inside the background browser."""
    try:
        return await browser_sandbox_service.type_text(
            selector=req.selector,
            text=req.text,
            press_enter=bool(req.press_enter),
            clear_first=True if req.clear_first is None else bool(req.clear_first),
        )
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))

@app.post("/api/browser/takeover-preview")
async def browser_takeover_preview():
    return await browser_sandbox_service.takeover_preview()


@app.post("/api/browser/click-coords")
async def browser_click_coords_endpoint(req: BrowserClickCoordsRequest):
    """Dispatches a direct hardware/CDP click at exact (x, y) coordinates for human-in-the-loop intervention."""
    try:
        return await browser_sandbox_service.click_coordinates(x=req.x, y=req.y, button=req.button or "left",
                                                                preview_token=req.preview_token)
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))

@app.post("/api/browser/type-direct")
async def browser_type_direct_endpoint(req: BrowserTypeDirectRequest):
    """Sends keystrokes directly into whatever DOM element has focus."""
    try:
        return await browser_sandbox_service.type_direct(text=req.text, press_enter=bool(req.press_enter),
                                                        preview_token=req.preview_token)
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))

@app.get("/api/browser/content")
async def browser_content_endpoint(max_length: int = 30000):
    """Extracts text, links, and structure from the currently active browser page."""
    try:
        return await browser_sandbox_service.extract_content(max_length=max_length)
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))

@app.post("/api/browser/screenshot")
async def browser_screenshot_endpoint():
    """Captures an immediate screenshot of the AI's current browser page."""
    try:
        return await browser_sandbox_service.take_screenshot()
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))

@app.post("/api/browser/evaluate")
async def browser_evaluate_endpoint(req: BrowserEvaluateRequest):
    """Evaluates JavaScript inside the background browser."""
    try:
        return await browser_sandbox_service.evaluate_js(expression=req.expression)
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))

@app.post("/api/browser/scroll")
async def browser_scroll_endpoint(req: BrowserScrollRequest):
    """Scrolls the page or scrolls to an element."""
    try:
        return await browser_sandbox_service.scroll(
            direction=req.direction or "down",
            amount=req.amount or 500,
            to_selector=req.to_selector
        )
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))

@app.post("/api/browser/hover")
async def browser_hover_endpoint(req: BrowserHoverRequest):
    """Hovers over an element to trigger interactive dropdowns or CSS hover effects."""
    try:
        return await browser_sandbox_service.hover(selector_or_text=req.target)
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))

@app.post("/api/browser/select")
async def browser_select_endpoint(req: BrowserSelectRequest):
    """Selects an option in a <select> dropdown by value, visible label, or index."""
    try:
        return await browser_sandbox_service.select_option(selector=req.selector, value=req.value)
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))

@app.post("/api/browser/drag")
async def browser_drag_endpoint(req: BrowserDragRequest):
    """Performs HTML5 / mouse drag-and-drop between source and target selectors."""
    try:
        return await browser_sandbox_service.drag_and_drop(source=req.source, target=req.target)
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))

@app.post("/api/browser/dialog")
async def browser_dialog_endpoint(req: BrowserDialogRequest):
    """Handles an open JavaScript alert/confirm/prompt dialog or arms the handler for the next one."""
    try:
        return await browser_sandbox_service.handle_dialog(
            accept=True if req.accept is None else bool(req.accept),
            prompt_text=req.prompt_text,
        )
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))

@app.post("/api/browser/key")
async def browser_key_endpoint(req: BrowserKeyRequest):
    """Send one key string such as Enter, Shift+Tab or Ctrl+A to the browser."""
    try:
        return await browser_sandbox_service.press_key(key=req.key)
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))

@app.post("/api/browser/wait")
async def browser_wait_endpoint(req: BrowserWaitRequest):
    """Waits for an element or condition to appear in the DOM."""
    try:
        cond = req.condition or "selector"
        val = req.value or req.target or ""
        return await browser_sandbox_service.wait_for_condition(
            condition=cond,
            value=val,
            timeout_sec=req.timeout_sec or 10.0
        )
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))

@app.get("/api/browser/markdown")
async def browser_markdown_endpoint(max_length: int = 40000):
    """Extracts clean, structured GitHub-flavored Markdown from current page."""
    try:
        return await browser_sandbox_service.extract_clean_markdown(max_length=max_length)
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))

@app.post("/api/browser/screenshot/full")
async def browser_full_screenshot_endpoint():
    """Captures a full scroll-height screenshot of the current page."""
    try:
        return await browser_sandbox_service.capture_full_page_screenshot()
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))

@app.get("/api/browser/tabs")
async def browser_list_tabs_endpoint():
    """Lists open browser tabs."""
    return await browser_sandbox_service.manage_tabs(action="list")

@app.post("/api/browser/tabs")
async def browser_tabs_action_endpoint(req: BrowserTabActionRequest):
    """Performs tab management (list, new, switch, close, claim, release) by id, index, URL, or title."""
    return await browser_sandbox_service.manage_tabs(
        action=req.action,
        target_id=req.target_id,
        url=req.url,
        target_index=req.target_index,
        target_url_contains=req.target_url_contains,
        target_title_contains=req.target_title_contains,
    )

@app.post("/api/browser/mission")
async def browser_mission_endpoint(req: BrowserMissionRequest):
    """Runs an autonomous multi-step perception-action browser mission with live LLM deliberation."""
    try:
        return await browser_sandbox_service.run_browser_mission(
            goal=req.goal,
            start_url=req.start_url,
            max_steps=req.max_steps or 6
        )
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))

@app.post("/api/browser/run")
async def browser_run_endpoint(req: BrowserRunRequest):
    """Runs a deterministic long-form browser run (AGE-99): scripted steps across tabs,
    each verified against the live page, with recovery when a step misses."""
    from app.services.browser_run import run_browser_steps
    try:
        return await run_browser_steps(
            browser_sandbox_service,
            req.steps,
            owner=req.owner or "browser-run",
            stop_on_failure=bool(req.stop_on_failure if req.stop_on_failure is not None else True),
            max_recoveries=int(req.max_recoveries or 2),
        )
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@app.post("/api/browser/observe")
async def browser_observe_endpoint(req: Optional[BrowserObserveRequest] = None):
    """Inspects visible interactive elements with Set-of-Marks indexing and returns grounded text map."""
    try:
        max_el = req.max_elements if req else 60
        filt = req.filter_type if req else "all"
        return await browser_sandbox_service.observe(max_count=max_el or 60, filter=filt or "all")
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))

@app.post("/api/browser/interact")
async def browser_interact_endpoint(req: BrowserInteractRequest):
    """Executes deterministic action directly by element numeric index (Set-of-Marks), selector, or text."""
    try:
        return await browser_sandbox_service.interact_by_index(
            index=req.index,
            action=req.action or "click",
            text=req.text,
            press_enter=bool(req.press_enter),
            clear_first=bool(req.clear_first if req.clear_first is not None else True),
            selector=req.selector,
            text_target=req.text_target
        )
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))

@app.post("/api/browser/form")
async def browser_form_endpoint(req: BrowserFormFillRequest):
    """Batch fills multiple form fields and optionally submits."""
    try:
        return await browser_sandbox_service.fill_form(
            fields=req.fields,
            submit_index=req.submit_index
        )
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))

@app.post("/api/browser/visibility")
async def browser_visibility_endpoint(req: BrowserVisibilityRequest):
    """Toggles Chrome between silent background headless mode and visible macOS desktop window."""
    try:
        # req.visible=True means headless=False
        return await browser_sandbox_service.set_headless_mode(not bool(req.visible))
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))

@app.post("/api/browser/dismiss-overlays")
async def browser_dismiss_overlays_endpoint():
    """Auto-detects and dismisses cookie consent popups, GDPR banners, and overlay backdrops."""
    try:
        return await browser_sandbox_service.dismiss_overlays()
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))

@app.post("/api/browser/restart")
async def browser_restart_endpoint(req: Optional[BrowserRestartRequest] = None):
    """Force-restarts browser, clears dead locks, and optionally wipes cookies/cache for fresh profile."""
    try:
        clear_prof = req.clear_profile if req else False
        headless = not req.visible if (req and req.visible is not None) else None
        return await browser_sandbox_service.restart_browser(clear_profile=clear_prof, headless=headless)
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))

@app.post("/api/browser/unstuck")
async def browser_unstuck_endpoint(req: Optional[BrowserUnstuckRequest] = None):
    """Autonomous self-healing: halts spinners, closes modal dialogs & backdrops, unfreezes scroll."""
    try:
        reload_blank = req.reload_if_blank if req else True
        return await browser_sandbox_service.unstuck(reload_if_blank=reload_blank)
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))

@app.get("/api/browser/captcha/detect")
async def browser_captcha_detect_endpoint():
    """Detects whether active page contains Cloudflare Turnstile, 'Just a moment...', or reCAPTCHA."""
    try:
        return await browser_sandbox_service.detect_captcha()
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))

@app.post("/api/browser/captcha/solve")
async def browser_captcha_solve_endpoint(req: Optional[BrowserCaptchaSolveRequest] = None):
    """Autonomously attempts solving or bypassing detected CAPTCHA barrier."""
    try:
        auto_click = req.auto_click if req else True
        wait_sec = req.wait_sec if req else 12.0
        return await browser_sandbox_service.handle_captcha(auto_click=auto_click, wait_sec=wait_sec)
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))

@app.get("/api/browser/smart-inspect")
async def browser_smart_inspect_endpoint():
    """Gathers single-shot perceptual grounding (Set-of-Marks tags, headings, forms, markdown outline)."""
    try:
        return await browser_sandbox_service.smart_inspect()
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))

@app.get("/api/browser/network/snoop")
async def browser_network_snoop_endpoint(filter_url: Optional[str] = None, limit: Optional[int] = 20):
    """Retrieves intercepted background API/XHR/fetch requests and JSON payloads."""
    try:
        return await browser_sandbox_service.snoop_network(filter_url=filter_url, limit=limit or 20)
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))

@app.post("/api/browser/som-snapshot")
async def browser_som_snapshot_endpoint():
    """Captures a screenshot with high-contrast Set-of-Marks badges overlaid on interactive elements."""
    try:
        return await browser_sandbox_service.take_screenshot(overlay_som=True)
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))

@app.post("/api/browser/extract-data")
async def browser_extract_data_endpoint(req: BrowserExtractDataRequest):
    """Synthesizes clean structured JSON data from current page based on instruction and schema."""
    try:
        return await browser_sandbox_service.extract_structured_data(
            instruction=req.instruction,
            schema_description=req.schema_description
        )
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))

@app.post("/api/browser/cookies")
async def browser_cookies_endpoint(req: BrowserCookiesRequest):
    """Manages browser cookies (get, set, clear)."""
    try:
        return await browser_sandbox_service.manage_cookies(
            action=req.action or "get",
            cookies=req.cookies
        )
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))

@app.get("/api/browser/cookies")
async def browser_get_cookies_endpoint():
    """Gets cookies for the current browser page."""
    try:
        return await browser_sandbox_service.manage_cookies(action="get")
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))

@app.post("/api/browser/pdf")
async def browser_export_pdf_endpoint(req: Optional[BrowserPdfRequest] = None):
    """Exports the current page to a high-resolution PDF file."""
    try:
        r = req or BrowserPdfRequest()
        return await browser_sandbox_service.export_pdf(
            filename=r.filename,
            landscape=r.landscape or False,
            print_background=True if r.print_background is None else r.print_background
        )
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))

@app.post("/api/browser/upload")
async def browser_upload_file_endpoint(req: BrowserUploadRequest):
    """Attaches local files to an input[type='file'] element via CDP."""
    try:
        return await browser_sandbox_service.upload_file(
            file_paths=req.file_paths,
            selector_or_index=req.selector_or_index
        )
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))

@app.get("/api/browser/downloads")
async def browser_downloads_endpoint():
    """Lists files downloaded into sandbox downloads folder."""
    try:
        return await browser_sandbox_service.get_downloads()
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))

@app.post("/api/documents/upload")
async def upload_document_endpoint(file: UploadFile = File(...)):
    """Parses uploaded documents (PDF, DOCX, CSV, TXT, JSON, code, etc.) into clean text and metadata."""
    try:
        content_bytes = await file.read()
        from app.services.document_parser import document_parser_service
        parsed = document_parser_service.parse_bytes(file.filename, content_bytes)
        return parsed
    except Exception as e:
        logger.error(f"Failed to parse uploaded document {file.filename}: {e}")
        raise HTTPException(status_code=500, detail=str(e))

@app.get("/api/browser/ax-tree")
async def browser_ax_tree_endpoint(max_nodes: int = 60):
    """Extracts semantic Accessibility (AX) Tree snapshot via CDP."""
    try:
        return await browser_sandbox_service.extract_accessibility_tree(max_nodes=max_nodes)
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))

@app.get("/api/browser/mission/live")
async def browser_mission_live_endpoint():
    """Returns the latest active or completed autonomous browser mission trace."""
    return browser_sandbox_service.latest_mission or {"status": "idle", "steps": []}

@app.get("/api/computer/profile")
async def computer_profile_endpoint():
    """Returns persistent host machine profile, cwd, and specs."""
    return system_control_service.get_computer_profile()

@app.get("/api/computer/telemetry")
async def computer_telemetry_endpoint():
    """Returns background system telemetry (CPU load, memory, disk, top processes)."""
    return system_control_service.get_system_telemetry()

@app.post("/api/computer/run")
async def computer_run_endpoint(req: ComputerRunRequest):
    """Runs a background shell command safely without stealing active window focus."""
    return await system_control_service.run_command(
        command=req.command,
        cwd=req.cwd,
        timeout_sec=req.timeout_sec or 45
    )

@app.post("/api/computer/run-stream")
async def computer_run_stream_endpoint(req: ComputerRunRequest):
    """Streams live stdout and stderr chunks in real time via Server-Sent Events (SSE)."""
    async def event_generator():
        async for event in system_control_service.run_command_stream(
            command=req.command,
            cwd=req.cwd,
            timeout_sec=req.timeout_sec or 60
        ):
            yield f"data: {json.dumps(event)}\n\n"

    return StreamingResponse(
        event_generator(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no"
        }
    )

@app.get("/api/computer/history")
async def computer_history_endpoint():
    """Returns recent background command executions."""
    return system_control_service.command_history

@app.post("/api/computer/notify")
async def computer_notify_endpoint(req: ComputerNotifyRequest):
    """Sends a native macOS notification banner to the user."""
    return await system_control_service.notify_user(
        title=req.title,
        message=req.message,
        sound=bool(req.sound)
    )

@app.post("/api/computer/reveal")
@app.post("/api/computer/open-finder")
async def computer_reveal_endpoint(req: ComputerRevealRequest):
    """Reveals a file or directory in macOS Finder."""
    target = req.path or req.target or req.folder or ""
    return await system_control_service.reveal_in_finder(path=target)

@app.post("/api/computer/find")
async def computer_find_endpoint(req: ComputerFindRequest):
    """Instant Spotlight search for files across the computer."""
    return await system_control_service.find_files(
        query=req.query,
        root_dir=req.root_dir,
        max_results=req.max_results or 30
    )

@app.post("/api/computer/file/manage")
async def computer_file_manage_endpoint(req: ComputerManageFileRequest):
    """Safely manages files (trash to macOS Trash, copy, move, mkdir)."""
    return await system_control_service.manage_file(
        action=req.action,
        src=req.src,
        dst=req.dst
    )

@app.get("/api/computer/clipboard")
async def computer_clipboard_get_endpoint():
    """Reads current text from macOS clipboard."""
    return await system_control_service.read_clipboard()

@app.post("/api/computer/clipboard")
async def computer_clipboard_set_endpoint(req: ComputerClipboardRequest):
    """Sets text into macOS clipboard."""
    return await system_control_service.write_clipboard(text=req.text)

@app.get("/api/computer/port/{port}")
async def computer_port_inspect_endpoint(port: int):
    """Inspects processes listening on a port."""
    return await system_control_service.inspect_port(port=port)

@app.post("/api/computer/process/kill")
async def computer_kill_process_endpoint(req: ComputerProcessKillRequest):
    """Safely terminates a process by PID."""
    return await system_control_service.kill_process(pid=req.pid, force=bool(req.force))

@app.get("/api/computer/jobs")
async def computer_jobs_list_endpoint():
    """Lists running background daemon jobs."""
    return {"jobs": system_control_service.list_jobs()}

@app.post("/api/computer/jobs")
async def computer_jobs_start_endpoint(req: ComputerStartJobRequest):
    """Starts a persistent background daemon job."""
    return await system_control_service.start_background_job(
        name=req.name,
        command=req.command,
        cwd=req.cwd
    )

@app.post("/api/computer/jobs/{job_id}/stop")
async def computer_jobs_stop_endpoint(job_id: str, force: Optional[bool] = False):
    """Stops a background daemon job."""
    return await system_control_service.stop_job(job_id=job_id, force=bool(force))

@app.get("/api/computer/jobs/{job_id}/logs")
async def computer_jobs_logs_endpoint(job_id: str, tail: Optional[int] = 100):
    """Retrieves logs from a background daemon job."""
    return system_control_service.get_job_logs(job_id=job_id, tail=tail or 100)

@app.get("/api/computer/ports")
async def computer_ports_endpoint():
    """Returns all active listening TCP ports discovered dynamically on the machine."""
    ports = system_control_service.get_listening_ports()
    return {"ports": ports, "count": len(ports)}

@app.post("/api/computer/ai/review")
async def computer_ai_review_endpoint(req: ComputerAIReviewRequest):
    """Triggers an AI host diagnostic audit synthesizing live telemetry, ports, and memory."""
    return await system_control_service.ai_review_system(user_intent=req.intent)

@app.post("/api/computer/ai/execute_action")
async def computer_ai_execute_action_endpoint(req: ComputerAIExecuteActionRequest):
    """Executes an AI-recommended or user-selected remediation action."""
    return await system_control_service.execute_system_action(action_type=req.action_type, params=req.params)

@app.post("/api/computer/file/read")
async def computer_file_read_endpoint(req: ComputerFileReadRequest):
    """Reads a file from the host filesystem."""
    return system_control_service.read_file(filepath=req.filepath, max_bytes=req.max_bytes or 50000)

@app.post("/api/computer/file/write")
async def computer_file_write_endpoint(req: ComputerFileWriteRequest):
    """Writes content to a file on the host filesystem."""
    return system_control_service.write_file(filepath=req.filepath, content=req.content, create_dirs=bool(req.create_dirs))

@app.post("/api/computer/file/patch")
async def computer_file_patch_endpoint(req: ComputerFilePatchRequest):
    """Replaces text in a file on the host filesystem."""
    return system_control_service.patch_file(filepath=req.filepath, search_text=req.search_text, replace_text=req.replace_text)


# ==============================================================================
# Hands-Free Voice Engine & Model Lab Endpoints
# ==============================================================================
from app.services.voice import voice_engine
from app.services.trace_recorder import get_lab_stats, export_training_data, set_feedback

class VoiceCommandRequest(BaseModel):
    query: str
    speak_back: Optional[bool] = True
    safe_only: Optional[bool] = False   # hands-free conversation: nothing that changes files

class VoiceTTSRequest(BaseModel):
    text: str
    voice: Optional[str] = None

class SpeechRequest(BaseModel):
    text: str
    voice: Optional[str] = None
    rate: Optional[int] = None

class SpeechSettings(BaseModel):
    mode: Optional[str] = None
    voice: Optional[str] = None
    rate: Optional[int] = None
    wake: Optional[bool] = None

class TraceFeedbackRequest(BaseModel):
    trace_id: str
    value: int  # +1 (good) or -1 (bad)

class LabExportRequest(BaseModel):
    specialist: Optional[str] = "intent_router"

# ---------------------------------------------------------------- first-run setup (services/setup_wizard.py)
class SetupChoice(BaseModel):
    provider: str
    model: str
    base_url: Optional[str] = ""

class SetupDownload(BaseModel):
    repo: str

class RoutingSettings(BaseModel):
    mode: Optional[str] = None
    provider: Optional[str] = None
    model: Optional[str] = None
    monthly_budget_usd: Optional[float] = None
    price_overrides: Optional[Dict[str, List[float]]] = None


@app.get("/api/routing")
async def routing_status_endpoint():
    from app.services import llm_routing
    return llm_routing.summary()


@app.post("/api/routing")
async def routing_save_endpoint(req: RoutingSettings):
    from app.services import llm_routing
    llm_routing.save_settings(**req.model_dump())
    return llm_routing.summary()


class ReportRequest(BaseModel):
    title: Optional[str] = None
    question: Optional[str] = None
    html: str
    sources: Optional[List[Dict[str, str]]] = None
    pdf: bool = True


@app.post("/api/reports")
async def report_create_endpoint(req: ReportRequest):
    """Turns an answer into a shareable page (+ PDF) in the data folder's reports/."""
    from app.services import reports
    title = await reports.better_title(req.title or "", req.question or "")
    return await asyncio.to_thread(reports.make_report, title, req.question or "", req.html, req.sources, req.pdf)


class PackToggle(BaseModel):
    enabled: bool


@app.get("/api/packs")
async def packs_list_endpoint():
    from app.services import packs
    return {"packs": packs.status()}


@app.post("/api/packs/{pack_id}")
async def packs_toggle_endpoint(pack_id: str, req: PackToggle):
    from app.services import packs
    return packs.set_enabled(pack_id, req.enabled)


@app.get("/api/setup")
async def setup_status_endpoint():
    from app.services import setup_wizard
    return await setup_wizard.status()

@app.post("/api/setup/download")
async def setup_download_endpoint(req: SetupDownload):
    from app.services.local_engine import start_download
    return start_download(req.repo)

@app.get("/api/setup/download")
async def setup_download_status_endpoint(repo: str):
    from app.services.local_engine import download_status
    return download_status(repo)

@app.get("/api/models/quick")
async def models_quick_endpoint():
    """The model switcher at the top of the page (setup_wizard.quick)."""
    from app.services import setup_wizard
    return await setup_wizard.quick()

@app.get("/api/secrets/health")
async def secrets_health_endpoint():
    """Whether Xod can read its saved API keys from the Keychain right now (services/keychain.py)."""
    from app.services import secret_store
    return secret_store.health()

@app.post("/api/secrets/retry")
async def secrets_retry_endpoint():
    """Reads the Keychain again; macOS asks whether Xod may (Always Allow keeps it)."""
    from app.config import reload_secrets
    return await asyncio.to_thread(reload_secrets)

@app.post("/api/setup/choose")
async def setup_choose_endpoint(req: SetupChoice):
    from app.services import setup_wizard
    res = setup_wizard.choose(req.provider, req.model, req.base_url or "")
    if res.get("success") and req.provider == "underkeel":
        # Feature #3: picking an Underkeel model loads it, through the server's
        # own /api/models/load, before the next chat — so the OFF -> ON sequence
        # (pick it again after turning it off) brings local answering back. A
        # load that cannot happen (memory budget, no server) is stated in the
        # response as a warning, never left to reroute a later chat silently.
        load = await llm_service.load_underkeel_model(req.model)
        res["load"] = {k: v for k, v in load.items() if k != "decision"}
        if not load.get("success"):
            res["warning"] = load.get("message", "The model did not load.")
    return res

@app.post("/api/setup/test")
async def setup_test_endpoint():
    """Explicit, possibly billed check of the saved model, not an Auto or specialist pick."""
    import time as _t
    from urllib.parse import urlsplit
    t = _t.time()
    info = llm_service.get_endpoint_info()
    identity = {"provider": info["provider"], "model": info["model"],
                "route": urlsplit(info["base_url"]).hostname}
    try:
        msg = await llm_service.chat_completion(
            [{"role": "user", "content": "Say hi in five words or fewer."}],
            max_tokens=40, think=False, endpoint_override=info)
        from app.services.llm import _base_model_id
        actual = {"provider": msg.get("_provider", info["provider"]), "model": msg.get("_model", info["model"]),
                  "response_model": msg.get("_response_model")}
        matched = actual["provider"] == info["provider"] and actual["model"] == info["model"]
        if actual["response_model"]:
            matched = matched and _base_model_id(actual["response_model"]) == _base_model_id(info["model"])
        reply = (msg.get("content") or "").strip()[:200]
        return {"success": bool(reply) and matched, "reply": reply, **identity,
                "actual": actual, "matched_selection": matched,
                "error": "" if reply and matched else "The saved model was not verified. A different model, fallback or empty response is not a successful connection test.",
                "seconds": round(_t.time() - t, 1)}
    except Exception as e:
        error = str(e)
        if info.get("api_key") not in ("", "missing", "local", "lm-studio", "ollama", None):
            error = error.replace(info["api_key"], "[redacted]")
        return {"success": False, **identity, "error": error[:300]}

@app.post("/api/setup/complete")
async def setup_complete_endpoint():
    from app.services import setup_wizard
    return setup_wizard.complete()

# This computer and the AI on it (services/machine.py, services/autoconnect.py).
@app.get("/api/machine")
async def machine_endpoint(fresh: bool = False):
    from app.services import machine
    return await asyncio.to_thread(machine.profile, fresh)

@app.get("/api/autoconnect")
async def autoconnect_state_endpoint(since: int = 0):
    """What Xod found and did; `events` holds only those after `since` (an event id) for the page's notices."""
    from app.services import autoconnect
    s = autoconnect.state()
    return {**s, "events": autoconnect.events(since)}

@app.post("/api/autoconnect/check")
async def autoconnect_check_endpoint():
    from app.services import autoconnect
    return await autoconnect.check()

# Local models through Ollama: install it, recommended models for this computer, downloads (services/ollama_hub.py).
class OllamaModel(BaseModel):
    name: str

class OllamaQuery(BaseModel):
    query: str

@app.get("/api/ollama")
async def ollama_overview_endpoint():
    from app.services import ollama_hub
    return await ollama_hub.overview()

@app.post("/api/ollama/install")
async def ollama_install_endpoint():
    from app.services import ollama_hub
    return await ollama_hub.install_ollama()

@app.post("/api/ollama/start")
async def ollama_start_endpoint():
    from app.services import ollama_hub
    return await ollama_hub.start_ollama()

@app.post("/api/ollama/resolve")
async def ollama_resolve_endpoint(req: OllamaQuery):
    from app.services import ollama_hub
    return await ollama_hub.resolve(req.query)

@app.post("/api/ollama/pull")
async def ollama_pull_endpoint(req: OllamaModel):
    from app.services import ollama_hub
    return await ollama_hub.start_pull(req.name)

@app.get("/api/ollama/pull")
async def ollama_pull_status_endpoint(name: str):
    from app.services import ollama_hub
    return ollama_hub.pull_status(name)

@app.post("/api/ollama/pull/cancel")
async def ollama_pull_cancel_endpoint(req: OllamaModel):
    from app.services import ollama_hub
    return ollama_hub.cancel_pull(req.name)

@app.post("/api/ollama/delete")
async def ollama_delete_endpoint(req: OllamaModel):
    from app.services import ollama_hub
    return await ollama_hub.delete(req.name)

VOICE_MAC_ONLY = {"success": False, "mac_only": True,
                  "error": "Talking to Xod uses speech recognition that runs on a Mac (Apple silicon) for now. On this PC, type instead."}


@app.post("/api/voice/transcribe")
async def voice_transcribe_endpoint(request: Request):
    """Speech to text on this Mac (local Whisper). Body: the raw recording (webm/ogg/mp4/wav)."""
    if sys.platform != "darwin":
        return VOICE_MAC_ONLY
    from app.services import speech_to_text
    # ?partial=1: a live caption while you're still talking; skipped if Whisper is busy, so the
    # real transcription of what you said never waits behind a caption.
    return await speech_to_text.transcribe(await request.body(), partial=request.query_params.get("partial") == "1")


@app.post("/api/voice/prepare")
async def voice_prepare_endpoint():
    """Loads speech recognition ahead of time (a conversation or "Hey Xod" listening is starting)."""
    if sys.platform != "darwin":
        return {**VOICE_MAC_ONLY, "ready": False}
    from app.services import speech_to_text
    return await speech_to_text.prepare()


@app.post("/api/voice/wake")
async def voice_wake_endpoint(request: Request):
    """Hands-free: was this short clip "Hey Xod…"? Returns the transcript, wake and the rest of the sentence."""
    if sys.platform != "darwin":
        return VOICE_MAC_ONLY
    from app.services import agora_voice, speech_to_text
    if agora_voice.is_phone_call_active():
        return {"wake": False, "transcript": "", "rest": "", "suppressed": "phone_call_active"}
    return await speech_to_text.wake(await request.body())


def _extract_openai_text(content: Any) -> str:
    if isinstance(content, str):
        return content.strip()
    if isinstance(content, list):
        parts = []
        for item in content:
            if isinstance(item, dict) and item.get("type") in ("text", "input_text"):
                t = str(item.get("text") or "").strip()
                if t:
                    parts.append(t)
            elif isinstance(item, str) and item.strip():
                parts.append(item.strip())
        return " ".join(parts).strip()
    return str(content or "").strip()


def _friendly_tool_activity(tname: str, raw_label: str = "") -> str:
    clean = (raw_label or "").strip()
    if clean and len(clean) <= 90 and not clean.startswith("{"):
        return clean
    friendly = {
        "remote_device": "Reaching your remote device…",
        "shell_exec": "Running a command on your Mac…",
        "run_command": "Running a command on your Mac…",
        "run_shell": "Running a command on your Mac…",
        "desktop_action": "Checking your desktop…",
        "chrome_tabs": "Checking Chrome tabs…",
        "browser_open": "Checking the browser…",
        "web_search": "Searching the web…",
        "omni_search": "Searching the web…",
        "you_search": "Searching the web…",
        "tavily_search": "Searching the web…",
        "search_web": "Searching the web…",
        "file_read": "Reading files…",
        "file_write": "Updating a file…",
    }
    if tname in friendly:
        return friendly[tname]
    if tname:
        return f"Using {tname.replace('_', ' ')}…"
    return "Working…"


_AGORA_STOP_RE = re.compile(
    r"(?:"
    r"<!--"
    r"|\n+\s*(?:#{1,4}\s*)?(?:\*\*|__)?(?:Checked|Sources?|Source\s+links?|Context\s+links?|References?|Citations?)(?:\*\*|__)?\s*:?(?:\s*(?:\n|$)|\s+\S)"
    r"|\n+\s*---+\s*(?:\n|$)"
    r")",
    re.IGNORECASE,
)


class _SpokenChunkFilter:
    """
    Streams spoken-friendly text for Agora TTS while cleanly cutting off desktop-only
    footers (`**Source links**`, `**Checked:** ...`, `Sources:`, `<!-- xod-work:... -->`,
    `<!-- xod-apps:... -->`, `<!-- xod-build:... -->`) even when a marker is split across
    SSE token boundaries.
    """

    HOLD_CHARS = 44

    def __init__(self) -> None:
        self._buf = ""
        self._stopped = False

    @staticmethod
    def _clean(text: str) -> str:
        s = re.sub(r"\[([^\]]+)\]\(https?://[^)]+\)", r"\1", text)
        s = re.sub(r"https?://\S+", "", s)
        s = re.sub(r"\[\s*(?:\d+|ok)\s*\]", "", s, flags=re.IGNORECASE)
        s = re.sub(r"[*_`#]+", "", s)
        return s

    def feed(self, raw_piece: str) -> str:
        if self._stopped or not raw_piece:
            return ""
        self._buf += raw_piece
        m = _AGORA_STOP_RE.search(self._buf)
        if m:
            self._stopped = True
            head = self._buf[: m.start()].rstrip()
            self._buf = ""
            return self._clean(head)
        if len(self._buf) <= self.HOLD_CHARS:
            return ""
        # If an inline markdown link [label](https://...) is mid-stream, wait for ')' (up to 180 chars)
        # so the URL is cleanly stripped instead of leaking across a chunk boundary.
        if ("[" in self._buf or "http" in self._buf) and len(self._buf) < 180:
            last_open = self._buf.rfind("[")
            if last_open != -1 and ")" not in self._buf[last_open:]:
                return ""
        emit = self._buf[: -self.HOLD_CHARS]
        self._buf = self._buf[-self.HOLD_CHARS :]
        return self._clean(emit)

    def flush(self) -> str:
        if self._stopped or not self._buf:
            self._buf = ""
            return ""
        m = _AGORA_STOP_RE.search(self._buf)
        tail = self._buf[: m.start()].rstrip() if m else self._buf
        self._buf = ""
        self._stopped = True
        return self._clean(tail)


_AGORA_INFLIGHT: Dict[str, Any] = {"key": "", "at": 0.0, "active": False}

_VOICE_SCREENER_NOISE_RE = re.compile(
    r"(?:```|^\s*[-*•]\s+|^\s*\d+\.\s+|/[A-Za-z0-9_.-]+/[A-Za-z0-9_./-]+|"
    r"https?://|\*\*|let me know if (?:you(?:'d| would)? like|there(?:'s| is) anything)|"
    r"here(?:'s| is) (?:what i found|a summary|the breakdown))",
    re.I | re.M,
)

_VOICE_SCREENER_SYSTEM = (
    "You are a voice-call speech editor. Rewrite the assistant's draft so it sounds like a sharp, "
    "natural human talking out loud on a phone call.\n"
    "- Match length naturally to what the user asked: a simple confirmation or yes/no can be 1 word "
    "or a quick phrase; a normal answer can be a few sentences; a detailed question can be a crisp "
    "spoken paragraph.\n"
    "- Cut everything a human would never read aloud: filler preambles ('Sure!', 'Great question!', "
    "'Here's what I found:'), file paths, code/JSON, markdown/bullets, tool/step recaps, repetitive "
    "caveats, and sign-offs ('Let me know if you need anything else').\n"
    "- Keep all real facts, never invent anything, and output ONLY the final spoken words."
)


def _needs_voice_screening(text: str) -> bool:
    t = (text or "").strip()
    if not t:
        return False
    if len(t) > 180:
        return True
    return bool(_VOICE_SCREENER_NOISE_RE.search(t))


async def _screen_spoken_reply(user_text: str, raw_reply: str) -> str:
    """Use a fast, cheap Fireworks Flash model to trim verbose/noisy agent drafts into
    natural human speech before Agora TTS reads them aloud. Falls back cleanly on timeout."""
    import time
    cleaned = (raw_reply or "").strip()
    if not cleaned or not _needs_voice_screening(cleaned):
        return cleaned
    t0 = time.time()
    try:
        from app.services.llm import llm_service
        info = llm_service._build_endpoint("fireworks")
        api_key = (info.get("api_key") or "").strip()
        base_url = (info.get("base_url") or "https://api.fireworks.ai/inference/v1").rstrip("/")
        if not api_key:
            return cleaned
        model = "accounts/fireworks/models/minimax-m3p1-flash"
        payload = {
            "model": model,
            "temperature": 0.2,
            "max_tokens": 220,
            "messages": [
                {"role": "system", "content": _VOICE_SCREENER_SYSTEM},
                {
                    "role": "user",
                    "content": f"User asked: {(user_text or '')[:300]}\n\nDraft reply:\n{cleaned[:3000]}",
                },
            ],
        }
        async with httpx.AsyncClient(timeout=10.0) as client:
            r = await client.post(
                f"{base_url}/chat/completions",
                headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"},
                json=payload,
            )
            if r.status_code != 200:
                logger.warning("Agora Voice Screener HTTP %s; using raw reply", r.status_code)
                return cleaned
            data = r.json()
            out = (
                (((data.get("choices") or [{}])[0].get("message") or {}).get("content")) or ""
            ).strip()
            # Strip any accidental <think>...</think> blocks from reasoning models
            out = re.sub(r"<think>.*?</think>", "", out, flags=re.S | re.I).strip()
            if out:
                ms = (time.time() - t0) * 1000.0
                logger.info(
                    "Agora Voice Screener (%s): %d -> %d chars in %.0fms",
                    model.rsplit("/", 1)[-1], len(cleaned), len(out), ms,
                )
                return out
    except Exception as e:
        logger.warning("Agora Voice Screener skipped (%s); using raw reply", e)
    return cleaned


@app.post("/api/agora/v1/chat/completions")
async def agora_custom_llm_endpoint(request: Request):
    """
    OpenAI-compatible SSE endpoint for Agora ConvoAI Custom LLM.
    Lets Agora neural voice calls run Xod's FULL agent (all 32+ tools, terminal,
    Tailscale remote_device, browser, and cross-chat memory), protected by a
    per-session secret Bearer token.
    """
    import hmac
    import time
    import uuid
    from app.services import agora_voice
    auth = (request.headers.get("authorization") or "").strip()
    token = auth[7:].strip() if auth.lower().startswith("bearer ") else auth
    if not token:
        token = (request.headers.get("x-api-key") or "").strip()
    expected = agora_voice.get_agora_llm_secret()
    if not token or not hmac.compare_digest(token, expected):
        logger.warning("Agora Custom LLM unauthorized request (host=%s)", request.headers.get("host", ""))
        raise HTTPException(status_code=401, detail="Unauthorized")

    try:
        body = await request.json()
    except Exception:
        raise HTTPException(status_code=400, detail="Invalid JSON body")

    want_stream = body.get("stream", True) is not False
    raw_msgs = body.get("messages") or []
    user_msgs: List[Dict[str, str]] = []
    for m in raw_msgs:
        if not isinstance(m, dict):
            continue
        role = str(m.get("role") or "").strip().lower()
        if role not in ("user", "assistant"):
            continue
        txt = _extract_openai_text(m.get("content"))
        if txt:
            user_msgs.append({"role": role, "content": txt})
    if not user_msgs:
        user_msgs = [{"role": "user", "content": "Hello"}]

    last_user = next((m["content"] for m in reversed(user_msgs) if m["role"] == "user"), "")
    logger.info("Agora Custom LLM turn: stream=%s msgs=%d user=%r", want_stream, len(user_msgs), last_user[:120])

    # Guard against Agora ConvoAI retrying the exact same turn 2-15s later while a multi-step
    # browser/desktop task is already running — prevents duplicate tabs & Playwright fallback collisions.
    norm_key = re.sub(r"\s+", " ", (last_user or "").strip().lower())
    now_ts = time.time()
    if (
        norm_key
        and _AGORA_INFLIGHT.get("active")
        and _AGORA_INFLIGHT.get("key") == norm_key
        and (now_ts - float(_AGORA_INFLIGHT.get("at") or 0.0)) < 35.0
    ):
        logger.info("Agora Custom LLM duplicate in-flight turn ignored: %r", last_user[:80])
        cid_dup = f"chatcmpl-{uuid.uuid4().hex[:12]}"
        created_dup = int(now_ts)
        dup_msg = "Still working on that right now — give me just a moment."
        if want_stream:
            async def _dup_sse():
                chunk_obj = {
                    "id": cid_dup,
                    "object": "chat.completion.chunk",
                    "created": created_dup,
                    "model": "xod-agent",
                    "choices": [{"index": 0, "delta": {"role": "assistant", "content": dup_msg}, "finish_reason": None}],
                }
                yield f"data: {json.dumps(chunk_obj)}\n\n"
                end_obj = {
                    "id": cid_dup,
                    "object": "chat.completion.chunk",
                    "created": created_dup,
                    "model": "xod-agent",
                    "choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}],
                }
                yield f"data: {json.dumps(end_obj)}\n\n"
                yield "data: [DONE]\n\n"
            return StreamingResponse(_dup_sse(), media_type="text/event-stream")
        return JSONResponse({
            "id": cid_dup,
            "object": "chat.completion",
            "created": created_dup,
            "model": "xod-agent",
            "choices": [{"index": 0, "message": {"role": "assistant", "content": dup_msg}, "finish_reason": "stop"}],
        })

    _AGORA_INFLIGHT["key"] = norm_key
    _AGORA_INFLIGHT["at"] = now_ts
    _AGORA_INFLIGHT["active"] = True
    call_target = agora_voice.get_call_target()
    is_muse_call = call_target.get("mode") == "muse"
    muse_name = call_target.get("muse_name") or "Muse"
    cid = f"chatcmpl-{uuid.uuid4().hex[:12]}"
    created = int(time.time())

    if is_muse_call and last_user:
        # Relay spoken turn directly to the connected Muse (e.g. Tree) on the home computer.
        # Do NOT route through chat_endpoint / AgenticResearcher here: the Muse/home-computer
        # wrapper tripped _FAST_EXCLUDE_RE and fell back into THIS laptop's local tools.
        asyncio.create_task(asyncio.to_thread(agora_voice.deliver_muse_voice_turn, last_user, muse_name))
        agora_voice.set_call_activity(
            state="thinking",
            activity=f"Relaying to {muse_name}…",
            tool="tree_inbox",
            user_text=last_user,
            reply_text="",
        )
        muse_msgs = [
            {
                "role": "system",
                "content": (
                    f"You are {muse_name}, the user's connected Muse on their home computer, on a live Agora voice call. "
                    f"Their spoken message has just been delivered to {muse_name}'s inbox on the home computer. "
                    f"Reply in 1-2 short, warm, direct spoken sentences (under 35 words, no markdown) confirming you got it "
                    f"or answering conversationally. Never run laptop tools or claim you checked files on this laptop."
                ),
            },
            *user_msgs[-8:],
        ]
        try:
            res = await llm_service.chat_completion(
                messages=muse_msgs,
                temperature=0.3,
                max_tokens=120,
                think=False,
                task="agora_muse",
            )
            raw_reply = (res.get("content") or "").strip() if isinstance(res, dict) else str(res or "").strip()
        except Exception as e:
            logger.warning("Agora Muse direct reply failed: %s", e)
            raw_reply = ""
        final_reply = raw_reply or f"Got it — I've sent that to {muse_name} on your home computer."
        agora_voice.set_call_activity(state="speaking", activity="Speaking…", tool="tree_inbox", user_text=last_user, reply_text=final_reply)
        _AGORA_INFLIGHT["active"] = False
        if wants_stream:
            async def _muse_sse():
                yield f"data: {json.dumps({'id': cid, 'object': 'chat.completion.chunk', 'created': created, 'model': 'xod-muse', 'choices': [{'index': 0, 'delta': {'role': 'assistant', 'content': final_reply}, 'finish_reason': None}]})}\n\n"
                yield f"data: {json.dumps({'id': cid, 'object': 'chat.completion.chunk', 'created': created, 'model': 'xod-muse', 'choices': [{'index': 0, 'delta': {}, 'finish_reason': 'stop'}]})}\n\n"
                yield "data: [DONE]\n\n"
            return StreamingResponse(_muse_sse(), media_type="text/event-stream")
        return JSONResponse({
            "id": cid,
            "object": "chat.completion",
            "created": created,
            "model": "xod-muse",
            "choices": [{"index": 0, "message": {"role": "assistant", "content": final_reply}, "finish_reason": "stop"}],
        })

    agora_voice.set_call_activity(state="thinking", activity="Thinking…", tool="", user_text=last_user, reply_text="")
    turn_msgs = user_msgs[-14:]

    # Keep the whole live phone call in one clean phone session with spoken=True so
    # researcher uses fast spoken routing + concise natural answers while retaining all tools.
    call_sid = agora_voice.get_call_session_id() or None
    resp = await chat_endpoint(
        ChatRequest(
            messages=turn_msgs,
            session_id=call_sid,
            voice=True,
            source="phone",
        )
    )

    async def _iter_reply_pieces():
        err_text = ""
        raw_acc: List[str] = []
        spoken_filter = _SpokenChunkFilter()
        async for chunk in resp.body_iterator:
            text_chunk = chunk.decode("utf-8", errors="ignore") if isinstance(chunk, (bytes, bytearray)) else str(chunk)
            for line in text_chunk.splitlines():
                if not line.startswith("data:"):
                    continue
                raw = line[5:].strip()
                if not raw or raw == "[DONE]":
                    continue
                try:
                    ev = json.loads(raw)
                except Exception:
                    continue
                ev_type = ev.get("type")
                if ev_type == "session_info" and ev.get("session_id"):
                    agora_voice.set_call_session_id(str(ev["session_id"]))
                elif ev_type in ("tool_call", "tool_start", "subagent_tool_call", "status"):
                    tname = str(ev.get("tool") or ev.get("name") or "").strip()
                    label = _friendly_tool_activity(tname, str(ev.get("content") or ev.get("status") or ""))
                    agora_voice.set_call_activity(state="working", activity=label[:120], tool=tname)
                elif ev_type == "error" and ev.get("content"):
                    err_text = str(ev["content"]).strip()
                    logger.warning("Agora Custom LLM chat error: %s", err_text[:200])
                elif ev_type in ("content", "token", "answer") and ev.get("content"):
                    piece = spoken_filter.feed(str(ev["content"]))
                    if piece:
                        raw_acc.append(piece)
        tail = spoken_filter.flush()
        if tail:
            raw_acc.append(tail)

        raw_reply = "".join(raw_acc).strip()
        if not raw_reply:
            final_reply = (
                "My language model hit a snag on the Mac right now — check the model setting in Xod."
                if err_text
                else "Done."
            )
        else:
            agora_voice.set_call_activity(state="thinking", activity="Trimming reply…", tool="", reply_text=raw_reply)
            final_reply = await _screen_spoken_reply(last_user, raw_reply)

        agora_voice.set_call_activity(state="speaking", activity="Answering…", tool="", reply_text=final_reply)
        yield final_reply
        logger.info("Agora Custom LLM reply complete: raw=%d spoken=%d", len(raw_reply), len(final_reply))
        agora_voice.set_call_activity(state="live", activity="Listening…", tool="", reply_text=final_reply or None)
        if _AGORA_INFLIGHT.get("key") == norm_key:
            _AGORA_INFLIGHT["active"] = False

    if not want_stream:
        chunks = [piece async for piece in _iter_reply_pieces()]
        full = "".join(chunks)
        return JSONResponse({
            "id": cid,
            "object": "chat.completion",
            "created": created,
            "model": "xod-full-tools",
            "choices": [{
                "index": 0,
                "message": {"role": "assistant", "content": full},
                "finish_reason": "stop",
            }],
        })

    async def _sse_stream():
        first = True
        async for piece in _iter_reply_pieces():
            delta = {"role": "assistant", "content": piece} if first else {"content": piece}
            first = False
            frame = {
                "id": cid,
                "object": "chat.completion.chunk",
                "created": created,
                "model": "xod-full-tools",
                "choices": [{"index": 0, "delta": delta, "finish_reason": None}],
            }
            yield f"data: {json.dumps(frame)}\n\n"
        end_frame = {
            "id": cid,
            "object": "chat.completion.chunk",
            "created": created,
            "model": "xod-full-tools",
            "choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}],
        }
        yield f"data: {json.dumps(end_frame)}\n\n"
        yield "data: [DONE]\n\n"

    return StreamingResponse(
        _sse_stream(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )


VOICE_LOG_EVENTS = {"mic_open_ok", "mic_open_fail", "wake_start", "wake_stop", "wake_detected", "wake_blocked"}


@app.post("/api/voice/log")
async def voice_log_endpoint(request: Request):
    """The voice UI reports its own lifecycle here (AGE-98): mic open results
    and wake listener start, stop, block and detect. A wake listener that
    never started used to leave no evidence anywhere; now event_log.jsonl
    shows exactly which of these happened after every launch. Allowlisted
    event names only, small payloads only."""
    try:
        body = await request.json()
    except Exception:
        return {"ok": False, "error": "bad json"}
    event = str((body or {}).get("event") or "")
    if event not in VOICE_LOG_EVENTS:
        return {"ok": False, "error": "unknown voice event"}
    payload = (body or {}).get("payload")
    if not isinstance(payload, dict):
        payload = {}
    payload = {str(k)[:40]: (str(v)[:200] if isinstance(v, str) else v) for k, v in list(payload.items())[:8]}
    from app.services import event_log
    event_log.emit("voice." + event, actor="voice-ui", payload=payload)
    return {"ok": True}

@app.post("/api/voice/command")
async def voice_command_endpoint(req: VoiceCommandRequest):
    """Executes spoken computer command with sub-400ms regex routing and trace capture."""
    return await voice_engine.process_voice_command(query=req.query, speak_back=bool(req.speak_back), safe_only=bool(req.safe_only))

@app.post("/api/voice/tts")
async def voice_tts_endpoint(req: VoiceTTSRequest):
    """Speaks text using macOS native speech synthesizer without blocking."""
    success = await voice_engine.speak_native(text=req.text, voice=req.voice)
    return {"success": success, "text": req.text}


# ---- Spoken replies (services/speech.py): the reply as audio, a sentence or so at a time

@app.get("/api/speech")
async def speech_status():
    from app.services import speech
    return await speech.status()


@app.post("/api/speech/say")
async def speech_say(req: SpeechRequest):
    from fastapi.responses import Response
    from app.services import speech
    try:
        audio = await speech.synthesize(req.text, voice=req.voice, rate=req.rate)
    except Exception as e:
        return JSONResponse({"success": False, "error": str(e)}, status_code=500)
    if not audio:
        return Response(status_code=204)
    return Response(content=audio, media_type="audio/wav", headers={"Cache-Control": "no-store"})


class SpeechLines(BaseModel):
    texts: List[str]


@app.post("/api/speech/prepare")
async def speech_prepare(req: SpeechLines):
    from app.services import speech
    return {"preparing": speech.prepare_lines(req.texts)}


@app.post("/api/speech/settings")
async def speech_settings(req: SpeechSettings):
    from app.services import speech
    try:
        return {"success": True, "settings": await speech.save_settings(req.mode, req.voice, req.rate, req.wake)}
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))


@app.post("/api/speech/open-voice-settings")
async def speech_open_voice_settings():
    """Opens System Settings at Spoken Content, where Premium voices are downloaded."""
    from app.services import speech
    return {"success": await speech.open_voice_settings()}

@app.get("/api/lab/stats")
async def lab_stats_endpoint():
    """Returns Model Lab telemetry: clusters, trace counts, readiness for on-device distillation."""
    return get_lab_stats()

@app.post("/api/lab/export")
async def lab_export_endpoint(req: LabExportRequest):
    """Exports trace dataset in chat JSONL format for MLX LoRA distillation."""
    return export_training_data(specialist=req.specialist or "intent_router")

@app.post("/api/lab/feedback")
async def lab_feedback_endpoint(req: TraceFeedbackRequest):
    """Marks trace as high quality (+1) or low quality (-1)."""
    ok = set_feedback(trace_id=req.trace_id, value=req.value)
    return {"success": ok, "trace_id": req.trace_id, "value": req.value}

from app.services.finetuning import finetuning_service

class StartTrainingRequest(BaseModel):
    specialist: Optional[str] = "browser_navigator"
    base_model: Optional[str] = None   # None: the specialist's recommended student
    iters: Optional[int] = None        # None: sized to the dataset
    batch_size: Optional[int] = 1
    learning_rate: Optional[float] = 1e-4


class SpecialistToggleRequest(BaseModel):
    enabled: bool


class GroupFeedbackRequest(BaseModel):
    group_id: str
    value: int


@app.post("/api/lab/train")
async def lab_train_start_endpoint(req: StartTrainingRequest):
    """Builds the dataset from good examples and starts on-device MLX LoRA training."""
    return await finetuning_service.start_training_job(
        specialist=req.specialist or "browser_navigator",
        base_model=req.base_model,
        iters=req.iters,
        batch_size=req.batch_size or 1,
        learning_rate=req.learning_rate or 1e-4,
    )


@app.get("/api/lab/jobs")
async def lab_jobs_list_endpoint():
    """All training runs (survives restarts), newest first."""
    return {"jobs": finetuning_service.list_jobs()}


@app.get("/api/lab/jobs/{job_id}")
async def lab_job_status_endpoint(job_id: str):
    """Live loss curve, logs, and test results of a training run."""
    return finetuning_service.get_job_status(job_id=job_id)


@app.post("/api/lab/jobs/{job_id}/cancel")
async def lab_job_cancel_endpoint(job_id: str):
    return await finetuning_service.cancel(job_id)


@app.post("/api/lab/jobs/{job_id}/evaluate")
async def lab_job_evaluate_endpoint(job_id: str):
    """Re-runs the held-out test for a trained student."""
    return await finetuning_service.evaluate(job_id)


@app.get("/api/lab/specialists")
async def lab_specialists_endpoint():
    """Mini models Xod can learn from its own work: data collected, readiness, test results, live status."""
    from app.services import specialists, dataset_recorder, turn_quality
    from app.services.finetuning import STUDENT_CHOICES
    return {
        "specialists": specialists.overview(),
        "tasks": dataset_recorder.task_stats(),
        "turns": turn_quality.stats(),      # how chat turns went: corrections, thanks, self-checks (labels the examples)
        "student_choices": STUDENT_CHOICES,
        "promote_rules": {"min_valid_json": specialists.PROMOTE_MIN_VALID_JSON,
                          "min_action_match": specialists.PROMOTE_MIN_ACTION_MATCH},
    }


@app.post("/api/lab/specialists/{name}/learn-from-mistakes")
async def lab_learn_from_mistakes_endpoint(name: str):
    """Preference-trains the current student on corrected failures and its own mistakes (DPO)."""
    return await finetuning_service.start_preference_job(name)


@app.post("/api/lab/specialists/{name}/enabled")
async def lab_specialist_toggle_endpoint(name: str, req: SpecialistToggleRequest):
    """Switches a tested specialist on (it takes over that task's fast steps) or off."""
    from app.services import specialists
    return await specialists.set_enabled(name, req.enabled)


@app.post("/api/lab/feedback/group")
async def lab_group_feedback_endpoint(req: GroupFeedbackRequest):
    """Thumbs up/down on a whole run (e.g. a browser task) labels all of its examples."""
    from app.services import dataset_recorder
    return {"success": True, "labelled": dataset_recorder.label_group(req.group_id, req.value, "user feedback")}


@app.on_event("startup")
async def _restart_enabled_specialists():
    from app.services import specialists, run_mode
    if run_mode.skip("specialists"):
        return
    asyncio.create_task(specialists.start_enabled_servers())


# ==============================================================
# LOCAL MEDIA STUDIO (On-Device Image & Video Editor)
# ==============================================================
from app.services.media_studio import local_media_service

class ImageGenerateRequest(BaseModel):
    prompt: str
    style: Optional[str] = "photorealistic"
    width: Optional[int] = 512
    height: Optional[int] = 512
    seed: Optional[int] = None
    model: Optional[str] = None
    loras: Optional[List[Dict[str, Any]]] = None
    negative_prompt: Optional[str] = None

@app.post("/api/media/image/generate")
async def media_image_generate_endpoint(req: ImageGenerateRequest):
    """Generates an image on this Mac (memory-managed media worker)."""
    return await local_media_service.generate_ai_image(
        prompt=req.prompt,
        style=req.style or "photorealistic",
        width=req.width or 512,
        height=req.height or 512,
        seed=req.seed,
        model=req.model,
        loras=req.loras,
        negative_prompt=req.negative_prompt,
    )


@app.get("/api/media/engine")
async def media_engine_status():
    """Installed image/video models and LoRAs (usable or not, and why), plus live memory state."""
    from app.services.media_runtime import list_models, list_loras, media_runtime
    from app.services.memory_broker import memory_broker
    from app.services.media_model_manager import media_model_manager
    cfg = media_model_manager.config
    from app.services import media_packages
    return {"models": list_models(), "loras": list_loras(), "runtime": media_runtime.status(),
            "libraries": media_packages.status(),
            "memory": memory_broker.status(),
            "active": {"image": cfg.get("active_image_model", ""), "video": cfg.get("active_video_model", "")}}


@app.post("/api/media/libraries/install")
async def media_libraries_install():
    """Starts the one-time download of Media Studio's libraries (the Mac app ships without them)."""
    from app.services import media_packages
    return media_packages.start_install()


@app.post("/api/media/engine/release")
async def media_engine_release():
    """Stops the media worker now, giving its memory back (the chat model returns on its next use)."""
    from app.services.media_runtime import media_runtime
    from app.services.memory_broker import memory_broker
    stopped = await media_runtime.release(full=True)
    await memory_broker.ensure_teacher()
    return {"success": True, "stopped": stopped}

class ImageEditRequest(BaseModel):
    image_path: str
    operations: List[Dict[str, Any]]
    output_format: Optional[str] = "png"

class ImageCreateRequest(BaseModel):
    title: str
    subtitle: Optional[str] = ""
    theme: Optional[str] = "dark_cyber"
    width: Optional[int] = 1200
    height: Optional[int] = 675

class VideoTrimRequest(BaseModel):
    video_path: str
    start_sec: float
    duration_sec: float
    output_format: Optional[str] = "mp4"

class VideoGifRequest(BaseModel):
    video_path: str
    start_sec: Optional[float] = 0.0
    duration_sec: Optional[float] = 5.0
    fps: Optional[int] = 12
    scale_width: Optional[int] = 480

class VideoOverlayRequest(BaseModel):
    video_path: str
    text: str
    position: Optional[str] = "bottom"
    font_size: Optional[int] = 32

@app.post("/api/media/image/edit")
async def media_image_edit_endpoint(req: ImageEditRequest):
    """Edits, crops, adjusts, filters, or watermarks an image on-device."""
    return local_media_service.edit_image(
        image_path=req.image_path,
        operations=req.operations,
        output_format=req.output_format
    )

@app.post("/api/media/image/create")
async def media_image_create_endpoint(req: ImageCreateRequest):
    """Generates high-res branded graphics on-device."""
    return local_media_service.create_image_from_template(
        title=req.title,
        subtitle=req.subtitle or "",
        theme=req.theme or "dark_cyber",
        width=req.width or 1200,
        height=req.height or 675
    )

@app.post("/api/media/video/trim")
async def media_video_trim_endpoint(req: VideoTrimRequest):
    """Trims a video segment on-device using local Apple Silicon ffmpeg."""
    return await local_media_service.trim_video(
        video_path=req.video_path,
        start_sec=req.start_sec,
        duration_sec=req.duration_sec,
        output_format=req.output_format or "mp4"
    )

@app.post("/api/media/video/gif")
async def media_video_gif_endpoint(req: VideoGifRequest):
    """Converts a video segment into an animated GIF on-device."""
    return await local_media_service.convert_to_gif(
        video_path=req.video_path,
        start_sec=req.start_sec or 0.0,
        duration_sec=req.duration_sec or 5.0,
        fps=req.fps or 12,
        scale_width=req.scale_width or 480
    )

@app.post("/api/media/video/overlay")
async def media_video_overlay_endpoint(req: VideoOverlayRequest):
    """Adds styled text overlay / lower thirds to a video on-device."""
    return await local_media_service.add_text_overlay(
        video_path=req.video_path,
        text=req.text,
        position=req.position or "bottom",
        font_size=req.font_size or 32
    )

@app.get("/api/media/list")
async def media_list_endpoint():
    """Lists all on-device generated and edited media artifacts."""
    return {"media": local_media_service.list_created_media()}

class VideoSpliceRequest(BaseModel):
    video_paths: List[str]
    transition: Optional[str] = None
    output_format: Optional[str] = "mp4"

class VideoExtractFrameRequest(BaseModel):
    video_path: str
    frame_type: Optional[str] = "first"  # "first" | "last" | "timestamp"
    timestamp_sec: Optional[float] = None
    output_format: Optional[str] = "png"

class VideoFromFrameRequest(BaseModel):
    image_path: str
    duration_sec: Optional[float] = 3.0
    fps: Optional[int] = 30
    motion: Optional[str] = "zoom_in"
    audio_path: Optional[str] = None
    output_format: Optional[str] = "mp4"

@app.post("/api/media/video/splice")
async def media_video_splice_endpoint(req: VideoSpliceRequest):
    """Splices multiple local video clips together on-device."""
    return await local_media_service.splice_videos(
        video_paths=req.video_paths,
        transition=req.transition,
        output_format=req.output_format or "mp4"
    )

@app.post("/api/media/video/extract_frame")
async def media_video_extract_frame_endpoint(req: VideoExtractFrameRequest):
    """Extracts first, last, or specific timestamp frame from a video on-device."""
    return await local_media_service.extract_frame(
        video_path=req.video_path,
        frame_type=req.frame_type or "first",
        timestamp_sec=req.timestamp_sec,
        output_format=req.output_format or "png"
    )

@app.post("/api/media/video/from_frame")
async def media_video_from_frame_endpoint(req: VideoFromFrameRequest):
    """Creates a motion video from an extracted frame or image on-device."""
    return await local_media_service.create_video_from_frame(
        image_path=req.image_path,
        duration_sec=req.duration_sec or 3.0,
        fps=req.fps or 30,
        motion=req.motion or "zoom_in",
        audio_path=req.audio_path,
        output_format=req.output_format or "mp4"
    )


class VideoGenerateRequest(BaseModel):
    prompt: str
    duration_sec: Optional[float] = 2.0
    fps: Optional[int] = 24
    motion: Optional[str] = None
    style: Optional[str] = "photorealistic"
    model: Optional[str] = None
    loras: Optional[List[Dict[str, Any]]] = None
    seed: Optional[int] = None
    negative_prompt: Optional[str] = None

@app.post("/api/media/video/generate")
async def media_video_generate_endpoint(req: VideoGenerateRequest):
    """Synthesizes an AI motion video directly from a descriptive text prompt on-device."""
    return await local_media_service.generate_ai_video(
        prompt=req.prompt,
        duration_sec=req.duration_sec or 2.0,
        fps=req.fps or 24,
        motion=req.motion,
        style=req.style or "photorealistic",
        model=req.model,
        loras=req.loras,
        seed=req.seed,
        negative_prompt=req.negative_prompt,
    )


class MediaModelActionRequest(BaseModel):
    model_id: str
    model_type: Optional[str] = "image"

class MediaModelRevealRequest(BaseModel):
    model_id: str


# -------------------------------------------------------------
# ON-DEVICE MEDIA MODEL STUDIO & DISCOVERY ENDPOINTS
# -------------------------------------------------------------
@app.get("/api/media/models/status")
async def media_models_status_endpoint():
    """Returns active models, downloaded on-device models inventory, and hardware acceleration status."""
    return media_model_manager.get_status()

@app.get("/api/media/models/curated")
async def media_models_curated_endpoint():
    """Returns curated image and video models optimized for Apple Silicon."""
    return {"models": media_model_manager.list_curated_models()}

@app.get("/api/media/models/search")
async def media_models_search_endpoint(q: str = "", type: Optional[str] = None, limit: int = 15):
    """Queries Hugging Face Hub live for text-to-image or text-to-video models."""
    return {"models": media_model_manager.search_huggingface_models(query=q, model_type=type, limit=limit)}

@app.post("/api/media/models/activate")
async def media_models_activate_endpoint(req: MediaModelActionRequest):
    """Sets a model as active default for image or video generation."""
    return media_model_manager.set_active_model(model_id=req.model_id, model_type=req.model_type or "image")

@app.post("/api/media/models/download")
async def media_models_download_endpoint(req: MediaModelActionRequest):
    """Starts 1-click background download of a model to the local device."""
    return media_model_manager.start_download_job(model_id=req.model_id, model_type=req.model_type or "image")

@app.get("/api/media/models/download/{job_id}")
async def media_models_download_status_endpoint(job_id: str):
    """Checks the status of an ongoing model download."""
    return media_model_manager.get_download_status(job_id)

@app.delete("/api/media/models/{model_id:path}")
async def media_models_delete_endpoint(model_id: str):
    """Deletes a local model folder from disk to reclaim storage."""
    return media_model_manager.delete_model(model_id)

@app.post("/api/media/models/reveal")
async def media_models_reveal_endpoint(req: MediaModelRevealRequest):
    """Reveals the model directory directly in macOS Finder."""
    return media_model_manager.reveal_in_finder(req.model_id)

class MediaHfTokenRequest(BaseModel):
    token: str

@app.post("/api/media/models/token")
async def media_models_token_endpoint(req: MediaHfTokenRequest):
    """Saves and validates Hugging Face user access token."""
    return media_model_manager.set_hf_token(req.token)

@app.get("/api/media/models/token/test")
async def media_models_token_test_endpoint():
    """Validates the currently configured Hugging Face user token."""
    return media_model_manager.test_hf_token()


# =====================================================================
# PERSISTENT LONG-TERM MEMORY (SQLite Vector Vault) ENDPOINTS
# =====================================================================

class MemorySearchRequest(BaseModel):
    query: str
    category: Optional[str] = None
    limit: Optional[int] = 10

class MemoryStoreRequest(BaseModel):
    title: str
    content: str
    category: Optional[str] = "general"
    tags: Optional[List[str]] = None
    importance: Optional[int] = 3
    source_session_id: Optional[str] = None

class MemoryIndexWorkspaceRequest(BaseModel):
    workspace_dir: Optional[str] = None

@app.get("/api/memory/list")
async def memory_list_endpoint(category: Optional[str] = None, limit: int = 50):
    """Lists memories from persistent vector vault."""
    return memory_service.list_memories(category=category, limit=limit)

@app.post("/api/memory/search")
async def memory_search_endpoint(req: MemorySearchRequest):
    """Performs hybrid vector cosine + FTS5 semantic search."""
    results = await memory_service.search_memories_async(
        query=req.query,
        category=req.category,
        limit=req.limit or 10
    )
    return {"query": req.query, "count": len(results), "results": results}

@app.post("/api/memory/store")
async def memory_store_endpoint(req: MemoryStoreRequest):
    """Stores a new permanent memory with dense vector embedding."""
    mem = await memory_service.store_memory_async(
        title=req.title,
        content=req.content,
        category=req.category or "general",
        tags=req.tags,
        importance=req.importance or 3,
        source_session_id=req.source_session_id
    )
    return mem

@app.delete("/api/memory/{memory_id}")
async def memory_delete_endpoint(memory_id: str):
    """Permanently deletes a memory by ID."""
    success = memory_service.delete_memory(memory_id)
    return {"success": success, "id": memory_id}

@app.get("/api/memory/stats")
async def memory_stats_endpoint():
    """Returns memory vault capacity, embedding model, and category distribution."""
    return memory_service.get_stats()

@app.post("/api/memory/index-workspace")
async def memory_index_workspace_endpoint(req: Optional[MemoryIndexWorkspaceRequest] = None):
    """Scans and indexes workspace repository into persistent memory vault."""
    ws_path = req.workspace_dir if req else None
    res = await memory_service.auto_index_workspace(workspace_path=ws_path)
    return {"status": "indexed", "count": res.get("indexed_memories", 0), "result": res}










# ---------------------------------------------------------------------------------------------
# Previews of apps the builder makes (services/previews.py). The pages are untrusted code, served
# sandboxed under a per-start secret path; the API below is for Xod's own UI.

@app.get("/preview/{token}/{rid}/{path:path}")
async def preview_file(token: str, rid: str, path: str = ""):
    from fastapi.responses import Response
    from app.services import previews
    if token != previews.TOKEN:
        raise HTTPException(status_code=404, detail="This preview link has expired. Open the preview again.")
    p = previews.lib_file(path) if rid == "__lib" else previews.resolve(rid, path)
    if not p:   # with the preview headers, so the page's console says "404" rather than a CORS error
        return Response(content=b"Not found", status_code=404, media_type="text/plain", headers=dict(previews.PREVIEW_HEADERS))
    body = p.read_bytes()
    if p.suffix.lower() in (".html", ".htm") and rid != "__lib":
        body = previews.inject(body.decode("utf-8", errors="replace"), rid).encode()
    return Response(content=body, media_type=previews.content_type(p), headers=dict(previews.PREVIEW_HEADERS))


@app.get("/api/preview/apps")
async def preview_apps(folder: Optional[str] = None):
    from app.services import previews
    return {"apps": previews.find_apps(folder)}


@app.get("/api/preview/files")
async def preview_files(root: str):
    from app.services import previews
    r = previews.root_of(root)
    if not r:
        raise HTTPException(status_code=404, detail="Unknown preview")
    return {"root": root, "path": str(r), "files": [f for f in previews.list_files(root) if f["path"] != previews.APP_MARK]}


@app.get("/api/preview/file")
async def preview_file_text(root: str, path: str):
    from app.services import previews
    p = previews.resolve(root, path)
    if not p or p.suffix.lower() not in previews.TEXT_EXT:
        raise HTTPException(status_code=404, detail="Not found")
    return {"path": path, "text": p.read_text(errors="replace")[:400000]}


class PreviewFileSaveRequest(BaseModel):
    root: str
    path: str
    text: str


@app.post("/api/preview/file")
async def preview_file_save(req: PreviewFileSaveRequest):
    """Save an edited text file inside a registered preview project folder."""
    from app.services import previews
    p = previews.resolve(req.root, req.path)
    if not p or p.suffix.lower() not in previews.TEXT_EXT:
        raise HTTPException(status_code=404, detail="Not found")
    if len(req.text) > 500000:
        raise HTTPException(status_code=413, detail="File too large")
    p.write_text(req.text, encoding="utf-8")
    return {"ok": True, "path": req.path, "bytes": p.stat().st_size}


class PreviewStorageRequest(BaseModel):
    root: str
    data: Dict[str, Any]


@app.post("/api/preview/storage")
async def preview_storage(req: PreviewStorageRequest):
    """What a preview saved in localStorage (its high scores, settings), kept in the app's folder."""
    from app.services import previews
    return {"ok": previews.save_storage(req.root, req.data)}


class PreviewLaunchRequest(BaseModel):
    url: str


@app.post("/api/preview/launch")
async def preview_launch(req: PreviewLaunchRequest):
    """Opens a built app in the default browser (when the page couldn't open a tab itself)."""
    import subprocess as _sp
    from app.services import previews
    if not req.url.startswith(previews.PREFIX):
        raise HTTPException(status_code=400, detail="Not a preview")
    base = previews.SERVER_BASE or "http://127.0.0.1:8000"
    if sys.platform == "win32":
        import webbrowser
        return {"ok": webbrowser.open(base + req.url)}
    _sp.Popen(["open", base + req.url], stdout=_sp.DEVNULL, stderr=_sp.DEVNULL)
    return {"ok": True}


class PreviewCheckRequest(BaseModel):
    url: str


@app.post("/api/preview/check")
async def preview_check(req: PreviewCheckRequest):
    from app.services import previews
    if not req.url.startswith(previews.PREFIX):
        raise HTTPException(status_code=400, detail="Not a preview")
    return await previews.check(req.url)


# ---------------------------------------------------------------------------------------------
# Xod's inner life (services/soul.py): mood, bond, growth, what it learned, and its journal.

@app.get("/api/soul")
async def soul_state():
    from app.services import soul
    return await asyncio.to_thread(soul.public)


class SoulEvent(BaseModel):
    kind: str
    detail: str = ""


@app.post("/api/soul/event")
async def soul_event(req: SoulEvent):
    """From the page: petting, talking, and reactions to its journal."""
    from app.services import soul
    # Treats spend stardust it earned on the server; play and wishes are capped per day there too.
    if req.kind not in ("pet", "spoke", "liked", "dismissed", "treat", "play", "wish"):
        raise HTTPException(status_code=400, detail="Unknown event")
    return soul.event(req.kind, req.detail[:40])


@app.post("/api/soul/presence")
async def soul_presence():
    from app.services import soul
    soul.presence()
    return {"ok": True}


@app.post("/api/soul/settings")
async def soul_settings(request: Request):
    from app.services import soul
    return soul.settings(await request.json())


class SoulForget(BaseModel):
    what: str
    value: str = ""


@app.post("/api/soul/forget")
async def soul_forget(req: SoulForget):
    from app.services import soul
    if req.what not in ("interest", "name", "style", "journal", "everything"):
        raise HTTPException(status_code=400, detail="Unknown")
    return soul.forget(req.what, req.value)


class SoulReaction(BaseModel):
    reaction: str


@app.post("/api/soul/journal/{entry_id}")
async def soul_react(entry_id: str, req: SoulReaction):
    from app.services import soul
    if req.reaction not in ("liked", "dismissed", "seen", "seen-all"):
        raise HTTPException(status_code=400, detail="Unknown reaction")
    return soul.react(entry_id, req.reaction)


@app.post("/api/soul/muse")
async def soul_muse(request: Request):
    """'What are you thinking about?': it takes a moment for itself now instead of waiting until you're away."""
    from app.services import soul, activity
    body = {}
    try:
        body = await request.json()
    except Exception:
        pass
    activity.origin.set("xod (on its own)")
    entry = await soul.muse(body.get("activity") if body.get("activity") in soul.ACTIVITIES else None, asked=True)
    return {"entry": entry, "state": soul.public()}


# ---------------------------------------------------------------------------------------------
# Job hunting (services/job_hunt.py, agent/jobs.py): results, your job profile, applying.

from app.agent.jobs import PROFILE_FIELDS  # noqa: E402


@app.get("/api/jobs/last")
async def jobs_last():
    from app.services import job_hunt
    view = job_hunt.last() or {"jobs": []}
    # The underlying candidate pool is only for revising filters in the same chat.
    return {k:v for k,v in view.items() if k not in ("all_jobs","filters","initial_notes")}


@app.get("/api/jobs/profile")
async def jobs_profile():
    """Your details for job applications (on this Mac only; the form shows them back to you)."""
    from app.services.browser_sandbox import PROFILE_PATH
    from app.agent.jobs import profile_status
    try:
        data = json.loads(Path(PROFILE_PATH).read_text())
    except Exception:
        data = {}
    return {"profile": {k: data.get(k, "") for k in PROFILE_FIELDS}, "status": profile_status()}


@app.post("/api/jobs/profile")
async def jobs_profile_save(request: Request):
    from app.agent.jobs import profile_status, save_profile
    save_profile(await request.json())
    return {"ok": True, "status": profile_status()}


@app.get("/api/jobs/resumes")
async def jobs_resumes():
    """Résumé / CV files on this computer and in the Google Drive for desktop folder, so you can pick yours."""
    from app.services import job_autofill
    return {"files": await asyncio.to_thread(job_autofill.local_files)}


class JobsAutofillRequest(BaseModel):
    current: Dict[str, Any] = {}            # what's in the form now (only empty boxes are filled)
    pick: Optional[Dict[str, Any]] = None   # a résumé the person picked from "choices"
    save: bool = False                      # "Do it all": save it too


@app.post("/api/jobs/profile/autofill")
async def jobs_profile_autofill(req: JobsAutofillRequest):
    """Fills your job profile from your résumé (this computer, or Google Drive when connected) and what Xod knows about you."""
    from app.services import job_autofill
    from app.services.browser_sandbox import load_user_profile
    from app.agent.jobs import profile_status, save_profile
    current = {**load_user_profile(), **{k: v for k, v in (req.current or {}).items() if isinstance(v, str) and v.strip()}}
    r = await job_autofill.autofill(current, files=[req.pick] if req.pick else None)
    if req.save and r["fields"]:
        save_profile({**{k: v for k, v in (req.current or {}).items() if isinstance(v, str)}, **r["fields"]})
    return {**r, "status": profile_status()}


class JobsApplyRequest(BaseModel):
    ids: List[str]


@app.post("/api/jobs/apply")
async def jobs_apply(req: JobsApplyRequest):
    """Starts application tasks for jobs from the last search. Each stops for your OK before submitting."""
    from app.services import job_hunt
    from app.agent import jobs as job_lane
    if len(req.ids) > 10:
        return {"ok": False, "error": "Choose up to 10 jobs at a time."}
    view, chosen = job_hunt.card_selection(req.ids)
    if not chosen:
        return {"ok": False, "error": "This job selection changed. Choose the jobs again from the latest results in this chat."}
    status = job_lane.profile_status()
    if not status["ready"]:
        job_hunt.set_pending(view, req.ids)
        return {"ok": False, "needs_profile": True, "missing": status["missing"]}
    job_hunt.set_pending(view, [])
    return {"ok": True, "tasks": await job_lane.apply(chosen)}


# ---------------------------------------------------------------------------
# Live System Resource Monitor & Xod Task Manager APIs
# ---------------------------------------------------------------------------
_PROTECTED_PROCESS_NAMES = frozenset({
    "kernel_task", "launchd", "windowserver", "loginwindow", "systemuiserver",
    "coreaudiod", "bluetoothd", "mds", "mds_stores", "opendirectoryd",
})


def _sample_system_resources(sort_by: str = "cpu", limit: int = 12) -> Dict[str, Any]:
    import psutil
    import subprocess

    vm = psutil.virtual_memory()
    cpu_pct = round(psutil.cpu_percent(interval=0.12), 1)
    cores = psutil.cpu_count(logical=True) or 1
    try:
        load1, load5, load15 = os.getloadavg()
        load_avg = [round(load1, 2), round(load5, 2), round(load15, 2)]
    except Exception:
        load_avg = []

    my_pid = os.getpid()
    procs: List[Dict[str, Any]] = []
    try:
        sort_flag = "-m" if sort_by == "ram" else "-r"
        out = subprocess.check_output(
            ["ps", "-A", sort_flag, "-o", "pid=,%cpu=,rss=,comm="],
            text=True,
            timeout=2.0,
        )
        for line in out.splitlines():
            parts = line.strip().split(None, 3)
            if len(parts) < 4:
                continue
            try:
                pid = int(parts[0])
                pcpu = float(parts[1])
                rss_kb = int(parts[2])
            except ValueError:
                continue
            comm_raw = parts[3].strip()
            name = os.path.basename(comm_raw) or comm_raw
            low = name.lower()
            ram_mb = round(rss_kb / 1024.0, 1)
            if pid <= 1:
                continue
            if any(k in low for k in ("underkeel", "ollama", "llama", "mlx", "lm studio", "lms")):
                cat = "ai"
            elif pid == my_pid or "xod" in comm_raw.lower():
                cat = "xod"
            else:
                cat = "app"
            protected = (pid == my_pid) or (low in _PROTECTED_PROCESS_NAMES)
            procs.append({
                "pid": pid,
                "name": name,
                "cpu_percent": round(pcpu, 1),
                "ram_mb": ram_mb,
                "ram_gb": round(ram_mb / 1024.0, 2),
                "category": cat,
                "can_stop": not protected,
            })
            if len(procs) >= limit:
                break
    except Exception as e:
        logger.debug(f"ps sample failed: {e}")

    return {
        "cpu_percent": cpu_pct,
        "cpu_cores": cores,
        "load_avg": load_avg,
        "ram_used_gb": round((vm.total - vm.available) / (1024 ** 3), 1),
        "ram_total_gb": round(vm.total / (1024 ** 3), 1),
        "ram_percent": round(vm.percent, 1),
        "processes": procs,
    }


@app.get("/api/system/resources")
async def get_system_resources(sort: str = "cpu"):
    """Live CPU, RAM, active local AI engines, and top processes for Xod's Task Manager."""
    sort_by = "ram" if sort == "ram" else "cpu"
    sys_task = asyncio.to_thread(_sample_system_resources, sort_by, 14)

    async def _probe_engines() -> List[Dict[str, Any]]:
        engines: List[Dict[str, Any]] = []
        async with await asyncio.to_thread(httpx.AsyncClient, timeout=1.2) as client:
            # 1. Underkeel
            try:
                uk_root = llm_service.get_underkeel_native_base()
                r = await client.get(f"{uk_root}/api/status")
                if r.status_code == 200:
                    st = r.json()
                    if st.get("engine") == "underkeel":
                        engines.append({
                            "id": "underkeel",
                            "name": "Underkeel",
                            "online": True,
                            "loaded_model": st.get("loaded_model"),
                            "busy": bool(st.get("busy")),
                            "execution_path": st.get("execution_path") or None,
                            "size_gb": round((st.get("weight_bytes") or 0) / (1024 ** 3), 1) or None,
                            "tok_s": round(st.get("last_tok_s") or 0, 1) or None,
                            "can_eject": bool(st.get("loaded_model")),
                        })
            except Exception:
                pass
            # 2. Ollama
            try:
                r = await client.get("http://127.0.0.1:11434/api/ps")
                if r.status_code == 200:
                    loaded = r.json().get("models") or []
                    if loaded:
                        for m in loaded:
                            sz = round((m.get("size_vram") or m.get("size") or 0) / (1024 ** 3), 1) or None
                            engines.append({
                                "id": "ollama",
                                "name": "Ollama",
                                "online": True,
                                "loaded_model": m.get("name") or m.get("model"),
                                "busy": False,
                                "execution_path": "ollama",
                                "size_gb": sz,
                                "tok_s": None,
                                "can_eject": True,
                            })
                    else:
                        engines.append({
                            "id": "ollama",
                            "name": "Ollama",
                            "online": True,
                            "loaded_model": None,
                            "busy": False,
                            "execution_path": None,
                            "size_gb": None,
                            "tok_s": None,
                            "can_eject": False,
                        })
            except Exception:
                pass
            # 3. LM Studio
            try:
                r = await client.get("http://127.0.0.1:1234/api/v1/models")
                if r.status_code == 200:
                    data = r.json()
                    loaded = [m for m in (data.get("models") or []) if m.get("loaded_instances")]
                    if loaded:
                        for m in loaded:
                            engines.append({
                                "id": "lm_studio",
                                "name": "LM Studio",
                                "online": True,
                                "loaded_model": m.get("key") or m.get("display_name"),
                                "busy": False,
                                "execution_path": "lm_studio",
                                "size_gb": round((m.get("size_bytes") or 0) / (1024 ** 3), 1) or None,
                                "tok_s": None,
                                "can_eject": False,
                            })
            except Exception:
                pass
        return engines

    sys_info, ai_engines = await asyncio.gather(sys_task, _probe_engines())
    sys_info["ai_engines"] = ai_engines
    return sys_info


class SystemKillRequest(BaseModel):
    pid: int
    force: bool = False


@app.post("/api/system/kill")
async def system_kill_process(req: SystemKillRequest):
    """Stop or force-quit a runaway process from Xod's Task Manager."""
    import signal
    import psutil

    pid = int(req.pid)
    if pid <= 1 or pid == os.getpid():
        return {"ok": False, "error": "Protected system or Xod process cannot be stopped."}
    try:
        proc = psutil.Process(pid)
        name = proc.name()
        if name.lower() in _PROTECTED_PROCESS_NAMES:
            return {"ok": False, "error": f"{name} is a protected macOS process."}
        os.kill(pid, signal.SIGKILL if req.force else signal.SIGTERM)
        return {"ok": True, "pid": pid, "name": name, "signal": "SIGKILL" if req.force else "SIGTERM"}
    except psutil.NoSuchProcess:
        return {"ok": True, "pid": pid, "already_gone": True}
    except PermissionError:
        return {"ok": False, "error": "Permission denied by macOS for this process."}
    except Exception as e:
        return {"ok": False, "error": str(e)}


class SystemEjectRequest(BaseModel):
    engine: str
    model: Optional[str] = None


@app.post("/api/system/eject")
async def system_eject_model(req: SystemEjectRequest):
    """Eject a loaded model from Underkeel or Ollama right from the Resource Monitor."""
    eng = (req.engine or "").lower()
    if eng == "underkeel":
        res = await llm_service.unload_underkeel_model()
        return {"ok": bool(res.get("ok")), "detail": res}
    if eng == "ollama" and req.model:
        try:
            async with httpx.AsyncClient(timeout=8.0) as client:
                r = await client.post(
                    "http://127.0.0.1:11434/api/generate",
                    json={"model": req.model, "keep_alive": 0},
                )
                return {"ok": r.status_code == 200}
        except Exception as e:
            return {"ok": False, "error": str(e)}
    return {"ok": False, "error": f"Unsupported eject target: {req.engine}"}
