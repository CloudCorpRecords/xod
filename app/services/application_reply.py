"""Bind a draft answer to one server-recorded chat question and one live control."""
import asyncio
from contextlib import closing
import re
import time

from app.services import activity, browser_approval, storage, surface_policy


async def stage(sb, mission, questions, previous=None):
    if not questions:
        return
    label, index = questions[0]
    owner = str(activity.origin.get() or "")
    turn = activity.chat_turn.get()
    if not owner.startswith("chat:") or not turn or type(index) is not int:
        return
    try:
        target = await asyncio.wait_for(browser_approval._check(sb, index, field={"label": label}), 5)
    except Exception:
        return
    if not target or (previous and any(target[k] != previous[k] for k in ("tab", "url", "loader"))):
        return
    sb.application_question = (owner, turn, mission, label, target, time.monotonic() + 600, questions[1:])
    return f'What should I enter for “{label}”? You can reply with Use "your answer".'


def _answer(text, label):
    if not text or len(text) > 500 or not text.isprintable():
        return
    explicit = re.fullmatch(r'(?:please )?(?:use|put|enter|type) ["“](.+?)["”][.!]?', text, re.I)
    if explicit:
        return explicit[1]
    if re.fullmatch(r"\d{1,5}", text) and re.search(r"\b(years|months|days|weeks|hours|how many)\b", label, re.I):
        return text
    if re.search(r"authori[sz]|eligible|right to work", label, re.I) and re.fullmatch(
            r"I(?: am|['’]m) (?:not )?(?:legally )?(?:authori[sz]ed|eligible) to work"
            r"(?: in [\w .'’-]{1,70})?\.?", text, re.I):
        return text


def _adjacent(owner, turn, text, label):
    with closing(storage.get_db_connection()) as db:
        rows = db.execute("SELECT id,role,content FROM messages WHERE session_id=? "
                          "ORDER BY rowid DESC LIMIT 3", (owner[5:],)).fetchall()
    return (len(rows) == 3 and rows[0]["id"] == activity.chat_turn.get()
            and rows[0]["role"] == "user" and rows[0]["content"].strip() == text
            and rows[1]["role"] == "assistant" and f'“{label}”' in rows[1]["content"]
            and rows[2]["role"] == "user" and rows[2]["id"] == turn)


def is_form_answer(query):
    """Keep one-off answers out of automatic profile extraction."""
    from app.services.browser_sandbox import browser_sandbox_service as sb
    pending = getattr(sb, "application_question", None)
    return bool(pending and pending[0] == activity.origin.get() and _answer(query.strip(), pending[3]))


async def consume(query):
    from app.services.browser_sandbox import browser_sandbox_service as sb
    pending = getattr(sb, "application_question", None)
    if not pending or pending[0] != activity.origin.get():
        return
    owner, turn, mission, label, target, expires, remaining = pending
    text = query.strip()
    value = _answer(text, label)
    if not value:
        return
    stop = "I couldn't verify the original field. Please check the draft before continuing."
    async with sb._mission_lock:
        if sb.application_question is not pending:
            return stop
        sb.application_question = None
        try:
            if not _adjacent(owner, turn, text, label):
                return
            if (sb.latest_mission is not mission or mission["status"] != "needs_input"
                    or time.monotonic() >= expires or sb.pending_submit or sb.claimed_tab_id
                    or surface_policy.check_browser_allowed(target["url"], sb.browser_mode)):
                return stop
            ok = await asyncio.wait_for(browser_approval._check(
                sb, target["index"], target, field={"label": label, "value": value}), 6)
            if not ok:
                return stop
        except Exception:
            return stop
        followup = await stage(sb, mission, remaining, target) or "Please review it."
        message = f"I filled “{label}” in the same draft. {followup} Nothing was submitted."
        mission.update(final_answer=message)
        return message
