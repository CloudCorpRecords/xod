"""Bind a draft answer to one server-recorded chat question and one live control."""
import asyncio
import hashlib
import json
from contextlib import closing
import re
import secrets
import time

from app.services import activity, application_answers, browser_approval, job_context, storage, surface_policy

# Task rows carry only an opaque id. A field answer never survives a restart.
_answers = {}
_QUESTION_TTL = 24 * 3600
_ANSWER_TTL = 600


_CHAT_TTL = 3600


def _remember_chat(sb, mission, label, target, *, ttl=_CHAT_TTL):
    """Store only the pending question identity, never an answer or a page snapshot."""
    owner, turn = activity.origin.get(), activity.chat_turn.get()
    token = secrets.token_hex(16)
    now = time.time()
    ttl = min(_CHAT_TTL, max(0, ttl))
    with closing(storage.get_db_connection()) as db, db:
        db.execute("""CREATE TABLE IF NOT EXISTS chat_form_wait (
            session_id TEXT PRIMARY KEY, turn TEXT, initial_turn TEXT, token TEXT, tab TEXT, label TEXT,
            field_index INTEGER, dropdown INTEGER, proof TEXT, expires REAL)""")
        db.execute("DELETE FROM chat_form_wait WHERE expires<=?", (now,))
        initial = mission.setdefault("application_turn",turn)
        proof = _proof(token, [sb.browser_mode, sb.active_port(), target, mission["goal"]])
        db.execute("INSERT OR REPLACE INTO chat_form_wait VALUES(?,?,?,?,?,?,?,?,?,?)",
                   (owner[5:], turn, initial, token, target["tab"], label, target["index"],
                    bool(target.get("choices")), proof, now+ttl))
    sb._chat_field_token = token
    sb.application_question = (owner, turn, mission, label, target, time.monotonic()+ttl)


def _saved_chat(owner):
    if not owner or not owner.startswith("chat:"):
        return
    with closing(storage.get_db_connection()) as db:
        if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='chat_form_wait'").fetchone():
            return
        return db.execute("SELECT * FROM chat_form_wait WHERE session_id=?", (owner[5:],)).fetchone()


def _claim_answer(owner, token):
    with closing(storage.get_db_connection()) as db, db:
        now = time.time()
        return db.execute("""DELETE FROM chat_form_wait WHERE session_id=? AND token=?
            AND expires>? AND expires<=?""", (owner[5:], token, now, now+_CHAT_TTL)).rowcount==1


def _candidate(item, text):
    if _answer(text, item["label"]) is not None:
        return True
    # The option list is private and available only on the original document.
    return (item["dropdown"] and bool(re.fullmatch(r"[\w .+&/'()-]{1,40}",text))
            and not application_answers.ACTION.search(text)
            and not re.match(r"^(?:stop|cancel|submit|continue|go ahead|send|apply)\b",text,re.I))


async def _restore_chat(sb, owner, text, item):
    """Reattach to a surviving sandbox. Never launch Chrome or navigate to a saved URL."""
    if (not time.time()<item["expires"]<=time.time()+_CHAT_TTL
            or sb.browser_mode!="sandbox" or sb.pending_submit or sb.claimed_tab_id
            or sb._mission_steers or sb.latest_mission or getattr(sb,"application_question",None)
            or not _adjacent(owner,item["turn"],text,item["label"])):
        return
    with closing(storage.get_db_connection()) as db:
        start = db.execute("SELECT content FROM messages WHERE session_id=? AND id=? AND role='user'",
                           (owner[5:],item["initial_turn"])).fetchone()
    if not start or not job_context.application(start["content"]):
        return
    goal = start["content"]
    if await asyncio.to_thread(sb._probe_devtools,2.5)!="ready":
        return
    tabs = (await sb.manage_tabs("list")).get("tabs",[])
    if not any(t.get("id")==item["tab"] for t in tabs):
        return
    await sb.manage_tabs("switch",target_id=item["tab"])
    if (sb.active_tab_id!=item["tab"] or sb.browser_mode!="sandbox"
            or surface_policy.check_browser_allowed(sb.current_url,sb.browser_mode)):
        return
    target = await asyncio.wait_for(browser_approval._check(
        sb,item["field_index"],field={"label":item["label"]}),5)
    if not target or _proof(item["token"],[sb.browser_mode,sb.active_port(),target,goal])!=item["proof"]:
        return
    mission = dict(status="needs_input",goal=goal,chat_owner=owner,recovered_field=True,
                   application_turn=item["initial_turn"],steps=[],mission_id="field_"+secrets.token_hex(8))
    sb._chat_field_token=item["token"]
    sb.latest_mission=mission
    sb.application_question=(owner,item["turn"],mission,item["label"],target,
                             time.monotonic()+item["expires"]-time.time())
    return sb.application_question


def _proof(token, target):
    # Bind the live snapshot, URL, tab, loader, backend node and option list
    # without storing the URL, form values or options in the checkpoint.
    encoded = json.dumps([token, target], sort_keys=True, separators=(",", ":")).encode()
    return hashlib.sha256(encoded).hexdigest()


def _save_question(owner, label, target):
    token = secrets.token_hex(16)
    now = time.time()
    with closing(storage.get_db_connection()) as db, db:
        db.execute("""CREATE TABLE IF NOT EXISTS draft_questions (
            token TEXT PRIMARY KEY, owner TEXT UNIQUE, tab TEXT, label TEXT,
            field_index INTEGER, proof TEXT, expires REAL)""")
        db.execute("DELETE FROM draft_questions WHERE owner=? OR expires<=?", (owner, now))
        db.execute("INSERT INTO draft_questions VALUES(?,?,?,?,?,?,?)",
                   (token, owner, target["tab"], label, target["index"], _proof(token, target), now + _QUESTION_TTL))
    for key, (_, _, deadline) in list(_answers.items()):
        if deadline <= time.monotonic():
            _answers.pop(key, None)
    return token


def _question(task, token):
    if not token:
        return
    with closing(storage.get_db_connection()) as db:
        if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='draft_questions'").fetchone():
            return
        now = time.time()
        return db.execute("SELECT * FROM draft_questions WHERE token=? AND owner=? AND tab=? "
                          "AND expires>? AND expires<=?", (token, "task:" + task["id"],
                          task.get("tab_id"), now, now + _QUESTION_TTL)).fetchone()


def _spend(token, owner):
    with closing(storage.get_db_connection()) as db, db:
        return db.execute("DELETE FROM draft_questions WHERE token=? AND owner=? AND expires>?",
                          (token, owner, time.time())).rowcount == 1

_PREFERENCES = {"preferred schedule": "preferred_schedule", "preferred work schedule": "preferred_schedule",
                "preferred employment type": "preferred_employment_type",
                "preferred work arrangement": "preferred_work_arrangement"}


async def stage(sb, mission, questions, previous=None, answers=None):
    if not questions:
        if answers:
            return "I couldn't match every answer to a field. Please review the draft."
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
    supplied = application_answers.take(answers, label, target.get("choices")) if answers else None
    if supplied:
        if (sb.pending_submit or sb.claimed_tab_id or sb._mission_steers
                or surface_policy.check_browser_allowed(target["url"], sb.browser_mode)):
            return "I stopped before entering the remaining answers. Please review the draft."
        try:
            checked = await asyncio.wait_for(browser_approval._check(
                sb, index, target, field={"label":label, "value":supplied}), 6)
        except Exception:
            checked = None
        if not checked:
            return f'I could not verify “{label}”. Please check the draft.'
        if not checked.get("invalidNumber") and not checked.get("invalidDate"):
            more = await stage(sb, mission, checked["questions"], target, answers) or "Please review the draft."
            return f'I filled “{label}”. {more}'
    key = _PREFERENCES.get(label.strip(" *").casefold())
    if supplied is None and target.get("choices") and key and key not in mission.get("application_sources", {}):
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
            more = await stage(sb, mission, ok["questions"], target, answers) or "Please review the draft."
            return f'I selected “{matching[0]}” for “{label}” from {source}. {more}'
    if task:
        mission["application_question"] = _save_question(owner, label, target)
    else:
        _remember_chat(sb,mission,label,target)
    notice = "I couldn't use all your answers. " if answers or supplied is not None else ""
    return notice + _prompt(label, target, questions[1:])


def _prompt(label, target, extra=()):
    if target.get("kind")=="date":
        return f'What date should I enter for “{label}”? Reply with Use "YYYY-MM-DD".'
    choices = target.get("choices")
    if choices:
        hint = "Reply with the exact option from the dropdown."
        if len(choices) <= 8 and all(re.fullmatch(r"[\w .+&/'()-]{1,40}", c) for c in choices):
            hint = "Options include " + ", ".join(f"“{c}”" for c in choices) + "."
        return f"Which option should I select for “{label}”? {hint}"
    names = [label] + [name for name, _ in extra]
    keys = [application_answers.field_key(name) for name in names]
    if (1 < len(names) <= 4 and len(set(keys)) == len(names)
            and set(keys) <= {"authorization","start","schedule","arrangement"}):
        listed = ", ".join(f"“{name}”" for name in names[:-1]) + f" and “{names[-1]}”"
        return f"What should I enter for {listed}? You can answer in one sentence or one field at a time."
    return f'What should I enter for “{label}”? For exact wording, reply with Use "your answer".'


def _answer(text, label, choices=None, *, remaining=None):
    answers = application_answers.collect(text)
    if answers is not None:
        if not answers:
            return ""
        value = application_answers.take(answers, label, choices)
        if value is not None:
            if remaining is not None:
                remaining.update(answers)
            return value
        if len(answers) > 1:
            return ""
    if not text:
        return
    if application_answers.ACTION.search(text) and not re.match(r'^(?:please )?(?:use|put|enter|type) ["“]', text, re.I):
        return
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
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}",text) and application_answers.field_key(label)=="start":
        return text
    if re.fullmatch(r"\d{1,5}", text) and re.search(r"\b(years|months|days|weeks|hours|nights|how many)\b", label, re.I):
        return text
    if (answers and set(answers) == {"authorization"} and answers["authorization"] == text
            and re.search(r"authori[sz]|eligible|right to work", label, re.I)):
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
    if pending:
        # Even an expired question can receive a sensitive answer. Expiration
        # blocks use in the form, but must not enable automatic profile learning.
        return bool(pending[0] == activity.origin.get()
                    and _answer(query.strip(), pending[3], pending[4].get("choices")) is not None
                    and _adjacent(pending[0], pending[1], query.strip(), pending[3]))
    owner = activity.origin.get()
    item = _saved_chat(owner)
    return bool(item and _candidate(item,query.strip())
                and _adjacent(owner,item["turn"],query.strip(),item["label"]))


def queue_answer(task, text):
    token = (task.get("mission_json") or {}).get("application_question")
    item = _question(task, token)
    if not item:
        return False
    # A different process may claim the queued task. A fresh receipt ties this
    # answer to one queue transition, even if that worker asks again.
    receipt = secrets.token_hex(16)
    ttl = min(_ANSWER_TTL, max(0, item["expires"] - time.time()))
    _answers[receipt] = (token, text, time.monotonic() + ttl)
    try:
        asyncio.get_running_loop().call_later(ttl, forget_answer, receipt)
    except RuntimeError:
        pass  # synchronous callers also check the deadline on consumption
    return receipt


def forget_answer(receipt):
    _answers.pop(receipt, None)


async def resume_task(sb, task):
    """Rebind a waiting question only on the same live document. Never replay a write."""
    mission = task["mission_json"]
    token = mission.pop("application_question", None)
    item = _question(task, token)
    if not item or item["owner"] != activity.origin.get():
        return
    answer = _answers.pop((task.get("next_action") or {}).get("receipt"), None)
    if sb.pending_submit or sb.claimed_tab_id or sb._mission_steers:
        return
    if await asyncio.to_thread(sb._probe_devtools, 2.5) != "ready":
        return
    await sb.manage_tabs("switch", target_id=item["tab"])
    if (sb.active_tab_id != item["tab"]
            or surface_policy.check_browser_allowed(sb.current_url, sb.browser_mode)):
        return
    label = item["label"]
    target = await asyncio.wait_for(browser_approval._check(
        sb, item["field_index"], field={"label": label}), 5)
    if not target or _proof(token, target) != item["proof"] or time.time() >= item["expires"]:
        return
    if not answer or answer[0] != token or time.monotonic() >= answer[2]:
        mission["application_question"] = token
        return "I lost your unsaved answer before entering it. " + _prompt(label, target)
    remaining = {}
    value = _answer(answer[1], label, target.get("choices"), remaining=remaining)
    if not value:
        mission["application_question"] = token
        return "I couldn't use that answer. " + _prompt(label, target)
    if (sb.pending_submit or sb.claimed_tab_id or sb._mission_steers
            or not _spend(token, item["owner"])):
        return
    result = await asyncio.wait_for(browser_approval._check(
        sb, target["index"], target, field={"label": label, "value": value}), 6)
    if not result:
        return
    if result.get("invalidNumber") or result.get("invalidDate"):
        mission["application_question"] = _save_question(item["owner"], label, target)
        return "I couldn't use that answer. " + _prompt(label, target)
    more = await stage(sb, mission, result["questions"], target, remaining)
    return f'I filled “{label}”. ' + (more or "Please review this draft. Nothing was submitted.")


async def consume(query):
    from app.services.browser_sandbox import browser_sandbox_service as sb
    pending = getattr(sb, "application_question", None)
    owner = activity.origin.get()
    text = query.strip()
    stop = "I couldn't verify the original field. Please check the draft before continuing."
    if pending and pending[0]!=owner:
        return
    item = None if pending else _saved_chat(owner)
    if not pending and (not item or not _candidate(item,text)
                        or not _adjacent(owner,item["turn"],text,item["label"])):
        return
    if sb._mission_lock is None:
        sb._mission_lock = asyncio.Lock()
    async with sb._mission_lock:
        if not pending:
            try:
                pending = await _restore_chat(sb,owner,text,item)
            except Exception:
                return stop
            if not pending:
                return stop
        owner, turn, mission, label, target, expires = pending
        remaining = {}
        value = _answer(text,label,target.get("choices"),remaining=remaining)
        if value is None:
            return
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
            if not _claim_answer(owner,sb._chat_field_token):
                return stop
            if not value:
                _remember_chat(sb,mission,label,target,ttl=expires-time.monotonic())
                return "I couldn't match that to one answer. " + _prompt(label, target)
            ok = await asyncio.wait_for(browser_approval._check(
                sb, target["index"], target, field={"label": label, "value": value}), 6)
            if not ok:
                return stop
            if ok.get("invalidDate"):
                _remember_chat(sb,mission,label,target,ttl=expires-time.monotonic())
                limits = (f' from {ok["min"]} to {ok["max"]}' if ok.get("min") and ok.get("max") else "")
                return f'“{label}” needs a valid date{limits}. Reply with Use "YYYY-MM-DD".'
            if ok.get("invalidNumber"):
                _remember_chat(sb,mission,label,target,ttl=expires-time.monotonic())
                limits = (f' from {ok["min"]} to {ok["max"]}' if ok.get("min") and ok.get("max") else "")
                return f'The field “{label}” needs a valid number{limits}. What number should I use?'
        except Exception:
            return stop
        followup = await stage(sb, mission, ok["questions"], target, remaining) or "Please review it."
        message = f"I filled “{label}” in the same draft. {followup} Nothing was submitted."
        mission.update(final_answer=message)
        return message
