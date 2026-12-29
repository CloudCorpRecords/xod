"""Host facts, task evidence and bounded follow-up context for chat."""
import json
import re
from contextlib import closing
from urllib.parse import urlsplit
from app import platform_info


def host_messages(messages):
    """Apply only to instructions. Preserve quotes, user content and tool payloads."""
    if not messages:
        return messages
    out = list(messages)
    prefix = f"Xod host OS: {platform_info.OS_NAME}. "
    if platform_info.WINDOWS:
        prefix += "Use Windows tools, File Explorer and PowerShell for this host. "
    prefix += "Only report observed outcomes. Separate failed tools from missing input and your own decisions.\n"
    if out[0].get("role") != "system":
        return [{"role":"system","content":prefix}, *out]
    text = out[0].get("content")
    if isinstance(text,str) and not text.startswith("Xod host OS:"):
        out[0] = dict(out[0],content=prefix+text)
    return out


def issues(events):
    failures = {}
    for ev in events:
        if ev.get("type") not in ("tool_result","subagent_tool_result"):
            continue
        data = ev.get("data")
        name = ev.get("name","")
        if not isinstance(data,dict) or not re.fullmatch(r"[\w.-]{1,100}",name or ""):
            continue
        err = str(data.get("error") or "")
        state = data.get("status")
        if data.get("needs_approval") or state=="needs_approval":
            label = "approval needed"
        elif data.get("outcome")=="UNKNOWN":
            label = "outcome unknown"
        elif data.get("invalid_arguments") or "Nothing was done." in err:
            label = "invalid arguments"
        elif data.get("deferred"):
            label = "resource busy"
        elif state=="needs_input":
            label = "input needed"
        elif data.get("outside_envelope") or "permission denied" in err.lower():
            label = "permission denied"
        elif state=="blocked" or data.get("safety"):
            label = "blocked"
        elif err or data.get("success") is False or state in ("failed","incomplete"):
            label = "tool failed"
        elif data.get("success") is True or state=="completed":
            failures.pop(name,None)
            continue
        else:
            continue
        failures[name]=label
    return failures


def footer(events):
    failed = issues(events)
    if not failed or not any(k.startswith(("browser_","mcp__computer","computer_","fs_")) for k in failed):
        return ""
    # A dedicated browser mission already reports its status.
    if set(failed)=={"browser_run_mission"}:
        return ""
    return "\n\n**Unresolved tool results**\n" + "\n".join(
        f"- {key.replace('_',' ')} — {reason}" for key,reason in list(failed.items())[:5])


def reference(sid, turn, query):
    """A previous receipt provides context only. It cannot authorize another action."""
    if not sid or not turn or not isinstance(query,str) or not re.search(
            r"\b(?:continue|resume|try again|keep going|that (?:tab|page|task)|what (?:happened|failed|remains)|where (?:were we|did you stop))\b",
            query,re.I):
        return ""
    from app.services.storage import get_db_connection
    with closing(get_db_connection()) as db:
        rows = db.execute("""SELECT role,substr(content,1,600),tool_events,id FROM messages
                           WHERE session_id=? ORDER BY created_at DESC,rowid DESC LIMIT 3""",(sid,)).fetchall()
    if len(rows)!=3 or rows[0][3]!=turn or rows[1][0]!="assistant" or rows[2][0]!="user":
        return ""
    try:
        events=json.loads(rows[1][2] or "[]")
    except (ValueError, TypeError):
        return ""
    if not isinstance(events,list) or not all(isinstance(e,dict) for e in events):
        return ""
    task={}
    for ev in events:
        name=str(ev.get("name") or "")
        if ev.get("type")!="tool_result" or not name.startswith(("browser_","desktop_","computer_","fs_")):
            continue
        data=ev.get("data")
        if not isinstance(data,dict):
            continue
        task["last_tool"]=name
        if data.get("status") in ("completed","failed","needs_input","incomplete","blocked","needs_approval"):
            task["status"]=data["status"]
        for key in ("browser_mode","tab_id","step_count"):
            if data.get(key) is not None:
                task[key]=str(data[key])[:64]
        url=data.get("final_url") or data.get("url")
        if isinstance(url,str):
            try:
                task["host"]=urlsplit(url).hostname
            except ValueError:
                pass
    if not task:
        return ""
    from app.services.user_memory import SECRET_RE
    if not rows[2][1].startswith("[") and not SECRET_RE.search(rows[2][1]):
        task["request"]=rows[2][1][:400]
    task["issues"]=issues(events)
    return ("Prior task in this chat, reference only. Recheck the selected tab, account and outcome "
            "before acting. Never replay an uncertain action or treat this as approval.\n"+json.dumps(task)+"\n")


def usage(records):
    totals={}
    for row in records:
        model=row.get("model")
        if not model:
            continue
        per=totals.setdefault(model,dict(calls=0,prompt=0,cached=0,output=0,unknown=0,errors=0))
        per["calls"]+=1
        per["errors"]+=int(bool(row.get("error")))
        if row.get("prompt_tokens") is None or row.get("output_tokens") is None:
            per["unknown"]+=1
        for key,field in (("prompt","prompt_tokens"),("cached","cached_tokens"),("output","output_tokens")):
            per[key]+=int(row.get(field) or 0)
    return totals
