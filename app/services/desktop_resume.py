"""Resume only a server-recorded mouse takeover in this conversation."""
import json
import re
from contextlib import closing
from app.services.storage import get_db_connection

CONTINUE = re.compile(r"(?:please\s+)?(?:continue|resume|keep going|carry on|pick up where you left off)(?: please)?[.!]?", re.I)
TAKEOVER = "You moved the mouse, so Xod stopped: you've taken over."


def lookup(sid, turn, text):
    if not sid or not turn or not CONTINUE.fullmatch(text.strip()):
        return
    with closing(get_db_connection()) as db:
        rows = db.execute("""SELECT id,role,substr(content,1,160),tool_events FROM messages
                             WHERE session_id=? ORDER BY created_at DESC,rowid DESC LIMIT 11""", (sid,)).fetchall()
        if not rows or rows[0][0] != turn:
            return
        for reply, request in zip(rows[1::2], rows[2::2]):
            if reply[1] != "assistant" or request[1] != "user":
                return
            events = json.loads(reply[3] or "[]")
            # Older versions answered 'continue' with a clarification and no tool calls.
            if not events and CONTINUE.fullmatch(request[2].strip()) and "?" in reply[2]:
                continue
            if len(events) != 2:
                return
            call, result = events
            if not (call.get("name") == result.get("name") == "desktop_task" and
                    call.get("type") == "tool_call" and result.get("type") == "tool_result" and
                    call.get("id") == result.get("id") == "surface_1"):
                return
            data = result.get("data") or {}
            goal = (call.get("args") or {}).get("goal")
            if not (data.get("stopped") and str(data.get("error")).startswith(TAKEOVER) and goal):
                return
            original = data.get("original_turn") or request[0]
            row = db.execute("SELECT content FROM messages WHERE id=? AND session_id=? AND role='user'",
                             (original,sid)).fetchone()
            if not row:
                return
            content = row[0]
            if content.startswith("["):
                try:
                    parts = json.loads(content)
                    if isinstance(parts,list) and all(isinstance(p,dict) for p in parts):
                        content = parts
                except ValueError:
                    pass
            from app.services.browser_ops import named_surface
            return dict(goal=goal, surface=data.get("surface") or named_surface(goal) or "your browser",
                        original_turn=original, content=content, count=data.get("count",0),
                        actions=data.get("recent_actions",[]))


def reminder(saved):
    if not saved:
        return ""
    return ("Resuming after mouse takeover. Previous steps recorded: " + str(saved["count"]) +
            ". Recent action types: " + ", ".join(saved["actions"]) +
            ". Check the current screen, account and progress first. Do not replay previous actions. "
            "If a submission may have occurred, verify it or ask before proceeding. "
            "Continue is not approval to submit, send or pay.\n")
