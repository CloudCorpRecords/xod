"""
Your Xods: sign in once and every Xod you have finds the others.

Sign-in is Tailscale's (tailscale.com, free): one click opens its page, where you pick Google, Microsoft, GitHub or Apple.
Every computer signed into the same account (the tailnet) can then reach the others privately, from anywhere. Xod keeps
no accounts of its own.

  status()     Tailscale installed / signed in, and this computer's name on it
  sign_in()    starts Tailscale's sign-in and opens its page in the browser
  find()       the Xods on the tailnet: each online device is asked "are you a Xod?" (the beacon below)

The beacon is a tiny listener on this computer's Tailscale address only (BEACON_PORT), so only your tailnet can reach
it. It runs while you're signed in and the setting xod_findable isn't "off":
  GET  /.well-known/xod     this computer's name and OS, nothing else
  POST /v1/tasks            {request, from}: a task from another of your Xods
  GET  /v1/tasks/{ref}      whether it was approved, and how the task is going
  /v1/harness/*             the harness port (services/harness.py): the routes above plus a token
                            only the operator holds; members, submit (self or relayed), status
  /v1/memory/*              shared memory between your Xods (services/memory_sync.py)
  POST /v1/family/inference a borrowed model call from a family member (services/family_inference.py):
                            same account (whois) AND signed with the caller's registry device key;
                            only trusted (signed, approved, unrevoked) members are served
  POST /v1/family/keys      a family key request (services/family_key_channel.py): the same two
                            locks plus the caller's signed SSO assertion and the vault
                            recipient check; this device's service performs the keystore
                            read/unwrap/delivery or the vault apply the caller's session
                            cannot, sealed to the caller and audit-logged by field name
  POST /v1/phone/pair-offer a pairing offer for your phone, so another of your Xods can add it here (no second scan)
  GET/POST /v1/models       this Xod's model choices, and switching between them (services/remote_models.py)
A handed task never runs by itself: it becomes an approval card on this computer (in the chat and on the phone), and
only the person's Approve puts it in the task inbox. Cards are made only for devices signed in to the same account as
this one: Tailscale vouches for who is on the other end of each connection (`tailscale whois`), so a shared machine or
another person's device is refused. A caller can only read the tasks it handed over.
"""
import asyncio
import json
import logging
import os
import platform
import re
import socket
import subprocess
import sys
import threading
import time
import uuid
import webbrowser
from typing import Any, Dict, List, Optional

logger = logging.getLogger("xod.network")

BEACON_PORT = int(os.environ.get("XOD_BEACON_PORT", "8791"))
FINDABLE_SETTING = "xod_findable"
SEEN_SETTING = "xod_network_seen"
DOWNLOAD_URL = "https://tailscale.com/download"
PROBE_SEC = 2.0
MAX_REQUEST = 4000
_URL_RE = re.compile(r"https://login\.tailscale\.com/\S+")

_beacon = {"server": None, "task": None, "ip": ""}
_login = {"proc": None}
_incoming: Dict[str, Dict[str, Any]] = {}     # ref -> {request, sender, caller, grant, approval_id, task_id, kind, mission_id}


class NetworkError(Exception):
    pass


def cli() -> str:
    from app.services import home_post
    return home_post._tailscale_cli()


def _status_json() -> Dict[str, Any]:
    path = cli()
    if not path:
        return {}
    try:
        r = subprocess.run([path, "status", "--json"], capture_output=True, text=True, timeout=8,
                           creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        return json.loads(r.stdout or "{}")
    except (OSError, subprocess.TimeoutExpired, ValueError):
        return {}


def _ipv4(node: Dict[str, Any]) -> str:
    ips = [ip for ip in node.get("TailscaleIPs") or [] if ":" not in ip]
    return ips[0] if ips else ""


def status() -> Dict[str, Any]:
    """{installed, signed_in, name, ip, account}"""
    if not cli():
        return {"installed": False, "signed_in": False, "download": DOWNLOAD_URL}
    st = _status_json()
    me = st.get("Self") or {}
    signed_in = st.get("BackendState") == "Running" and bool(me.get("DNSName"))
    user = (st.get("User") or {}).get(str(me.get("UserID"))) or {}
    return {"installed": True, "signed_in": signed_in, "state": st.get("BackendState") or "",
            "name": (me.get("DNSName") or "").rstrip(".").split(".")[0], "ip": _ipv4(me) if signed_in else "",
            "account": user.get("LoginName") or "", "signing_in": _login_running()}


def _login_running() -> bool:
    p = _login["proc"]
    return p is not None and p.poll() is None


def sign_in(open_browser: bool = True) -> Dict[str, Any]:
    """Starts Tailscale's sign-in. {url} to open, or {signed_in: True} when it already is, or {download} without Tailscale."""
    path = cli()
    if not path:
        if open_browser:
            webbrowser.open(DOWNLOAD_URL)
        return {"success": False, "installed": False, "download": DOWNLOAD_URL,
                "message": "Install Tailscale (free) first; its download page is open."}
    if status()["signed_in"]:
        return {"success": True, "signed_in": True}
    if _login_running():
        _login["proc"].terminate()
    proc = subprocess.Popen([path, "login"], stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    _login["proc"] = proc
    found: Dict[str, str] = {}

    def read():
        for line in proc.stdout:
            m = _URL_RE.search(line)
            if m and "url" not in found:
                found["url"] = m.group(0)
    threading.Thread(target=read, daemon=True).start()
    until = time.time() + 20
    while time.time() < until and "url" not in found and proc.poll() is None:
        time.sleep(0.2)
    if "url" in found:
        if open_browser:
            webbrowser.open(found["url"])
        return {"success": True, "url": found["url"], "message": "Tailscale's sign-in page is open: pick Google, Microsoft, GitHub or Apple."}
    if status()["signed_in"]:
        return {"success": True, "signed_in": True}
    return {"success": False, "error": "Tailscale didn't give a sign-in link. Open the Tailscale app and sign in there."}


def _seen() -> Dict[str, Any]:
    from app.services.storage import get_setting
    try:
        return json.loads(get_setting(SEEN_SETTING, "{}") or "{}")
    except ValueError:
        return {}


_PEER_FAILURES: Dict[str, int] = {}
_PEER_COOLDOWN_UNTIL: Dict[str, float] = {}
_FIND_CACHE: Dict[str, Any] = {"ts": 0.0, "data": None}
FIND_CACHE_TTL_SEC = 8.0
PEER_COOLDOWN_SEC = 30.0


async def _probe(ip: str, *, force: bool = False) -> Optional[Dict[str, Any]]:
    import httpx
    now = time.time()
    if not force and _PEER_COOLDOWN_UNTIL.get(ip, 0.0) > now:
        return None
    try:
        async with httpx.AsyncClient(timeout=PROBE_SEC) as c:
            r = await c.get(f"http://{ip}:{BEACON_PORT}/.well-known/xod")
        d = r.json() if r.status_code == 200 else {}
        if d.get("service") == "xod":
            _PEER_FAILURES.pop(ip, None)
            _PEER_COOLDOWN_UNTIL.pop(ip, None)
            return d
        return None
    except (httpx.HTTPError, ValueError):
        fails = _PEER_FAILURES.get(ip, 0) + 1
        _PEER_FAILURES[ip] = fails
        if fails >= 2:
            _PEER_COOLDOWN_UNTIL[ip] = now + PEER_COOLDOWN_SEC
        return None


async def find(force: bool = False) -> Dict[str, Any]:
    """{signed_in, me, xods: [{name, host, ip, os, online, same_account, last_seen}], others}: the Xods on the tailnet,
    asked now when online; ones seen before that are offline now are listed as offline."""
    now = time.time()
    if not force and _FIND_CACHE["data"] is not None and (now - _FIND_CACHE["ts"]) < FIND_CACHE_TTL_SEC:
        return _FIND_CACHE["data"]
    st = await asyncio.to_thread(_status_json)
    me = st.get("Self") or {}
    if not cli() or st.get("BackendState") != "Running":
        res = {"signed_in": False, "xods": [], "others": 0}
        _FIND_CACHE.update(ts=now, data=res)
        return res
    peers = [p for p in (st.get("Peer") or {}).values() if _ipv4(p)]
    online = [p for p in peers if p.get("Online")]
    answers = await asyncio.gather(*[_probe(_ipv4(p), force=force) for p in online])
    seen, now = _seen(), time.time()
    xods = []
    for p, a in zip(online, answers):
        if not a:
            continue
        host = (p.get("DNSName") or "").rstrip(".").split(".")[0]
        seen[host] = now
        xods.append({"name": a.get("machine") or p.get("HostName") or host, "host": host, "ip": _ipv4(p),
                     "os": a.get("os") or p.get("OS") or "", "online": True, "same_account": p.get("UserID") == me.get("UserID"),
                     "last_seen": now})
    for p in peers:
        host = (p.get("DNSName") or "").rstrip(".").split(".")[0]
        if host in seen and not any(x["host"] == host for x in xods):
            xods.append({"name": p.get("HostName") or host, "host": host, "ip": _ipv4(p), "os": p.get("OS") or "",
                         "online": False, "same_account": p.get("UserID") == me.get("UserID"), "last_seen": seen[host]})
    from app.services.storage import set_setting
    set_setting(SEEN_SETTING, json.dumps(seen))
    res = {"signed_in": True, "me": (me.get("DNSName") or "").rstrip(".").split(".")[0], "xods": xods,
           "others": len(peers) - len(xods), "findable": beacon_running()}
    _FIND_CACHE.update(ts=now, data=res)
    return res


async def _target(machine: str) -> Dict[str, Any]:
    want = (machine or "").strip().lower()
    if not want:
        raise NetworkError("Which computer? Say its name.")
    f = await find()
    if not f["signed_in"]:
        raise NetworkError("This computer isn't signed in to Tailscale yet (Your Xods → Sign in).")
    mine = [x for x in f["xods"] if x["same_account"]]
    hit = [x for x in mine if want in (x["host"].lower(), x["name"].lower(), x["ip"])] or \
          [x for x in mine if want in x["host"].lower() or want in x["name"].lower()]
    if not hit:
        raise NetworkError(f"No Xod of yours called '{machine}'. Your Xods: {', '.join(x['name'] for x in mine) or 'none yet'}.")
    if len(hit) > 1:
        raise NetworkError(f"'{machine}' matches more than one: {', '.join(x['name'] for x in hit)}.")
    if not hit[0]["online"]:
        raise NetworkError(f"{hit[0]['name']} is offline.")
    return hit[0]


async def _call(method: str, ip: str, path: str, body: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    import httpx
    import secrets
    req_id = secrets.token_hex(6)
    headers = {"X-Xod-Request-Id": req_id}
    attempts = 2 if method.upper() == "GET" else 1
    last_err: Optional[Exception] = None
    r = None
    for attempt in range(attempts):
        try:
            async with httpx.AsyncClient(timeout=15) as c:
                r = await c.request(method, f"http://{ip}:{BEACON_PORT}{path}", json=body, headers=headers)
            _PEER_FAILURES.pop(ip, None)
            _PEER_COOLDOWN_UNTIL.pop(ip, None)
            break
        except (httpx.ConnectError, httpx.ReadTimeout, httpx.RemoteProtocolError) as e:
            last_err = e
            if attempt + 1 < attempts:
                await asyncio.sleep(0.35)
                continue
            fails = _PEER_FAILURES.get(ip, 0) + 1
            _PEER_FAILURES[ip] = fails
            if fails >= 2:
                _PEER_COOLDOWN_UNTIL[ip] = time.time() + PEER_COOLDOWN_SEC
            raise NetworkError(f"Couldn't reach peer {ip} ({req_id}): {e}")
        except httpx.HTTPError as e:
            raise NetworkError(f"Couldn't reach peer {ip} ({req_id}): {e}")
    if r is None:
        raise NetworkError(f"Couldn't reach peer {ip} ({req_id}): {last_err}")
    try:
        d = r.json()
    except ValueError:
        d = {}
    if r.status_code != 200:
        raise NetworkError(str(d.get("detail") or f"It answered {r.status_code}."))
    return d


async def send_task(machine: str, request: str) -> Dict[str, Any]:
    """Hands a task to another of your Xods; it waits there for your OK. {machine, ref, status}"""
    x = await _target(machine)
    me = (await asyncio.to_thread(status)).get("name") or socket.gethostname()
    r = await _call("POST", x["ip"], "/v1/tasks", {"request": request, "from": me})
    return {"machine": x["name"], **r, "message": f"Sent to {x['name']}: it runs once you approve it there (the card is on that computer and your phone)."}


async def phone_offer_from(machine: str) -> Dict[str, Any]:
    """A one-time pairing offer from another of your Xods, for adding your phone to it without a scan."""
    x = await _target(machine)
    return {"machine": x["name"], **await _call("POST", x["ip"], "/v1/phone/pair-offer", {})}


async def task_status(machine: str, ref: str) -> Dict[str, Any]:
    x = await _target(machine)
    return {"machine": x["name"], **await _call("GET", x["ip"], f"/v1/tasks/{ref}")}


async def machine_models(machine: str) -> Dict[str, Any]:
    """Another of your Xods' model choices (remote_models.choices there)."""
    x = await _target(machine)
    return {"machine": x["name"], **await _call("GET", x["ip"], "/v1/models")}


async def machine_use_model(machine: str, provider: str, model: str, by: str = "") -> Dict[str, Any]:
    """Switches another of your Xods to one of its own model choices."""
    x = await _target(machine)
    me = (await asyncio.to_thread(status)).get("name") or socket.gethostname()
    r = await _call("POST", x["ip"], "/v1/models", {"provider": provider, "model": model, "by": by or f"your Xod on {me}"})
    if not r.get("success"):
        raise NetworkError(r.get("error") or "It didn't switch.")
    return {"machine": x["name"], **r}


# ---------------------------------------------------------------- the beacon

def findable() -> bool:
    from app.services.storage import get_setting
    return get_setting(FINDABLE_SETTING, "on") != "off"


def beacon_running() -> bool:
    t = _beacon["task"]
    return t is not None and not t.done()


def _about() -> Dict[str, Any]:
    return {"service": "xod", "version": 1, "machine": socket.gethostname().split(".")[0],
            "os": {"darwin": "macOS", "win32": "Windows"}.get(sys.platform, platform.system())}


def _caller(ip: str) -> Dict[str, Any]:
    """Who Tailscale says is on the other end: {host, same_account}."""
    path = cli()
    try:
        r = subprocess.run([path, "whois", "--json", ip], capture_output=True, text=True, timeout=8,
                           creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)) if path else None
        who = json.loads(r.stdout or "{}") if r and r.returncode == 0 else {}
    except (OSError, subprocess.TimeoutExpired, ValueError):
        who = {}
    me = (_status_json().get("Self") or {}).get("UserID")
    them = (who.get("UserProfile") or {}).get("ID")
    host = ((who.get("Node") or {}).get("ComputedName") or "").strip()
    return {"host": host, "same_account": me is not None and them is not None and str(me) == str(them)}


def receive_task(caller_ip: str, body: Dict[str, Any]) -> Dict[str, Any]:
    """A task from another device: an approval card here when it's one of this account's own, else NetworkError.
    {ref, status: "waiting_for_ok"}. The body's kind is "task" (the default) or "mission": the card
    says which, and Approve creates that kind of work (see accept). Stock senders never send a kind."""
    who = _caller(caller_ip)
    if not who["same_account"]:
        raise NetworkError("Only your own devices can hand this Xod work.")
    request = str(body.get("request") or "").strip()
    if not request:
        raise ValueError("No task given.")
    if len(request) > MAX_REQUEST:
        raise ValueError(f"The task is over {MAX_REQUEST} characters.")
    kind = str(body.get("kind") or "task").strip().lower()
    if kind not in ("task", "mission"):
        raise ValueError(f"Unknown kind {kind!r}: task or mission.")
    sender = str(body.get("from") or who["host"] or caller_ip)[:60]
    from app.services import sentinel
    ref, grant = uuid.uuid4().hex[:12], uuid.uuid4().hex
    what = "run a mission" if kind == "mission" else "do"
    held = sentinel.hold("xod_network_accept", {"ref": ref, "_grant": grant},
                         {"rule": "xod_network_task", "why": f"Your Xod on {sender} wants this computer to {what}: {request[:300]}"})
    _incoming[ref] = {"request": request, "sender": sender, "caller": who["host"] or caller_ip, "grant": grant,
                      "approval_id": held.get("approval_id"), "task_id": None, "kind": kind, "mission_id": None}
    from app.services import event_log, fleet_control
    event_log.emit("network.task_received", actor=sender, ids={"ref": ref},
                   payload={"kind": kind, "request": request[:300], "from": sender})
    verdict = fleet_control.evaluate_fleet_card(kind=kind, ref=ref, sender=sender, request_preview=request)
    if verdict.get("auto_approve"):
        accepted = accept(ref, grant)
        if accepted.get("success"):
            try:
                from app.services.mcp_client import mcp_hub
                if held.get("approval_id"):
                    mcp_hub.pending.pop(held["approval_id"], None)
            except Exception:
                pass
            logger.info(f"Xod network: rubber-stamp auto-approved {kind} from {sender} ({ref})")
            return {"ref": ref, "status": "auto_approved", "policy": verdict["policy"],
                    "task_id": accepted.get("task_id"), "mission_id": accepted.get("mission_id"),
                    "title": accepted.get("title")}
    logger.info(f"Xod network: task from {sender} is waiting for approval ({ref})")
    return {"ref": ref, "status": "waiting_for_ok"}


def accept(ref: str, grant: str) -> Dict[str, Any]:
    """The card's Approve: the work goes into the task inbox, or (kind "mission") becomes a mission.
    Only with the card's own grant."""
    inc = _incoming.get(ref)
    if not inc or not grant or grant != inc["grant"] or inc["task_id"] or inc.get("mission_id"):
        return {"success": False, "error": "That handed-over task isn't waiting any more."}
    if inc.get("kind") == "mission":
        from app.services import missions
        m = missions.create_mission(inc["request"])
        inc.update(mission_id=m["id"], grant="")
        title = m.get("goal") or inc["request"][:80]
        from app.services import event_log
        event_log.emit("network.task_accepted", actor="user", ids={"ref": ref, "mission_id": m["id"]},
                       payload={"kind": "mission", "from": inc["sender"]})
        return {"success": True, "mission_id": m["id"], "title": title,
                "message": f"Added as a mission: {title}"}
    from app.services.task_queue import task_queue
    t = task_queue.create(inc["request"])
    task_queue._update(t["id"], note=f"Handed over by your Xod on {inc['sender']}, approved by you")
    inc.update(task_id=t["id"], grant="")
    from app.services import event_log
    event_log.emit("network.task_accepted", actor="user", ids={"ref": ref, "task_id": t["id"]},
                   payload={"kind": "task", "from": inc["sender"]})
    return {"success": True, "task_id": t["id"], "title": t["title"], "message": f"Added to your tasks: {t['title']}"}


def read_task(caller_ip: str, ref: str) -> Dict[str, Any]:
    who = _caller(caller_ip)
    if not who["same_account"]:
        raise NetworkError("Only your own devices can read this Xod's tasks.")
    inc = _incoming.get(ref)
    if not inc or inc["caller"] not in (who["host"] or caller_ip, caller_ip):
        raise KeyError(ref)
    if inc.get("mission_id"):
        from app.services import missions
        m = missions.get_mission(inc["mission_id"])
        if not m:
            return {"ref": ref, "status": "unknown", "mission_id": inc["mission_id"]}
        out = {"ref": ref, "status": m.get("state") or "unknown", "mission_id": inc["mission_id"],
               "title": m.get("goal") or ""}
        if m.get("state") in ("done", "failed"):
            report = missions.get_report(inc["mission_id"])
            if report:
                out["report"] = report
        return out
    if not inc["task_id"]:
        from app.services.mcp_client import mcp_hub
        waiting = inc["approval_id"] in mcp_hub.pending
        return {"ref": ref, "status": "waiting_for_ok" if waiting else "declined"}
    from app.services.task_queue import task_queue
    t = task_queue.get(inc["task_id"]) or {}
    return {"ref": ref, **{k: t.get(k) for k in ("title", "status", "now", "waiting_kind", "result", "finished_at")}}


async def _start_beacon(ip: str) -> None:
    import uvicorn
    from fastapi import FastAPI, HTTPException, Request
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
    app.get("/.well-known/xod")(_about)

    @app.post("/v1/tasks")
    async def handed_task(request: Request) -> Dict[str, Any]:
        try:
            body = await request.json()
        except ValueError:
            raise HTTPException(400, "Send JSON.")
        try:
            return await asyncio.to_thread(receive_task, request.client.host, body if isinstance(body, dict) else {})
        except NetworkError as e:
            raise HTTPException(403, str(e))
        except ValueError as e:
            raise HTTPException(400, str(e))

    # The model this Xod uses (services/remote_models.py): your own devices only, and only what it already offers.
    @app.get("/v1/models")
    async def models_here(request: Request) -> Dict[str, Any]:
        if not (await asyncio.to_thread(_caller, request.client.host))["same_account"]:
            raise HTTPException(403, "Only your own devices can see this Xod's models.")
        from app.services import remote_models
        return await remote_models.choices()

    @app.post("/v1/models")
    async def models_use(request: Request) -> Dict[str, Any]:
        who = await asyncio.to_thread(_caller, request.client.host)
        if not who["same_account"]:
            raise HTTPException(403, "Only your own devices can switch this Xod's model.")
        try:
            body = await request.json()
        except ValueError:
            raise HTTPException(400, "Send JSON.")
        from app.services import remote_models
        by = re.sub(r"[^\w .-]", "", str((body or {}).get("by") or f"your Xod on {who['host']}"))[:80]
        return await remote_models.use(str(body.get("provider") or ""), str(body.get("model") or ""), by)

    # Shared memory (services/memory_sync.py): same account, then signed by the keys approved on the card.
    @app.post("/v1/memory/hello")
    async def memory_hello(request: Request) -> Dict[str, Any]:
        from app.services import memory_sync
        try:
            body = await request.json()
        except ValueError:
            raise HTTPException(400, "Send JSON.")
        try:
            return await asyncio.to_thread(memory_sync.receive_hello, request.client.host, body if isinstance(body, dict) else {})
        except PermissionError as e:
            raise HTTPException(403, str(e))
        except ValueError as e:
            raise HTTPException(400, str(e))

    @app.get("/v1/memory/changes")
    async def memory_changes(request: Request, since: int = 0) -> Dict[str, Any]:
        from app.services import memory_sync
        try:
            return await asyncio.to_thread(memory_sync.serve_changes, request.client.host, dict(request.headers), since)
        except PermissionError as e:
            raise HTTPException(403, str(e))

    @app.post("/v1/memory/poke")
    async def memory_poke(request: Request) -> Dict[str, Any]:
        from app.services import memory_sync
        try:
            return await asyncio.to_thread(memory_sync.poked, request.client.host, dict(request.headers))
        except PermissionError as e:
            raise HTTPException(403, str(e))

    @app.get("/v1/memory/blackboard")
    async def memory_blackboard_get(request: Request) -> Dict[str, Any]:
        who = await asyncio.to_thread(_caller, request.client.host)
        if not who["same_account"]:
            raise HTTPException(403, "Only your own devices can read this Xod's fleet blackboard.")
        from app.services import fleet_control
        return {
            "entries": fleet_control.blackboard_read(limit=40),
            "chat_summaries": fleet_control.recent_chat_summaries(limit=10),
        }

    @app.post("/v1/memory/blackboard")
    async def memory_blackboard_merge(request: Request) -> Dict[str, Any]:
        who = await asyncio.to_thread(_caller, request.client.host)
        if not who["same_account"]:
            raise HTTPException(403, "Only your own devices can sync this Xod's fleet blackboard.")
        try:
            body = await request.json()
        except ValueError:
            raise HTTPException(400, "Send JSON.")
        from app.services import fleet_control
        return fleet_control.blackboard_merge((body or {}).get("entries") or [])

    # Family inference borrowing (services/family_inference.py): two locks, like the
    # harness port \u2014 Tailscale vouches the caller is this account's device, and the
    # request body is signed with that device's registry key.
    @app.post("/v1/family/inference")
    async def family_inference(request: Request) -> Dict[str, Any]:
        who = await asyncio.to_thread(_caller, request.client.host)
        if not who["same_account"]:
            raise HTTPException(403, "Only your own devices can borrow this Xod's inference.")
        try:
            body = await request.json()
        except ValueError:
            raise HTTPException(400, "Send JSON.")
        from app.services import family_inference, family_registry
        try:
            return await asyncio.to_thread(
                family_inference.handle_request, body if isinstance(body, dict) else {},
                my_id=family_registry.my_device_id() or None)
        except PermissionError as e:
            raise HTTPException(403, str(e))
        except ValueError as e:
            raise HTTPException(400, str(e))

    # Family key channel (services/family_key_channel.py): the same two locks as
    # inference — Tailscale vouches the caller is this account's device, and the
    # request body is signed with that device's registry key and carries its
    # signed SSO assertion. This device's service does the keystore work its
    # caller's session cannot (the family session rule, 2026-11-09).
    @app.post("/v1/family/keys")
    async def family_keys(request: Request) -> Dict[str, Any]:
        who = await asyncio.to_thread(_caller, request.client.host)
        if not who["same_account"]:
            raise HTTPException(403, "Only your own devices can ask this Xod for family keys.")
        try:
            body = await request.json()
        except ValueError:
            raise HTTPException(400, "Send JSON.")
        from app.services import family_key_channel, family_registry
        try:
            return await asyncio.to_thread(
                family_key_channel.handle_key_request, body if isinstance(body, dict) else {},
                my_id=family_registry.my_device_id() or None)
        except PermissionError as e:
            raise HTTPException(403, str(e))
        except ValueError as e:
            raise HTTPException(400, str(e))

    # A pairing offer for your phone, asked by another of your Xods (phone_mcp.add_phone_to): same account only. It is
    # an introduction, not trust: the phone still checks this computer's signed family proof before the pairing stands.
    @app.post("/v1/phone/pair-offer")
    async def phone_pair_offer(request: Request) -> Dict[str, Any]:
        if not (await asyncio.to_thread(_caller, request.client.host))["same_account"]:
            raise HTTPException(403, "Only your own devices can add a phone to this Xod.")
        from app.services import phone_pair
        o = await asyncio.to_thread(phone_pair.create_offer)
        if not o.get("success"):
            raise HTTPException(409, str(o.get("error") or "This Xod can't pair a phone right now."))
        return {"qr_text": o["qr_text"], "computer": o.get("computer"), "expires_at": o.get("expires_at")}

    @app.get("/v1/tasks/{ref}")
    async def handed_status(ref: str, request: Request) -> Dict[str, Any]:
        try:
            return await asyncio.to_thread(read_task, request.client.host, ref)
        except NetworkError as e:
            raise HTTPException(403, str(e))
        except KeyError:
            raise HTTPException(404, "No task like that was handed over from there.")

    # The harness port (services/harness.py): the handoff above plus a token only the operator
    # holds. Both locks are checked inside the service on every call.
    @app.post("/v1/harness/tasks")
    async def harness_submit(request: Request) -> Dict[str, Any]:
        try:
            body = await request.json()
        except ValueError:
            raise HTTPException(400, "Send JSON.")
        from app.services import harness
        try:
            _, out = await asyncio.to_thread(harness.submit, request.client.host, dict(request.headers),
                                             body if isinstance(body, dict) else {})
        except harness.HarnessError as e:
            raise HTTPException(e.status, e.message)
        return out

    @app.get("/v1/harness/tasks/{ref}")
    async def harness_status(ref: str, request: Request) -> Dict[str, Any]:
        from app.services import harness
        try:
            _, out = await asyncio.to_thread(harness.task_status, request.client.host, dict(request.headers), ref)
        except harness.HarnessError as e:
            raise HTTPException(e.status, e.message)
        return out

    @app.get("/v1/harness/members")
    async def harness_members(request: Request) -> Dict[str, Any]:
        from app.services import harness
        try:
            _, out = await asyncio.to_thread(harness.members, request.client.host, dict(request.headers))
        except harness.HarnessError as e:
            raise HTTPException(e.status, e.message)
        return out

    @app.get("/v1/harness/manifest")
    async def harness_manifest(request: Request) -> Dict[str, Any]:
        from app.services import harness
        try:
            _, out = await asyncio.to_thread(harness.manifest, request.client.host, dict(request.headers))
        except harness.HarnessError as e:
            raise HTTPException(e.status, e.message)
        return out

    @app.post("/v1/harness/invoke")
    async def harness_invoke(request: Request):
        from fastapi.responses import JSONResponse
        from app.services import harness
        try:
            body = await request.json()
        except ValueError:
            raise HTTPException(400, "Send JSON.")
        try:
            code, out = await harness.invoke(request.client.host, dict(request.headers),
                                             body if isinstance(body, dict) else {})
        except harness.HarnessError as e:
            codes = {400: "bad_request", 401: "unauthorized", 403: "forbidden",
                     404: "not_found", 503: "not_configured"}
            return JSONResponse(status_code=e.status,
                                content={"tool": (body or {}).get("tool") if isinstance(body, dict) else None,
                                         "surface_version": harness.SURFACE_VERSION, "state": "error",
                                         "claimed": None, "verified": None, "evidence": [], "result": None,
                                         "error": {"code": codes.get(e.status, "refused"), "message": e.message}})
        return JSONResponse(status_code=code, content=out)
    try:
        with socket.socket() as s:
            s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            s.bind((ip, BEACON_PORT))
    except OSError as e:
        logger.warning(f"Xod network: port {BEACON_PORT} on {ip} isn't free ({e}); other Xods won't find this one.")
        return
    server = uvicorn.Server(uvicorn.Config(app, host=ip, port=BEACON_PORT, log_level="warning", access_log=False, lifespan="off"))
    server.install_signal_handlers = lambda: None
    _beacon.update(server=server, ip=ip, task=asyncio.get_running_loop().create_task(server.serve()))
    for _ in range(50):
        if getattr(server, "started", False):
            break
        await asyncio.sleep(0.1)
    logger.info(f"Xod network: findable at {ip}:{BEACON_PORT} on your tailnet")


async def _stop_beacon() -> None:
    if _beacon["server"] is not None:
        _beacon["server"].should_exit = True
    if _beacon["task"] is not None:
        try:
            await asyncio.wait_for(_beacon["task"], 5)
        except Exception:
            pass
    _beacon.update(server=None, task=None, ip="")


_beacon_state: Optional[bool] = None     # last beacon running state the event log has seen


async def sync_beacon() -> bool:
    """Beacon on when signed in and findable, on the current Tailscale address; off otherwise. Returns whether it runs."""
    st = await asyncio.to_thread(status)
    want = st.get("ip") if st.get("signed_in") and findable() else ""
    if beacon_running() and _beacon["ip"] != want:
        await _stop_beacon()
    if want and not beacon_running():
        await _start_beacon(want)
    running = beacon_running()
    global _beacon_state
    if _beacon_state is not None and running != _beacon_state:
        from app.services import event_log
        event_log.emit("network.beacon", actor="xod_network", payload={"running": running})
    _beacon_state = running
    return running


async def run_forever(every: float = 60.0) -> None:
    while True:
        try:
            await sync_beacon()
        except Exception as e:
            logger.warning(f"Xod network check failed: {e}")
        await asyncio.sleep(every)
