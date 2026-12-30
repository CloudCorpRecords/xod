"""Deliver a read-back of an unsubmitted form through the normal workspace tools."""
import asyncio
import csv
import hashlib
import io
import json
import os
from pathlib import Path
import re
import time

from app.services import run_observability as obs


_TAIL = re.compile(
    r"\s+(?:(?:and|then|and then)\s+)?(?:save|write|export)\s+(?:the\s+)?"
    r"(?:filled|draft|completed|form)(?:\s+form)?\s+(?:fields|values|answers)\s+"
    r"(?:as|to|in|into)\s+(.+?)\s*$", re.I)
_FILE = re.compile(r"[A-Za-z0-9_][\w.-]{0,95}\.(?:json|csv)", re.I)


_RESUME_TAIL = re.compile(
    r"\s+(?:(?:and(?: then)?|then)\s+)?(?:save|write|export)\s+"
    r"(?:(?:it|(?:the |my )?(?:(?:filled|draft|completed|form)(?: form)? )?"
    r"(?:fields|values|answers))\s+)?(?:as|to|in|into)\s+(.*)\Z", re.I | re.S)


def resume_destination(text):
    """A fresh user turn may name a new file without modifying the pinned browser goal."""
    from app.services.browser_draft import COMMAND
    text = text.strip()
    if not re.match(r"^(?:please )?(?:continue|resume|finish) ", text, re.I):
        return None
    match = _RESUME_TAIL.search(text)
    if match and COMMAND.fullmatch(text[:match.start()].rstrip(" ,")):
        return match[1].strip().removesuffix(".")
    return None


def conflict_destination(text):
    """Only a completed draft can use a file-only follow-up."""
    match = re.fullmatch(r"(?:(?:please|can you|could you) )?(?:save|export) "
                         r"(?:it|(?:my|the|that) (?:browser )?draft) (?:as|to) (.+)", text.strip(), re.I | re.S)
    return match[1].strip().removesuffix(".") if match else resume_destination(text)


def confirmed_resume(text, turn, goal):
    from app.services import activity, browser_draft, storage
    current = activity.chat_turn.get()
    previous = browser_draft.load()
    if not current or current == turn or not previous or previous.get("turn") != turn or previous.get("goal") != goal:
        return False
    try:
        message = storage.get_message(current)
        return bool(message and message["role"] == "user" and message["session_id"] == browser_draft.owner()
                    and message["content"].strip() == text.strip())
    except Exception:
        return False


def split(goal):
    match = _TAIL.search(goal)
    if not match:
        return None
    browser = goal[:match.start()].rstrip(" ,")
    name = match[1].removesuffix(".").strip()
    if not (re.search(r"\bdraft\b", browser, re.I) and
            re.search(r"\b(?:do not submit|don['’]t submit|never submit|without submitting)\b", browser, re.I)):
        return None
    return browser, name


def destination(workspace, name):
    if not workspace or not _FILE.fullmatch(name) or re.match(r"(?:CON|PRN|AUX|NUL|COM\d|LPT\d)\.", name, re.I):
        return None
    try:
        root = Path(workspace)
        if root.is_absolute() and root.is_dir():
            return root.resolve(strict=True) / name
    except (OSError, RuntimeError):
        pass
    return None


def permitted(name, arguments, workspace, expected):
    """A page cannot expand the file worker's authority beyond the user's path."""
    if name not in ("computer_read_file", "computer_write_file", "computer_edit_file"):
        return False
    path = arguments.get("filepath") if isinstance(arguments, dict) else None
    if not isinstance(path, str) or not path:
        return False
    try:
        candidate = Path(workspace or ".") / path
        if not candidate.is_absolute() or candidate != expected or expected.resolve() != expected:
            return False
        return not expected.is_symlink() and (not expected.exists() or expected.is_file())
    except (OSError, RuntimeError, ValueError):
        return False


def serialize(fields, name):
    if not fields:
        return None
    if name.lower().endswith(".json"):
        return json.dumps(fields, ensure_ascii=False, indent=2) + "\n"
    # Never emit spreadsheet formulas from untrusted page data.
    if any(v.lstrip().startswith(("=", "+", "-", "@")) and not re.fullmatch(r"-\d+(?:\.\d+)?", v)
           for v in (*fields, *fields.values())):
        return None
    buf = io.StringIO()
    csv.writer(buf, lineterminator="\n").writerows([fields.keys(), fields.values()])
    return buf.getvalue()


def remember_conflict(sb, checkpoint, target):
    from app.services import activity, browser_draft
    chat = browser_draft.owner()
    mission = sb.latest_mission or {}
    if (not chat or not activity.chat_turn.get() or not checkpoint.get("fields")
            or mission.get("mission_id") != checkpoint["mission"] or mission.get("chat_owner") != chat):
        return False
    sb.pending_draft_export = dict(chat=chat, turn=activity.chat_turn.get(), created=time.monotonic(),
        directory=target.parent, original=target.name,
        checkpoint={key: value for key, value in checkpoint.items() if key != "fields"})
    return True


async def retry_conflict(sb, pending, request, workspace, execute):
    """Save a verified open draft under a fresh name, without replaying the mission."""
    from app.services import activity, browser_draft, storage
    target = destination(workspace, conflict_destination(request) or "")
    current = activity.chat_turn.get()
    def authorized():
        from contextlib import closing
        try:
            # A pronoun must refer to this conflict, not a newer conversation.
            if re.search(r"\b(?:save|export) it ", request, re.I):
                with closing(storage.get_db_connection()) as db:
                    turns = db.execute("SELECT id FROM messages WHERE session_id=? AND role='user' "
                                       "ORDER BY created_at DESC, rowid DESC LIMIT 2", (pending["chat"],)).fetchall()
                if [row[0] for row in turns] != [current, pending["turn"]]:
                    return False
            message = storage.get_message(current) if current else None
            return (sb.pending_draft_export is pending and message and activity.chat_turn.get() == current
                    and current != pending["turn"] and message["role"] == "user"
                    and message["session_id"] == pending["chat"] == browser_draft.owner()
                    and message["content"].strip() == request.strip()
                    and 0 <= time.monotonic() - pending["created"] <= browser_draft.TTL)
        except Exception:
            return False

    if not authorized():
        yield {"type":"content", "content":"I couldn't verify the draft request in this chat. No file was created."}
        return
    if (not target or target.parent != pending["directory"] or os.path.lexists(target)
            or target.name.casefold() == pending["original"].casefold()):
        yield {"type":"content", "content":"Choose a new CSV or JSON filename in the original folder."}
        return
    checkpoint = pending["checkpoint"]
    async with browser_draft.export_guard(sb, checkpoint) as fields:
        valid = fields and sb.pending_draft_export is pending
    if not valid:
        yield {"type":"content", "content":"I couldn't confirm the same open draft. No file was created."}
        return

    async def scoped(name, args):
        if name == "computer_write_file":
            async with browser_draft.export_guard(sb, checkpoint) as fresh:
                if (not fresh or fresh != fields or not authorized()
                        or destination(workspace, target.name) != target):
                    return {"success":False, "draft_changed":True}
                sb.pending_draft_export = None
                return await execute(name, args, active_workspace_path=str(target.parent))
        return await execute(name, args, active_workspace_path=str(target.parent))

    async for event in deliver(target, fields, scoped):
        if event["type"] in ("file_verified", "file_failed"):
            yield {"type":"content", "content":event["content"]}
        else:
            yield event


async def deliver(target, fields, execute):
    """Only the final file_verified event is proof of the requested artifact."""
    body = serialize(fields, target.name)
    if not body:
        yield {"type": "file_failed", "content": "I couldn't verify safe, complete form values to save."}
        return
    async for event in deliver_body(target, body, execute, f"{len(fields)} fields", "draft"):
        yield event


async def deliver_body(target, body, execute, description, prefix):
    """Create a new workspace file and verify both its bytes and its content."""
    expected = hashlib.sha256(body.encode("utf8")).hexdigest()
    from app.agent.record_export import transient_read
    op, retries = "write", 0
    while True:
        try:
            stable = target.parent.resolve(strict=True) == target.parent and not target.is_symlink()
        except (OSError, RuntimeError):
            stable = False
        if not stable or (op == "write" and os.path.lexists(target)):
            yield {"type": "file_failed", "conflict": stable and op == "write", "content": f"{target.name} already exists or its path changed. I stopped the file step."}
            return
        name = f"computer_{op}_file"
        cid = f"{prefix}_{op}" + (f"_{retries}" if retries else "")
        args = {"filepath": target.name}
        if op == "write":
            args.update(content=body, create_only=True)
        else:
            args.update(verify_bytes=True)
        yield {"type": "tool_call", "id": cid, "name": name, "args": {"filepath": target.name}}
        try:
            result = await obs.execute_tool(name, args, cid, execute)
            ok = (isinstance(result, dict) and result.get("success") is True and
                  not any(result.get(k) for k in ("refused", "error", "needs_approval", "is_truncated", "sliced_range"))
                  and Path(result.get("filepath") or "") == target and not target.is_symlink()
                  and target.resolve(strict=True) == target and result.get("sha256") == expected
                  and (result.get("verified_on_disk") is True if op == "write" else result.get("content") == body))
        except Exception:
            result, ok = {}, False
        summary = ("File created" if op == "write" else "File reopened and verified") if ok else f"Unverified {op}"
        yield {"type": "tool_result", "id": cid, "name": name, "summary": summary,
               "data": {"success": ok, "filepath": str(target), "sha256": expected if ok else None}}
        if not ok:
            if op == "read" and retries < 2 and transient_read(result):
                retries += 1
                yield {"type": "status", "content": f"Retrying the read of {target.name} ({retries}/2)…"}
                await asyncio.sleep(0.25 * retries)
                continue
            if isinstance(result, dict) and result.get("draft_changed"):
                yield {"type": "file_failed", "draft_changed": True, "content": "I couldn't confirm the same open draft before saving. No file was created."}
                return
            if isinstance(result, dict) and result.get("needs_approval"):
                yield {"type": "approval_hold", "data": result}
            yield {"type": "file_failed", "content": f"I couldn't verify the {op} of {target.name}. Check it before retrying."}
            return
        if op == "read":
            break
        op = "read"
    yield {"type": "file_verified", "content": f"Saved and reopened {target.name}. All {description} matched."}
