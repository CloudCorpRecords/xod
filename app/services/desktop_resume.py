"""Resume only a server-recorded mouse takeover in this conversation."""
import json
import re
from contextlib import closing
from app.services.storage import get_db_connection

CONTINUE = re.compile(r"(?:please\s+)?(?:continue|resume|keep going|carry on|pick up where you left off)(?: please)?[.!]?", re.I)
TAKEOVER = "You moved the mouse, so Xod stopped: you've taken over."


def command(content):
    """Accept text-only chat parts without treating attachments as a resume."""
    if isinstance(content, list) and len(content)==1 and isinstance(content[0],dict) and content[0].get("type")=="text":
        content=content[0].get("text")
    if not isinstance(content,str):
        return False
    text=re.sub(r"^(?:ok(?:ay)?|alright)[,\s]+","",content.strip(),flags=re.I)
    return bool(CONTINUE.fullmatch(text))


def retry(saved, turn):
    if saved and saved.get("takeover_reply") and turn:
        return dict(type="desktop_retry",turn=turn,reply=saved["takeover_reply"])


def still_current(saved, turn):
    """A later chat message supersedes a resume while its screen is being checked."""
    if not turn or saved.get("resume_turn") != turn:
        return False
    with closing(get_db_connection()) as db:
        latest=db.execute("""SELECT id FROM messages WHERE session_id=?
                             ORDER BY created_at DESC,rowid DESC LIMIT 1""",(saved["owner"],)).fetchone()
        return bool(latest and latest[0]==turn)


def _events(raw):
    try:
        events=json.loads(raw or "[]")
    except ValueError:
        return None
    if isinstance(events,list) and all(isinstance(event,dict) for event in events):
        return events


def lookup(sid, turn, text):
    if not sid or not turn or not command(text):
        return
    with closing(get_db_connection()) as db:
        rows = db.execute("""SELECT id,role,substr(content,1,160),tool_events FROM messages
                             WHERE session_id=? ORDER BY created_at DESC,rowid DESC LIMIT 11""", (sid,)).fetchall()
        if not rows or rows[0][0] != turn or rows[0][1]!="user":
            return
        stored=text if isinstance(text,str) else json.dumps(text)
        if len(stored)>160 or rows[0][2]!=stored:
            return
        for reply, request in zip(rows[1::2], rows[2::2]):
            if reply[1] != "assistant" or request[1] != "user":
                return
            events=_events(reply[3])
            if events is None:
                return
            if len(events)==1 and events[0].get("type")=="desktop_retry":
                # Jump directly to the original interrupted result. Repeated
                # setup failures must not push it out of the history window.
                marker=events[0]
                if marker.get("turn")!=request[0] or not isinstance(marker.get("reply"),str):
                    return
                source=db.execute("""SELECT id,role,'',tool_events FROM messages
                    WHERE session_id=? AND rowid <= (SELECT rowid FROM messages WHERE id=? AND session_id=?)
                    ORDER BY rowid DESC LIMIT 2""",(sid,marker["reply"],sid)).fetchall()
                if (len(source)!=2 or source[0][0]!=marker["reply"]
                        or source[0][1]!="assistant" or source[1][1]!="user"):
                    return
                reply,request=source
                events=_events(reply[3])
                if events is None:
                    return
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
            if not isinstance(data,dict) or not isinstance(call.get("args"),dict):
                return
            goal = call["args"].get("goal")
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
            return dict(goal=goal, takeover_reply=reply[0], owner=sid, resume_turn=turn,
                        surface=data.get("surface") or named_surface(goal) or "your browser",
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
