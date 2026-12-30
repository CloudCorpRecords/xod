"""Export a contiguous series of Chrome lookup results, with visited sources."""
import asyncio
import csv
import hashlib
import os
from contextlib import closing
import io
import json
import re
import time
from urllib.parse import urlsplit

from app.agent import browser_export
from app.services import activity, browser_choice, browser_draft, storage

REQUEST = re.compile(
    r"(?:(?:please|can you|could you) )?(?:save|export|put) (?:those|these|the|our|all (?:those|these|the)) "
    r"(?:results|lookups|findings|answers)(?:,? (?:with|including) (?:the )?(?:source links|sources|links|urls))?"
    r" (?:as|to|in|into) (.+?\.csv)(?: (?:with|including) (?:source links|sources|links|urls))?[.!]?", re.I)


RENAME = re.compile(
    r"(?:(?:actually|please|ok|okay)[, ]+)?(?:(?:call (?:it|the file)|name (?:it|the file)|"
    r"save (?:it|them) as|use|try|export (?:it|them) as) )?(\S{1,180}\.csv)(?: instead)?[.!]?", re.I)


def pending():
    """Only a server-issued retry from the immediately previous turn can resume a write."""
    sid, turn = browser_draft.owner(), activity.chat_turn.get()
    if not sid or not turn:
        return
    with closing(storage.get_db_connection()) as db:
        rows = db.execute("""SELECT id,role,
                (SELECT value FROM json_each(CASE WHEN json_valid(tool_events) THEN tool_events ELSE '[]' END)
                 WHERE type='object' AND json_extract(value,'$.type')='lookup_export_retry' LIMIT 1)
                FROM messages WHERE session_id=? ORDER BY created_at DESC,rowid DESC LIMIT 3""",
                (sid,)).fetchall()
    if (len(rows) == 3 and rows[0][0] == turn and [r[1] for r in rows] == ["user","assistant","user"]
            and rows[1][2]):
        marker = json.loads(rows[1][2])
        if marker.get("turn") == rows[2][0] and marker.get("owner") == sid:
            return marker


def _digest(value):
    return hashlib.sha256(value.encode("utf8")).hexdigest()


def _folder(workspace):
    target = browser_export.destination(workspace, "research.csv")
    return _digest(os.path.normcase(str(target.parent))) if target else None


def source(url):
    """Keep credentials, query strings, local documents and fragments out of the record."""
    try:
        p = urlsplit(url)
        if (p.scheme == "https" and p.hostname and "." in p.hostname and not p.username and "@" not in p.netloc
                and not p.query and not p.fragment and len(url) <= 1024 and not re.search(r"[\s\\]", url)):
            return url
    except (ValueError, TypeError):
        pass


def recent():
    """Leave unrelated CSV requests with the usual file worker."""
    sid = browser_draft.owner()
    with closing(storage.get_db_connection()) as db:
        row = db.execute("""SELECT EXISTS(
            SELECT 1 FROM json_each(CASE WHEN json_valid(tool_events) THEN tool_events ELSE '[]' END)
            WHERE json_extract(value,'$.name')='browser_run_mission')
            FROM messages WHERE session_id=? AND role='assistant'
            ORDER BY created_at DESC,rowid DESC LIMIT 1""", (sid,)).fetchone()
        return bool(row and row[0])


def collect(sid, turn, request, retry=None):
    """Follow exact parent turns. Missing or partial records invalidate the whole export."""
    if not sid or not turn:
        return
    origin = turn
    if retry:
        if (pending() != retry or not 0 <= time.time() - retry["at"] < 900
                or not (REQUEST.fullmatch(request) or RENAME.fullmatch(request))):
            return
        origin = retry["origin"]
    with closing(storage.get_db_connection()) as db:
        current = db.execute("""SELECT id,role,content FROM messages WHERE session_id=?
                                ORDER BY created_at DESC,rowid DESC LIMIT 1""", (sid,)).fetchone()
        if not current or current[0] != turn or current[1] != "user" or current[2].strip() != request:
            return
        messages = db.execute("""SELECT id,role,substr(content,1,1024),
            CASE WHEN role='assistant' AND json_valid(tool_events) THEN
              (SELECT json_group_array(json_object(
                'tool',json_extract(value,'$.name'),'status',json_extract(value,'$.data.status'),
                'owner',json_extract(value,'$.data.chat_owner'),'mode',json_extract(value,'$.data.browser_mode'),
                'goal',substr(json_extract(value,'$.data.goal'),1,801),
                'answer',substr(json_extract(value,'$.data.final_answer'),1,4097),
                'proof',json_extract(value,'$.data.chrome_followup')))
               FROM json_each(tool_events) WHERE json_extract(value,'$.type')='tool_result')
            END FROM messages WHERE session_id=? AND rowid <=
                (SELECT rowid FROM messages WHERE session_id=? AND id=?)
            ORDER BY created_at DESC,rowid DESC LIMIT 41""", (sid,sid,origin)).fetchall()
    if (not messages or messages[0][0] != origin or messages[0][1] != "user"
            or not REQUEST.fullmatch(messages[0][2].strip())):
        return
    rows = []
    expected = None
    for i in range(1, len(messages)-1, 2):
        reply, user = messages[i:i+2]
        if reply[1] != "assistant" or user[1] != "user" or (expected and user[0] != expected):
            return
        events = json.loads(reply[3] or "[]")
        if len(events) != 1:
            return
        event = events[0]
        proof = event["proof"] or {}
        if (event["tool"] != "browser_run_mission" or event["status"] != "completed"
                or event["mode"] != "user_chrome" or event["owner"] != sid
                or proof.get("turn") != user[0] or not all(re.fullmatch("[0-9a-f]{64}", proof.get(k) or "")
                                                    for k in ("document", "stamp"))
                or not 0 <= time.time() - proof["at"] <= 3600):
            return
        link = source(proof.get("lookup_url"))
        match = browser_choice._LOOKUP.search(event["goal"] or "")
        answer = (event["answer"] or "").strip()
        if not match or not link or not answer or len(answer) > 4096:
            return
        rows.append((match["topic"], answer, link))
        expected = proof.get("lookup_parent")
        if not expected:
            return rows[::-1]


def encode(rows):
    buf = io.StringIO()
    writer = csv.writer(buf, lineterminator="\r\n")
    writer.writerow(["Topic", "Answer", "Source"])
    for row in rows:
        if any("\0" in s or s.lstrip().startswith(("=", "+", "-", "@")) for s in row):
            return None
        writer.writerow(row)
    return buf.getvalue()


async def stream(request, name, workspace, execute, *, retry=None):
    sid, turn = browser_draft.owner(), activity.chat_turn.get()
    command = REQUEST.fullmatch(request) or (retry and RENAME.fullmatch(request))
    if not command or command[1] != name:
        yield {"type":"content", "content":"The requested destination changed. No file was created."}
        return
    folder = _folder(workspace)
    if retry and retry.get("folder") and folder != retry["folder"]:
        yield {"type":"content", "content":"The workspace changed. I left both folders untouched."}
        return
    try:
        rows = await asyncio.to_thread(collect, sid, turn, request, retry)
    except (KeyError, TypeError, ValueError):
        rows = None
    target = browser_export.destination(workspace, name)
    body = encode(rows) if rows else None
    if not body or (retry and _digest(body) != retry.get("digest")):
        yield {"type":"content", "content":"I couldn't verify the original browser results and source links. No file was created."}
        return

    def pause():
        return dict(type="lookup_export_retry", owner=sid, turn=turn, digest=_digest(body), folder=folder,
                    origin=retry["origin"] if retry else turn, at=retry["at"] if retry else time.time())

    hint = ' Give me a new name, for example “call it comparison.csv instead”.'
    if not target:
        yield pause()
        yield {"type":"content", "content":"Select a workspace and use a simple CSV filename. No file was created." + hint}
        return

    async def scoped(tool, args):
        if not browser_export.permitted(tool, args, workspace, target):
            return {"success":False}
        if tool == "computer_write_file" and await asyncio.to_thread(collect, sid, turn, request, retry) != rows:
            return {"success":False}
        return await execute(tool, args, active_workspace_path=str(target.parent))

    async for event in browser_export.deliver_body(target, body, scoped, f"{len(rows)} research results", "lookup"):
        if event["type"] in ("file_verified", "file_failed"):
            if event.get("conflict"):
                yield pause()
                yield {"type":"content", "content":event["content"] + hint}
            else:
                yield {"type":"content", "content":event["content"]}
        else:
            yield event
