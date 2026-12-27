"""Bind a draft answer to one server-recorded chat question and one live control."""
import asyncio
from contextlib import closing
import re
import secrets
import time

from app.services import activity, browser_approval, job_context, storage, surface_policy

# Task rows carry only the opaque id. A restart cannot replay a field write.
_tasks = {}

_PREFERENCES = {"preferred schedule": "preferred_schedule", "preferred work schedule": "preferred_schedule",
                "preferred employment type": "preferred_employment_type",
                "preferred work arrangement": "preferred_work_arrangement"}


async def stage(sb, mission, questions, previous=None):
    if not questions:
        return
    label, index = questions[0]
    owner = str(activity.origin.get() or "")
    turn = activity.chat_turn.get()
    task = owner.startswith("task:")
    if (not task and (not owner.startswith("chat:") or not turn)) or type(index) is not int:
        return
    try:
        target = await asyncio.wait_for(browser_approval._check(sb, index, field={"label": label, "followup": previous is not None}), 5)
    except Exception:
        return
    if not target or (previous and any(target[k] != previous[k] for k in ("tab", "url", "loader"))):
        return
    key = _PREFERENCES.get(label.strip(" *").casefold())
    if target.get("choices") and key and key not in mission.get("application_sources", {}):
        from app.services.browser_sandbox import load_user_profile
        profile = load_user_profile()
        extra, sources = await asyncio.to_thread(job_context.collect, profile, mission["goal"])
        preference = (profile.get(key) or extra.get(key) or "")
        matching = [c for c in target["choices"] if c.casefold() == str(preference).casefold()]
        if len(matching) == 1 and not sb.pending_submit and not sb._mission_steers and not (
                surface_policy.check_browser_allowed(target["url"], sb.browser_mode)):
            try:
                ok = await asyncio.wait_for(browser_approval._check(
                    sb, index, target, field={"label": label, "value": matching[0]}), 6)
            except Exception:
                ok = False
            if not ok:
                return f'Please check “{label}” on the draft. I could not verify the selection.'
            source = sources.get(key, "your profile")
            mission.setdefault("application_sources", {})[key] = source
            more = await stage(sb, mission, ok["questions"], target) or "Please review the draft."
            return f'I selected “{matching[0]}” for “{label}” from {source}. {more}'
    if task:
        now = time.monotonic()
        for key, item in list(_tasks.items()):
            if item["expires"] <= now or item["owner"] == owner:
                _tasks.pop(key)
        token = secrets.token_hex(16)
        _tasks[token] = dict(owner=owner, label=label, target=target, expires=now + 600)
        mission["application_question"] = token
    else:
        sb.application_question = (owner, turn, mission, label, target, time.monotonic() + 600)
    return _prompt(label, target)


def _prompt(label, target):
    choices = target.get("choices")
    if choices:
        hint = "Reply with the exact option from the dropdown."
        if len(choices) <= 8 and all(re.fullmatch(r"[\w .+&/'()-]{1,40}", c) for c in choices):
            hint = "Options include " + ", ".join(f"“{c}”" for c in choices) + "."
        return f"Which option should I select for “{label}”? {hint}"
    return f'What should I enter for “{label}”? You can reply with Use "your answer".'


def _answer(text, label, choices=None):
    if not text or len(text) > 500 or not text.isprintable():
        return
    explicit = re.fullmatch(r'(?:please )?(?:use|put|enter|type) ["“](.+?)["”][.!]?', text, re.I)
    if choices:
        candidate = explicit[1] if explicit else text
        if not explicit and re.match(r"^(?:stop|cancel|submit|continue|go ahead|send|apply)\b", text, re.I):
            return
        matches = [c for c in choices if c.casefold() == candidate.casefold()]
        if len(matches) == 1:
            return matches[0]
        if explicit or re.fullmatch(r"yes|no|yep|nope", text, re.I):
            return ""
        return
    if explicit:
        return explicit[1]
    if re.fullmatch(r"\d{1,5}", text) and re.search(r"\b(years|months|days|weeks|hours|nights|how many)\b", label, re.I):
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
    return bool(pending and pending[0] == activity.origin.get() and _answer(query.strip(), pending[3], pending[4].get("choices")) is not None)


def queue_answer(task, text):
    token = (task.get("mission_json") or {}).get("application_question")
    item = _tasks.get(token)
    if (not item or item["owner"] != "task:" + task["id"] or "answer" in item
            or item["expires"] <= time.monotonic() or task.get("tab_id") != item["target"]["tab"]):
        return False
    item["answer"] = text
    return True


async def resume_task(sb, task):
    """Called under the browser mission lock. Never navigate, submit or restart."""
    mission = task["mission_json"]
    token = mission.pop("application_question", None)
    item = _tasks.get(token)
    if not item or item["owner"] != activity.origin.get() or item["owner"] != "task:" + task["id"]:
        return
    del _tasks[token]
    target, label = item["target"], item["label"]
    if (item["expires"] <= time.monotonic() or task.get("tab_id") != target["tab"]
            or sb.pending_submit or sb.claimed_tab_id or not item.get("answer")
            or surface_policy.check_browser_allowed(target["url"], sb.browser_mode)):
        return
    value = _answer(item.pop("answer"), label, target.get("choices"))
    if value:
        await sb.manage_tabs("switch", target_id=target["tab"])
        result = await asyncio.wait_for(browser_approval._check(
            sb, target["index"], target, field={"label": label, "value": value}), 6)
        if not result:
            return
        if not result.get("invalidNumber"):
            more = await stage(sb, mission, result["questions"], target)
            return f'I filled “{label}”. ' + (more or "Please review this draft. Nothing was submitted.")
    _tasks[token] = item
    mission["application_question"] = token
    return "I couldn't use that answer. " + _prompt(label, target)


async def consume(query):
    from app.services.browser_sandbox import browser_sandbox_service as sb
    pending = getattr(sb, "application_question", None)
    if not pending or pending[0] != activity.origin.get():
        return
    owner, turn, mission, label, target, expires = pending
    text = query.strip()
    value = _answer(text, label, target.get("choices"))
    if value is None:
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
            if not value:
                sb.application_question = (owner, activity.chat_turn.get(), mission, label, target, expires)
                return "I couldn't match that to one option. " + _prompt(label, target)
            ok = await asyncio.wait_for(browser_approval._check(
                sb, target["index"], target, field={"label": label, "value": value}), 6)
            if not ok:
                return stop
            if ok.get("invalidNumber"):
                sb.application_question = (owner, activity.chat_turn.get(), mission, label, target, expires)
                limits = (f' from {ok["min"]} to {ok["max"]}' if ok.get("min") and ok.get("max") else "")
                return f'The field “{label}” needs a valid number{limits}. What number should I use?'
        except Exception:
            return stop
        followup = await stage(sb, mission, ok["questions"], target) or "Please review it."
        message = f"I filled “{label}” in the same draft. {followup} Nothing was submitted."
        mission.update(final_answer=message)
        return message
