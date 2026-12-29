"""
Verified outcomes for side-effecting tools (orchestrator scope, section 9; Phase 2).

Every side-effecting tool call gets an outcome:
    CONFIRMED  read back at the destination
    FAILED     verified not done (the destination does not hold it)
    UNKNOWN    the call broke off (timeout, dropped connection, crash) and the destination
               could not be checked: it may or may not have happened
    UNVERIFIED the tool reported success but there is no way to read it back here

The engine never blindly retries an UNKNOWN action: the same call (same origin, tool and
arguments) is first checked at the destination. If the earlier attempt landed, the call is
answered with that confirmation and nothing is repeated; if it verifiably did not, the retry
runs (once); if the destination still cannot be read, the retry is refused with the reason.

A non-idempotent action (a send) that was CONFIRMED is never repeated with the same arguments
in the same task or worker either: that would be the duplicate the rule exists to prevent.
"""
import hashlib
import os
from contextlib import closing
import json
import logging
import sqlite3
import time
import uuid
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

logger = logging.getLogger("xod.outcomes")

CONFIRMED, FAILED, UNKNOWN, UNVERIFIED = "CONFIRMED", "FAILED", "UNKNOWN", "UNVERIFIED"

SIDE_EFFECT_TOOLS = {
    "computer_write_file", "computer_edit_file", "fs_write_workspace_file", "computer_manage_file",
    "computer_batch_organize", "fs_move_file", "fs_organize_files", "fs_create_folder",
    "computer_run_command", "computer_run_applescript", "computer_kill_process", "computer_start_job",
    "agent_mail_send", "browser_interact", "browser_run_mission", "phone", "tailscale_files",
}
# Sending twice is a second message; writing the same bytes twice is the same file.
SIDE_EFFECT_TOOLS.add("test_send")
NON_IDEMPOTENT = {"test_send", "agent_mail_send", "phone", "tailscale_files", "browser_run_mission",
                  "computer_run_applescript", "computer_start_job"}

# tool -> fn(args) -> (outcome, evidence): read the destination now. Tests register their own.
Verifier = Callable[[Dict[str, Any]], Tuple[str, str]]
VERIFIERS: Dict[str, Verifier] = {}


def _file_verifier(args: Dict[str, Any]) -> Tuple[str, str]:
    import os
    raw = args.get("filepath") or args.get("file_path") or args.get("path") or ""
    p = Path(os.path.expanduser(str(raw)))
    content = args.get("content")
    if not raw:
        return UNKNOWN, "no path to read back"
    try:
        if not p.is_file():
            return FAILED, f"{p} is not on disk"
        if isinstance(content, str):
            wanted = {content}
            try:   # the write tool turns literal \n into newlines for some file types
                from app.agent.tools import _real_newlines
                wanted.add(_real_newlines(str(raw), content))
            except Exception:
                pass
            got = p.read_bytes().decode("utf-8", "replace")
            if got in wanted:
                return CONFIRMED, f"read back {p}: {len(got)} chars, exact content"
            if any(got.rstrip("\n") == w.rstrip("\n") for w in wanted):
                return CONFIRMED, f"read back {p}: same content apart from a trailing newline"
            return FAILED, f"{p} exists but does not hold the content that was written"
        return CONFIRMED, f"{p} is on disk"
    except OSError as e:
        return UNKNOWN, f"could not read {p} back: {e}"


def _test_send_verifier(args: Dict[str, Any]) -> Tuple[str, str]:
    """The test inbox is the destination: read it back."""
    import urllib.parse
    import urllib.request
    try:
        from app.agent.tools import TEST_SINK_PORT
        url = f"http://127.0.0.1:{TEST_SINK_PORT}/inbox?" + urllib.parse.urlencode({"text": args.get("text", "")})
        n = json.loads(urllib.request.urlopen(url, timeout=3).read()).get("count", 0)
    except Exception as e:
        return UNKNOWN, f"the inbox could not be read ({type(e).__name__})"
    return (CONFIRMED, f"found in the inbox ({n})") if n else (FAILED, "not in the inbox")


def _agent_mail_verifier(args: Dict[str, Any]) -> Tuple[str, str]:
    """agent_mail_send drafts a message that waits for the person's OK: read Agent Mail's store for it."""
    try:
        from app.services import agent_mail
        try:
            recips = agent_mail._recipients(args.get("to"))
        except agent_mail.MailError as e:
            return FAILED, f"no message can go to that address: {e}"
        text = str(args.get("text") or "")[:20000]
        with agent_mail._db() as c:
            rows = c.execute("SELECT id, status, recipients, problem FROM mail_messages WHERE direction='out' AND text=? "
                             "AND created_at >= ? ORDER BY created_at DESC", (text, time.time() - 86400)).fetchall()
    except Exception as e:
        return UNKNOWN, f"Agent Mail's store could not be read ({type(e).__name__})"
    for r in rows:
        if sorted(json.loads(r["recipients"] or "[]")) == sorted(recips):
            st = r["status"]
            if st == "draft":
                return CONFIRMED, f"drafted to {', '.join(recips)} ({r['id']}); it waits for the person's OK, nothing was sent"
            if st in ("sent", "queued"):
                return CONFIRMED, f"{st} to {', '.join(recips)}"
            if st == "failed":
                return FAILED, f"Agent Mail marked it failed: {r['problem'] or 'no reason given'}"
            if st == "discarded":
                return CONFIRMED, "it was drafted and the person discarded the draft"
    return FAILED, f"no message with this text to {', '.join(recips)} is in Agent Mail"


def _phone_call(args: Dict[str, Any]) -> Tuple[str, str, Dict[str, Any]]:
    """The phone tool's arguments as the phone call they become (agent/tools.py's dispatch)."""
    from app.agent.tools import _PHONE_ACTIONS, _PHONE_ARGS
    a = dict(args or {})
    act = str(a.pop("action", "status") or "status").lower()
    address = str(a.pop("phone", "") or "")
    if act == "act" and "element" in a and "target" not in a:
        a["target"] = a.pop("element")
    tool = _PHONE_ACTIONS.get(act) or ""
    keep = _PHONE_ARGS.get(tool, ())
    return tool, address, {k: v for k, v in a.items() if k in keep and v not in (None, "")}


def _phone_verifier(args: Dict[str, Any]) -> Tuple[str, str]:
    from app.services import phone_mcp
    tool, address, call = _phone_call(args)
    return phone_mcp.verify_request(tool, address, call)


def _phone_applies(args: Dict[str, Any]) -> bool:
    """Only calls that send or change something on a paired phone are read back at the phone."""
    try:
        from app.services import phone_mcp
        tool, address, _ = _phone_call(args)
        return tool in phone_mcp.TOOLS and tool not in phone_mcp._READ_ONLY and address.lower() != phone_mcp.MIRROR_ADDRESS
    except Exception:
        return False


_phone_verifier.applies = _phone_applies


def verifier_for(tool: str, args: Dict[str, Any]) -> Optional[Verifier]:
    v = VERIFIERS.get(tool)
    applies = getattr(v, "applies", None)
    return None if v is None or (applies is not None and not applies(args)) else v


def _folder_verifier(args):
    raw = args.get("folder_path") or args.get("path") or args.get("name")
    if not raw or not Path(str(raw)).is_absolute():
        return UNKNOWN, "No absolute folder to check"
    path = Path(str(raw))
    try:
        if path.is_symlink():
            return UNKNOWN, "Folder points to a link"
        path.stat()
        if path.is_dir():
            return CONFIRMED, f"Directory present at {path}"
        return FAILED, f"{path} is not a directory"
    except FileNotFoundError:
        return FAILED, f"Directory missing at {path}"
    except (ValueError, OSError):
        return UNKNOWN, "Cannot inspect folder"


VERIFIERS["fs_create_folder"] = _folder_verifier
VERIFIERS["test_send"] = _test_send_verifier
VERIFIERS["computer_write_file"] = _file_verifier
VERIFIERS["fs_write_workspace_file"] = _file_verifier
VERIFIERS["agent_mail_send"] = _agent_mail_verifier
VERIFIERS["phone"] = _phone_verifier


# --------------------------------------------------------------------- ledger
def _conn() -> sqlite3.Connection:
    from app.services import task_queue as TQ
    c = TQ._conn()
    c.execute("""CREATE TABLE IF NOT EXISTS tool_outcomes (
        id TEXT PRIMARY KEY, origin TEXT, tool TEXT, args_hash TEXT, outcome TEXT, evidence TEXT,
        created_at REAL, resolved_at REAL, resolved_outcome TEXT)""")
    c.execute("CREATE INDEX IF NOT EXISTS tool_outcomes_key ON tool_outcomes(origin, tool, args_hash)")
    c.execute("""CREATE TABLE IF NOT EXISTS pending_dispatch (
        origin TEXT, tool TEXT, args_hash TEXT, ticket TEXT UNIQUE, started REAL,
        pid INTEGER, destination TEXT, digest TEXT, PRIMARY KEY(origin, tool, args_hash))""")
    return c


# What makes two calls "the same action". A background job is its command and folder; the label the agent
# gives it is not (live L4: the same append ran twice, once as "Step 8" and once as "Append step8").
IDENTITY = {"computer_start_job": ("command", "cwd")}


def args_hash(args: Dict[str, Any], tool: str = "") -> str:
    clean = {k: v for k, v in (args or {}).items() if not str(k).startswith("_")}
    if tool in IDENTITY:
        clean = {k: clean.get(k) for k in IDENTITY[tool]}
    return hashlib.sha256(json.dumps(clean, sort_keys=True, default=str).encode()).hexdigest()[:24]


ARGS_SEEN: Dict[str, Dict[str, Any]] = {}     # args_hash -> args, so an UNKNOWN can be re-checked later


def _record(origin: str, tool: str, h: str, outcome: str, evidence: str, ticket=None) -> None:
    with closing(_conn()) as c, c:
        if ticket and not c.execute(
                "DELETE FROM pending_dispatch WHERE ticket=? AND origin=? AND tool=? AND args_hash=?",
                (ticket, origin, tool, h)).rowcount:
            raise RuntimeError("Action reservation no longer belongs to this call")
        c.execute("INSERT INTO tool_outcomes (id, origin, tool, args_hash, outcome, evidence, created_at) VALUES (?,?,?,?,?,?,?)",
                  (uuid.uuid4().hex[:12], origin, tool, h, outcome, evidence[:500], time.time()))
    try:
        from app.services import event_log
        kind = "outcome.unknown" if outcome == UNKNOWN else "outcome.verified" if outcome in (CONFIRMED, FAILED) else "outcome.unverified"
        event_log.emit(kind, actor="outcomes", ids=event_log.ids_from_origin(origin),
                       payload={"tool": tool, "outcome": outcome, "evidence": evidence[:200]})
    except Exception:
        pass


def _latest(origin: str, tool: str, h: str) -> Optional[Dict[str, Any]]:
    c = _conn()
    r = c.execute("SELECT * FROM tool_outcomes WHERE origin = ? AND tool = ? AND args_hash = ? "
                  "ORDER BY created_at DESC LIMIT 1", (origin, tool, h)).fetchone()
    c.close()
    return dict(r) if r else None


def _resolve(row_id: str, outcome: str) -> None:
    c = _conn()
    c.execute("UPDATE tool_outcomes SET resolved_at = ?, resolved_outcome = ? WHERE id = ?", (time.time(), outcome, row_id))
    c.commit()
    c.close()


def history(origin: str) -> list:
    c = _conn()
    rows = c.execute("SELECT * FROM tool_outcomes WHERE origin = ? ORDER BY created_at", (origin,)).fetchall()
    c.close()
    return [dict(r) for r in rows]


def _proof(tool, args):
    """Persist enough to recheck a plain write or a directory after interruption."""
    if tool == "fs_create_folder":
        path = Path(str(args.get("folder_path") or args.get("path") or args.get("name") or ""))
        if path.is_absolute() and not path.is_symlink() and path.resolve() == path:
            return str(path), "directory"
        return None, None
    if tool not in ("computer_write_file", "fs_write_workspace_file"):
        return None, None
    raw = args.get("filepath") or args.get("file_path") or args.get("path")
    content = args.get("content")
    if not raw or not isinstance(content, str) or args.get("create_only"):
        return None, None
    path = Path(os.path.expanduser(str(raw)))
    if not path.is_absolute() or path.is_symlink():
        return None, None
    if tool == "computer_write_file":
        from app.agent.tools import _real_newlines
        content = _real_newlines(str(raw), content)
    return str(path.resolve()), hashlib.sha256(content.encode()).hexdigest()


def reserve(origin, tool, args):
    """Commit before dispatch. A crash cannot erase the fact that a call may have run."""
    if not origin.startswith(("task:","worker:")) or tool not in SIDE_EFFECT_TOOLS:
        return None, None
    h = args_hash(args, tool)
    destination, digest = _proof(tool, args)
    ticket = uuid.uuid4().hex
    with closing(_conn()) as c, c:
        c.execute("BEGIN IMMEDIATE")
        if c.execute("SELECT 1 FROM pending_dispatch WHERE origin=? AND tool=? AND args_hash=?",
                     (origin, tool, h)).fetchone():
            return None, {"success":False, "outcome":UNKNOWN, "error":
                          "This action may already be running or interrupted. Check its destination before retrying."}
        # The first guard preceded the resource wait. Another worker may have
        # finished in that interval. Never run a verifier inside this transaction.
        last = c.execute("SELECT * FROM tool_outcomes WHERE origin=? AND tool=? AND args_hash=? "
                         "ORDER BY created_at DESC, rowid DESC LIMIT 1", (origin, tool, h)).fetchone()
        state = (last["resolved_outcome"] or last["outcome"]) if last else None
        if state == UNKNOWN or (tool in NON_IDEMPOTENT and state in (CONFIRMED, UNVERIFIED)):
            return None, {"success":state == CONFIRMED, "already_done":True, "outcome":state,
                          "message" if state == CONFIRMED else "error":"A previous attempt was recorded. Not repeated."}
        c.execute("INSERT INTO pending_dispatch VALUES(?,?,?,?,?,?,?,?)",
                  (origin, tool, h, ticket, time.time(), os.getpid(), destination, digest))
    return ticket, None


def interruption_message(tools):
    return ("An interruption left the outcome of " + ", ".join(sorted(set(tools))) +
            " uncertain. Check the destination before retrying. I did not repeat the action.")


def _matches(destination, digest):
    path = Path(destination)
    try:
        if digest == "directory":
            return path.resolve() == path and path.is_dir()
        if path.resolve() != path or not path.is_file():
            return False
        actual = hashlib.sha256()
        with path.open("rb") as stream:
            for chunk in iter(lambda: stream.read(1024 * 1024), b""):
                actual.update(chunk)
        return actual.hexdigest() == digest
    except (OSError, RuntimeError):
        return False


def recover_dispatches(origin, step_started=None):
    """Run before resuming a task. Only exact readback can settle an interrupted dispatch."""
    import psutil
    with closing(_conn()) as c:
        pending = c.execute("SELECT * FROM pending_dispatch WHERE origin=?", (origin,)).fetchall()
    uncertain = []
    for row in pending:
        if (not psutil.pid_exists(row["pid"]) and row["destination"]
                and _matches(row["destination"], row["digest"])):
            _record(origin, row["tool"], row["args_hash"], CONFIRMED,
                    f"Recovered by exact readback of {row['destination']}", row["ticket"])
            continue
        uncertain.append(row["tool"])
    # A crash can also occur after tool settlement but before the step is
    # committed. An unverified effect in that interrupted step is not a
    # license to repeat the command with different arguments.
    if step_started is not None:
        for row in history(origin):
            if row["created_at"] < step_started:
                continue
            state = row.get("resolved_outcome") or row["outcome"]
            if state == UNKNOWN or (state == UNVERIFIED and row["tool"] in
                                    NON_IDEMPOTENT | {"computer_run_command", "browser_interact"}):
                uncertain.append(row["tool"])
    return uncertain


# --------------------------------------------------------------------- the guard around a call
def guard(origin: str, tool: str, args: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """Before a side-effecting call: None lets it run; a dict answers it without running.
    This is where blind retries of UNKNOWN actions, and repeats of confirmed sends, stop."""
    if tool not in SIDE_EFFECT_TOOLS:
        return None
    h = args_hash(args, tool)
    last = _latest(origin, tool, h)
    if not last:
        return None
    state = last.get("resolved_outcome") or last["outcome"]
    if state == UNKNOWN:
        verify = verifier_for(tool, args)
        if verify is None:
            return {"success": False, "outcome": UNKNOWN,
                    "error": (f"An earlier {tool} with these exact arguments broke off and its outcome is UNKNOWN. "
                              "Nothing was retried: check the destination first (it may already have happened), "
                              "then tell the person what you found.")}
        outcome, evidence = verify(args)
        _resolve(last["id"], outcome)
        _record(origin, tool, h, outcome, f"checked before retrying: {evidence}")
        if outcome == CONFIRMED:
            return {"success": True, "outcome": CONFIRMED, "already_done": True,
                    "message": f"The earlier attempt did land ({evidence}). Not repeated."}
        if outcome == FAILED:
            return None          # verifiably not done: the retry may run, once
        return {"success": False, "outcome": UNKNOWN,
                "error": f"The earlier attempt's outcome is still UNKNOWN ({evidence}). Not retried blindly."}
    if state == CONFIRMED and (last.get("evidence") or "").startswith("Recovered by exact readback"):
        destination, digest = _proof(tool, args)
        if destination and _matches(destination, digest):
            return {"success":True, "already_done":True, "outcome":CONFIRMED, "message":last["evidence"]}
        return {"success":False, "outcome":UNKNOWN, "error":"The recovered destination changed. Check it before writing again."}
    if state == CONFIRMED and tool in NON_IDEMPOTENT:
        return {"success": True, "outcome": CONFIRMED, "already_done": True,
                "message": "This exact action was already done and confirmed in this task. Not repeated."}
    if tool == "computer_start_job" and state in (UNVERIFIED, CONFIRMED, UNKNOWN):
        # A background job's fate is observable in the job registry: decide on that, never blindly.
        job = _job_for(last)
        if job is not None and job.get("status") == "running":
            return {"success": False, "outcome": UNVERIFIED, "already_done": True, "job_id": job["id"],
                    "error": f"This exact job is already running as {job['id']}. Not started again: wait for it "
                             "(computer_wait_for) or check it (computer_check_job)."}
        if job is not None and job.get("status") == "completed" and job.get("exit_code") == 0:
            return {"success": True, "outcome": CONFIRMED, "already_done": True, "job_id": job["id"],
                    "message": f"This exact job already ran to completion as {job['id']} (exit code 0). Not repeated."}
        # Ended badly, or unknown to this process (it died with a restart): its effect is not
        # known to be in place, so one more run is allowed; this one is recorded like any other.
        return None
    if state == UNVERIFIED and tool in NON_IDEMPOTENT:
        # It ran and reported success, but nothing could read it back: its effect is not known
        # to be absent, so a second run would be a blind duplicate (live L4: a background job
        # started twice). Check it instead.
        return {"success": False, "outcome": UNVERIFIED, "already_done": True,
                "error": (f"This exact {tool} already ran earlier in this task (it reported success; its effect "
                          "was not read back). Not repeated: check its status or its result instead.")}
    if state == FAILED and tool in NON_IDEMPOTENT:
        tries = sum(1 for r in history(origin) if r["tool"] == tool and r["args_hash"] == h and r["outcome"] == FAILED)
        if tries >= 2:
            return {"success": False, "outcome": FAILED,
                    "error": "This exact action already failed twice in this task. Not retried again."}
    return None


def _job_for(row: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """The live registry entry for the job an earlier start recorded, or None (gone: restart)."""
    import re
    m = re.search(r"job_id=(job-[0-9a-f]+)", row.get("evidence") or "")
    if not m:
        return None
    try:
        from app.services.system_control import system_control_service as sc
        return sc.background_jobs.get(m.group(1))
    except Exception:
        return None


def unresolved_unknowns(origin: str, since: float = 0) -> List[Dict[str, Any]]:
    c = _conn()
    rows = c.execute("SELECT * FROM tool_outcomes WHERE origin = ? AND outcome = 'UNKNOWN' AND resolved_at IS NULL "
                     "AND created_at >= ?", (origin, since)).fetchall()
    c.close()
    return [dict(r) for r in rows]


async def resolve_unknowns(origin: str, args_by_hash: Dict[str, Dict[str, Any]], since: float = 0,
                           wait_sec: float = 120, every: float = 3.0) -> List[Dict[str, Any]]:
    """An UNKNOWN outcome is checked at its destination before the work is judged: polled until the
    destination answers (CONFIRMED or FAILED) or the wait ends. Returns the settled rows."""
    import asyncio
    out = []
    for row in unresolved_unknowns(origin, since):
        args = args_by_hash.get(row["args_hash"])
        verify = verifier_for(row["tool"], args) if args is not None else None
        if not verify or args is None:
            out.append({**row, "final": UNKNOWN, "evidence": "no way to read the destination"})
            continue
        deadline = time.time() + wait_sec
        outcome, evidence = UNKNOWN, ""
        while time.time() < deadline:
            outcome, evidence = verify(args)
            if outcome != UNKNOWN:
                break
            await asyncio.sleep(every)
        if outcome != UNKNOWN:
            _resolve(row["id"], outcome)
            _record(origin, row["tool"], row["args_hash"], outcome, f"checked after the call broke off: {evidence}")
        out.append({**row, "final": outcome, "evidence": evidence})
    return out


def settle(origin: str, tool: str, args: Dict[str, Any], result: Any = None,
           error: Optional[BaseException] = None, *, ticket=None) -> Dict[str, Any]:
    """After a side-effecting call (or its exception): records and returns its outcome, adding
    the outcome to the result the agent sees."""
    if tool not in SIDE_EFFECT_TOOLS:
        if error is not None:
            raise error
        return result
    h = args_hash(args, tool)
    ARGS_SEEN[h] = {k: v for k, v in (args or {}).items() if not str(k).startswith("_")}
    verify = verifier_for(tool, args)
    if error is not None:
        if verify:
            outcome, evidence = verify(args)
            if outcome == FAILED:
                evidence = f"the call broke off ({type(error).__name__}) and the destination does not hold it: {evidence}"
            elif outcome == CONFIRMED:
                evidence = f"the call broke off ({type(error).__name__}) but it landed: {evidence}"
        else:
            outcome, evidence = UNKNOWN, f"the call broke off ({type(error).__name__}: {error}); the destination was not read"
        _record(origin, tool, h, outcome, evidence, ticket)
        return {"success": outcome == CONFIRMED, "outcome": outcome, "evidence": evidence,
                **({} if outcome == CONFIRMED else {"error": evidence})}
    res = result if isinstance(result, dict) else {"result": result}
    ok = not res.get("error") and res.get("success", True) is not False
    if res.get("already_done") or res.get("needs_approval") or res.get("deferred"):
        if ticket:
            with closing(_conn()) as c, c:
                c.execute("DELETE FROM pending_dispatch WHERE ticket=?", (ticket,))
        return res
    if tool == "computer_edit_file" and ok and res.get("verified_on_disk") and res.get("sha256"):
        path = args.get("filepath") or args.get("file_path") or args.get("path")
        if (path and isinstance(res["sha256"], str) and len(res["sha256"]) == 64
                and _matches(os.path.expanduser(str(path)), res["sha256"])):
            outcome, evidence = CONFIRMED, "Edited file matches the verified SHA-256 digest"
        else:
            outcome, evidence = UNKNOWN, "Could not confirm the edited bytes. Inspect before retrying."
    elif verify:
        outcome, evidence = verify(args)
        if not ok and outcome == CONFIRMED:
            evidence = "the tool reported an error, but " + evidence
    else:
        outcome, evidence = (UNVERIFIED, "the tool reported success; no read-back exists for it") if ok \
            else (FAILED, f"the tool reported it did not happen: {str(res.get('error'))[:200]}")
        if ok and tool == "computer_start_job" and res.get("job_id"):
            evidence += f" (job_id={res['job_id']})"
    _record(origin, tool, h, outcome, evidence, ticket)
    if ok and outcome in (FAILED, UNKNOWN):
        res = {**res, "success": False, "error": evidence}
    return {**res, "outcome": outcome, "outcome_evidence": evidence}
