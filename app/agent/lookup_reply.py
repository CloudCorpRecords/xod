"""Resolve a short answer only against an outstanding, server-recorded question."""
from contextlib import closing
import hashlib
import json
import logging
import os
from pathlib import Path
import re
import sqlite3
import time

from app.agent.tabular_evidence import lookup_question
from app.services import activity, storage

logger = logging.getLogger(__name__)
TTL = 1800
_REPLY = re.compile(r"(?:(?:use|try|check|look up|it's|it’s|it is)\s+)?#?([\w-]{1,100})[.!]?", re.I)
_FIELD = r"[a-z][\w-]{0,47}"
_COLUMNS = re.compile(
    rf"(?:(?:(?:please )?use +)?({_FIELD})|(?:(?:please )?use +)?({_FIELD})(?:, *| +and +| +by +)({_FIELD})|"
    rf"sum +({_FIELD}) +by +({_FIELD}))[.!]?", re.I)


def _folder(workspace):
    if not workspace or not Path(workspace).is_absolute():
        return None
    try:
        path = Path(workspace).resolve(strict=True)
        if not path.is_dir():
            return None
        stat = path.stat()
        return hashlib.sha256(os.fsencode(os.path.normcase(path)) +
                              f"/{stat.st_dev}/{stat.st_ino}".encode()).hexdigest()
    except (OSError, RuntimeError, ValueError):
        return None


def _digest(text):
    return hashlib.sha256(text.strip().encode("utf8")).hexdigest()


def bind_question(event, prompt, resolved):
    """Bind a filename-free request to both the actual prompt and the selected inputs."""
    if event.get("request") != _digest(resolved):
        return event
    return {**event, "request": _digest(prompt), "resolved_request": _digest(resolved)}


def receipt(workspace, goal):
    """Stored with the assistant message. No raw directory, field values or table contents."""
    folder = _folder(workspace)
    turn = activity.chat_turn.get()
    if turn and folder:
        return {"type": "lookup_clarification", "turn": turn, "folder": folder, "request": _digest(goal)}


def resolve(text, workspace):
    """Return (worker job, explanation). Ignore transcript metadata sent by the client."""
    origin = str(activity.origin.get() or "")
    turn = activity.chat_turn.get()
    match = _REPLY.fullmatch(text.strip())
    columns = _COLUMNS.fullmatch(text.strip())
    from app.agent.reconciliation import _FILE
    retry = re.fullmatch(r"(?:please )?(?:retry (?:the )?comparison|try again|retry)[.!?]?", text.strip(), re.I)
    replace = re.fullmatch(rf"(?:please )?(?:use|try) ({_FILE})(?: instead)?[.!?]?", text.strip(), re.I)
    selection = ()
    if columns:
        from app.agent.reconciliation import is_comparison_column
        selection = tuple(v.casefold() for v in columns.groups() if v)
        if not all(map(is_comparison_column, selection)):
            selection = ()
    from app.agent import record_lookup
    short = record_lookup.reply_value(text)
    if not turn or not origin.startswith("chat:") or not (match or selection or retry or replace or short):
        return None, None
    value = match[1] if match else ""
    if match and not re.search(r"\d", value) and (
            match.start(1) == 0 or value.lower() in {"again", "cancel", "stop", "it", "that", "this", "instead"}):
        match = None
        if not (selection or retry or replace or short):
            return None, None
    try:
        with closing(storage.get_db_connection()) as db:
            rows = db.execute(
                "SELECT id,role,CASE WHEN role='user' THEN substr(content,1,701) END AS content, "
                "CASE WHEN role='assistant' THEN tool_events END AS tool_events,created_at "
                "FROM messages WHERE session_id=? ORDER BY rowid DESC LIMIT 3", (origin[5:],)).fetchall()
        if len(rows) != 3:
            return None, None
        current, question, request = rows
        if (current["id"] != turn or current["role"] != "user" or current["content"].strip() != text.strip()
                or question["role"] != "assistant" or request["role"] != "user"):
            return None, None
        receipts = [e for e in json.loads(question["tool_events"] or "[]")
                    if isinstance(e, dict) and e.get("type") == "lookup_clarification"]
        if len(receipts) != 1 or receipts[0].get("turn") != request["id"]:
            return None, None
        hashes = receipts[0].get("comparison_sources")
        repair = receipts[0].get("comparison_repair")
        field = receipts[0].get("record_field")
        if field is not None:
            if not short or repair is not None or hashes is not None:
                return None, None
        elif repair is not None:
            if not (retry or replace):
                return None, None
        elif (hashes is None and not match) or (hashes is not None and not selection):
            return None, None
        if len(request["content"]) > 700 or receipts[0].get("request") != _digest(request["content"]):
            return None, "The original question changed. Please repeat the lookup with the filenames."
        if not 0 <= time.time() - question["created_at"] <= TTL:
            return None, "That lookup has expired. Please ask again with the filenames."
        folder = _folder(workspace)
        if not folder or receipts[0].get("folder") != folder:
            return None, "The workspace changed. Please ask again in the original folder."
        if "resolved_request" in receipts[0]:
            from app.agent.workspace_question import resolve as infer
            resolved, _ = infer(request["content"], workspace)
            if not resolved or _digest(resolved) != receipts[0]["resolved_request"]:
                return None, "The file selection changed. Please repeat the question with the filenames."
            request = {**dict(request), "content": resolved}
        if field is not None:
            return record_lookup.resume(request["content"], field, receipts[0].get("record_digest"), short)
        if repair is not None:
            if isinstance(repair, dict) and "draft_ledger" in repair:
                from app.agent.draft_compare import repair_job
                if hashes is not None:
                    return None, "Please repeat the comparison with both filenames."
                return repair_job(request, workspace, repair, replace[1] if replace else None)
            from app.agent.reconciliation import question
            original = request["content"]
            task = question(original)
            invalid = "Please repeat the comparison with two distinct filenames."
            if (not task or task.error or hashes is not None or not isinstance(repair, dict)
                    or type(repair.get("index")) is not int or repair["index"] not in (0, 1)
                    or not isinstance(repair.get("sha256"), str)
                    or not re.fullmatch("[a-f0-9]{64}", repair["sha256"])):
                return None, invalid
            index = repair["index"]
            if replace:
                old = task.inputs[index]
                start = original.find(old) if index == 0 else original.rfind(old)
                if start < 0:
                    return None, invalid
                corrected = original[:start] + replace[1] + original[start + len(old):]
                updated = question(corrected)
                if (not updated or updated.error or updated.inputs[index] != replace[1]
                        or updated.inputs[1-index] != task.inputs[1-index]):
                    return None, invalid
                task, original = updated, corrected
            task.retained = (1-index, repair["sha256"])
            return {"goal": original, "kind": "computer", "comparison_reply": task, "reply_text": text}, None
        if hashes is not None:
            from app.agent.reconciliation import question
            goal = receipts[0].get("comparison_goal", request["content"])
            task = question(goal)
            if (not task or task.error or not isinstance(hashes, list) or len(hashes) != 2
                    or not all(isinstance(h, str) and re.fullmatch("[a-f0-9]{64}", h) for h in hashes)):
                return None, "Please repeat the comparison with both filenames."
            task.selection = selection
            task.expected_sources = hashes
            return {"goal": goal, "kind": "computer", "comparison_reply": task}, None
        original = lookup_question(request["content"])
        if not original or not original.get("clarify"):
            return None, None
        field, key = original["clarify"]
        query = f"Get the {field} for {key} {value} using " + ", ".join(original["files"])
        plan = lookup_question(query)
        if not plan or plan["files"] != original["files"] or plan.get("clarify"):
            return None, "Please repeat the question with the full reference and filenames."
        return {"goal": query, "kind": "computer", "lookup_request": plan}, None
    except (OSError, ValueError, TypeError, KeyError, AttributeError, RuntimeError, sqlite3.Error):
        logger.warning("Unable to validate a pending lookup", exc_info=True)
        return None, None
