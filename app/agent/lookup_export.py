"""Export a contiguous series of Chrome lookup results, with visited sources."""
import asyncio
import csv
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


def collect(sid, turn, request):
    """Follow exact parent turns. Missing or partial records invalidate the whole export."""
    if not sid or not turn or not REQUEST.fullmatch(request):
        return
    with closing(storage.get_db_connection()) as db:
        messages = db.execute("""SELECT id,role,substr(content,1,1024),
            CASE WHEN role='assistant' AND json_valid(tool_events) THEN
              (SELECT json_group_array(json_object(
                'tool',json_extract(value,'$.name'),'status',json_extract(value,'$.data.status'),
                'owner',json_extract(value,'$.data.chat_owner'),'mode',json_extract(value,'$.data.browser_mode'),
                'goal',substr(json_extract(value,'$.data.goal'),1,801),
                'answer',substr(json_extract(value,'$.data.final_answer'),1,4097),
                'proof',json_extract(value,'$.data.chrome_followup')))
               FROM json_each(tool_events) WHERE json_extract(value,'$.type')='tool_result')
            END FROM messages WHERE session_id=? ORDER BY created_at DESC,rowid DESC LIMIT 41""", (sid,)).fetchall()
    if not messages or messages[0][0] != turn or messages[0][1] != "user" or messages[0][2].strip() != request:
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


async def stream(request, name, workspace, execute):
    sid, turn = browser_draft.owner(), activity.chat_turn.get()
    command = REQUEST.fullmatch(request)
    if not command or command[1] != name:
        yield {"type":"content", "content":"The requested destination changed. No file was created."}
        return
    try:
        rows = await asyncio.to_thread(collect, sid, turn, request)
    except (KeyError, TypeError, ValueError):
        rows = None
    target = browser_export.destination(workspace, name)
    body = encode(rows) if rows else None
    if not body or not target:
        message = ("I couldn't verify a complete set of recent browser answers and source links in this chat."
                   if not body else "Select a workspace and use a simple CSV filename.")
        yield {"type":"content", "content":message + " No file was created."}
        return

    async def scoped(tool, args):
        if not browser_export.permitted(tool, args, workspace, target):
            return {"success":False}
        if tool == "computer_write_file" and await asyncio.to_thread(collect, sid, turn, request) != rows:
            return {"success":False}
        return await execute(tool, args, active_workspace_path=str(target.parent))

    async for event in browser_export.deliver_body(target, body, scoped, f"{len(rows)} research results", "lookup"):
        if event["type"] in ("file_verified", "file_failed"):
            yield {"type":"content", "content":event["content"]}
        else:
            yield event
