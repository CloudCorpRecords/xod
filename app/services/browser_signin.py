"""Short-lived continuation after an initial navigation hits a login wall."""
import asyncio
from contextlib import closing
import hashlib
import json
import logging
import os
import secrets
import re
import time
from urllib.parse import urlsplit

STOP = ("I couldn't verify the original tab and requested page after sign-in. "
        "Return to the requested page in that same tab and say Continue, or repeat the request.")


MISSING_TAB = ("The original Chrome tab is no longer available. A reopened page may have lost your edits. "
               "I left the current tabs untouched. Check the account and draft, then send a new request "
               "naming the tab you want me to use.")


def confirmation(text):
    return bool(re.fullmatch(
        r"(?:(?:i(?:['’]m| am| have)?\s+)?(?:signed|logged) in(?: now)?[.,! ]*)?"
        r"(?:please )?(?:continue|resume|keep going|carry on)[.!]?",text.strip(),re.I))


def signin_reply(text):
    # A login update can resume the paused navigation. It cannot approve a
    # submission or resume an unrelated form, account switch or inbox action.
    return confirmation(text) or bool(re.fullmatch(
        r"(?:i(?:['’]m|['’]ve|m| am| have)? )?(?:(?:just|now) )?(?:signed|logged) in(?: now)?[.!]?",
        text.strip(), re.I))


CANCEL = re.compile(
    r"(?:(?:never ?mind|forget it)[, ]+)?(?:please )?(?:cancel|stop|drop|forget)"
    r"(?: (?:it|this|that|(?:the|this|that) (?:browser task|task|sign-in|login)))?[.! ]*"
    r"|(?:never ?mind|don['’]?t continue|do not continue)[.! ]*", re.I)


def resume_signin(browser, text):
    saved = getattr(browser, "_signin_return", None) or {}
    if saved and confirmation(text) and not saved.get("token"):
        return True
    if saved.get("token") and signin_reply(text):
        receipt = waiting()
        return bool(receipt and receipt["token"] == saved.get("token"))
    return False


def idle_after_other_chat(browser, owner):
    last = browser.latest_mission
    if not last:
        return True
    other = last.get("chat_owner")
    if not owner or not other or other == owner:
        return False
    if last.get("status") == "completed" or (last.get("status") == "cancelled" and last.get("signin_cancelled")):
        return True
    # Changing the in-memory mission is safe only when the other login
    # can be recovered independently after this chat has finished.
    saved = getattr(browser, "_signin_return", None) or {}
    return bool(last.get("status") == "needs_input" and last.get("signin_return")
                and saved.get("owner") == other and saved.get("token")
                and saved.get("mode") == "sandbox" and saved.get("goal") == last.get("goal")
                and not browser.claimed_tab_id and not browser.pending_submit
                and not getattr(browser, "pending_draft_export", None))


async def _entries(browser, tab, url, initial):
    """Read browser-managed navigation keys without trusting page JavaScript."""
    import websockets
    if not re.fullmatch(r"[a-fA-F0-9]{32}",tab):
        return []
    port=browser.active_port()
    async with websockets.connect(f"ws://127.0.0.1:{port}/devtools/page/{tab}",
                                  open_timeout=1,close_timeout=.2) as ws:
        async def call(method, **params):
            await ws.send(json.dumps(dict(id=1,method=method,params=params)))
            while True:
                packet=json.loads(await ws.recv())
                if packet.get("id")==1:
                    return packet["result"]
        frame=(await call("Page.getFrameTree"))["frameTree"]["frame"]
        if frame.get("url", "") + frame.get("urlFragment", "") != url or not frame.get("loaderId"):
            return []
        world=await call("Page.createIsolatedWorld",frameId=frame["id"],worldName="xod-signin-history")
        expr = "[navigation.currentEntry.key]" if initial else (
            "navigation.entries().filter(e=>e.index<navigation.currentEntry.index).map(e=>e.key)")
        data=await call("Runtime.evaluate",contextId=world["executionContextId"],returnByValue=True,
                        expression="location.href==="+json.dumps(url)+" ? "+expr+" : []")
        keys=data["result"].get("value")
        if not isinstance(keys,list):
            return []
        return [k for k in keys if isinstance(k,str) and re.fullmatch(r"[0-9a-f-]{36}",k)]


async def _profile(browser):
    info=await browser.identify_chrome(browser.active_port())
    path=info.get("user_data_dir")
    if not path or info.get("kind")!="xod_sandbox" or not info.get("pid"):
        return None
    if not os.path.samefile(path,browser.sandbox_data_dir):
        return None
    return os.path.normcase(os.path.realpath(path))


def _entry_stamp(profile, key):
    return hashlib.sha256(json.dumps([profile,key]).encode()).hexdigest()


async def remember_page(browser, record, target):
    from app.services import browser_labels
    stamp=None
    if (browser.browser_mode=="sandbox" and target and browser_labels.requested_url(record["goal"])==target
            and urlsplit(target).scheme=="https" and urlsplit(browser.current_url).netloc==urlsplit(target).netloc):
        try:
            async with asyncio.timeout(3):
                tab=browser.claimed_tab_id
                profile=await _profile(browser)
                keys=await _entries(browser,tab,browser.current_url,True) if profile and tab else []
                if len(keys)==1 and tab==browser.claimed_tab_id:
                    stamp=_entry_stamp(profile,keys[0])
        except Exception:
            logging.getLogger(__name__).debug("No persistent navigation entry for sign-in")
    return remember(browser,record,target,stamp=stamp)


async def _restored_tab(browser, tabs, target, stamp, *, current=False):
    if browser.browser_mode!="sandbox" or not stamp or not target:
        return
    async with asyncio.timeout(3):
        profile=await _profile(browser)
        if not profile:
            return
        matches=[]
        for candidate in tabs:
            if candidate.get("type")!="page" or candidate.get("url")!=target:
                continue
            tab=candidate["id"]
            keys=await _entries(browser,tab,target,current)
            if any(_entry_stamp(profile,key)==stamp for key in keys):
                matches.append(tab)
        if len(matches)==1:
            return matches[0]


def remember(browser, record, target, *, stamp=None):
    if not (target and record.get("chat_owner") and browser.claimed_tab_id
            and browser.claimed_tab_id == browser.active_tab_id):
        return False
    url = urlsplit(target)
    if url.scheme != "https" or not url.hostname or url.username is not None or url.password is not None:
        return False
    browser._signin_return = dict(tab=browser.claimed_tab_id,mode=browser.browser_mode,
        port=browser.active_port(),target=target,goal=record["goal"],owner=record["chat_owner"],
        expires=time.monotonic()+900,stamp=stamp)
    record["signin_return"] = True
    if browser.browser_mode == "sandbox":
        try:
            _save(browser._signin_return)
        except Exception:
            logging.getLogger(__name__).warning("Sign-in handoff available in memory only")
    return True


def _proof(token, tab, port, target, goal):
    return hashlib.sha256(json.dumps([token,tab,port,target,goal]).encode()).hexdigest()


def _save(saved):
    from app.services import activity, storage
    turn = activity.chat_turn.get()
    if not turn or activity.origin.get() != "chat:"+saved["owner"]:
        return
    token = secrets.token_hex(16)
    proof = _proof(token,saved["tab"],saved["port"],saved["target"],saved["goal"])
    if saved.get("stamp"):
        proof += ":" + saved["stamp"]
    now = time.time()
    with closing(storage.get_db_connection()) as db, db:
        db.execute("""CREATE TABLE IF NOT EXISTS chat_signin_wait (
            session_id TEXT PRIMARY KEY, turn TEXT, token TEXT, tab TEXT, proof TEXT, expires REAL)""")
        db.execute("DELETE FROM chat_signin_wait WHERE expires<=?",(now,))
        db.execute("INSERT OR REPLACE INTO chat_signin_wait VALUES(?,?,?,?,?,?)",
                   (saved["owner"],turn,token,saved["tab"],proof,now+900))
    saved["token"] = token


def _waiting_tabs():
    """Read only unexpired tab identifiers. Never load goals or login URLs."""
    from app.services import storage
    with closing(storage.get_db_connection()) as db:
        if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='chat_signin_wait'").fetchone():
            return set()
        now = time.time()
        return {row[0] for row in db.execute(
            "SELECT tab FROM chat_signin_wait WHERE expires>? AND expires<=?", (now, now+900))}


async def reserved_tabs(browser):
    tabs = await asyncio.to_thread(_waiting_tabs)
    saved = getattr(browser, "_signin_return", None)
    if (saved and saved["mode"] == "sandbox" and saved["port"] == browser.sandbox_port
            and time.monotonic() < saved["expires"]):
        tabs.add(saved.get("tab"))
    return tabs


async def separate_navigation(browser):
    """Keep a new sandbox task off the tab waiting for the user."""
    reserved = await reserved_tabs(browser)
    if not reserved:
        return True
    if browser.claimed_tab_id:
        return browser.claimed_tab_id not in reserved
    active = browser.active_tab_id
    if active and active not in reserved:
        # Chrome can replace target IDs on restart. Only reuse a different
        # page if the waiting tabs are still accounted for.
        listed = await browser.manage_tabs("list")
        pages = {t["id"] for t in listed.get("tabs", []) if t.get("type") == "page"}
        if active in pages and reserved <= pages:
            return True
    opened = await browser.manage_tabs("new", url="about:blank")
    tab = (opened.get("tab") or {}).get("id")
    return bool(opened.get("success") and tab and tab not in reserved
                and browser.active_tab_id == tab and not browser.claimed_tab_id)


def _consume(saved):
    """A surviving process and a replacement cannot both resume the same handoff."""
    if not saved.get("token"):
        return True
    from app.services import activity, browser_draft, storage
    turn = activity.chat_turn.get()
    if not turn or browser_draft.owner()!=saved["owner"]:
        return False
    # A newer user message can arrive while Chrome is claiming the old tab.
    # Check the turn and consume the token in the same write.
    with closing(storage.get_db_connection()) as db, db:
        return db.execute("""DELETE FROM chat_signin_wait
                            WHERE session_id=? AND token=? AND expires>?
                            AND ?=(SELECT id FROM messages WHERE session_id=? AND role='user'
                                   ORDER BY rowid DESC LIMIT 1)""",
                          (saved["owner"],saved["token"],time.time(),turn,saved["owner"])).rowcount==1


def waiting(*, cancel=False):
    """Recover a sign-in request across only verified, unsuccessful retries."""
    from app.services import activity, browser_draft, storage
    owner, turn = browser_draft.owner(), activity.chat_turn.get()
    if not owner or not turn:
        return
    with closing(storage.get_db_connection()) as db:
        if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='chat_signin_wait'").fetchone():
            return
        item = db.execute("SELECT * FROM chat_signin_wait WHERE session_id=?", (owner,)).fetchone()
        if not item:
            return
        # Keep screenshots out of memory. The turn ID in the checkpoint is
        # the lower bound, never a prompt matching an older conversation.
        rows = db.execute("""SELECT id,role,content,
                CASE WHEN role='assistant' AND json_valid(tool_events) THEN
                    (SELECT json_group_array(json_object(
                        'name',json_extract(value,'$.name'),
                        'status',json_extract(value,'$.data.status'),
                        'owner',json_extract(value,'$.data.chat_owner'),
                        'goal',json_extract(value,'$.data.goal'),
                        'return',json_extract(value,'$.data.signin_return'),
                        'answer',json_extract(value,'$.data.final_answer'),
                        'steps',json_extract(value,'$.data.step_count')))
                     FROM json_each(tool_events) WHERE json_extract(value,'$.type')='tool_result')
                END AS results
                FROM messages WHERE session_id=? AND rowid >=
                    (SELECT rowid FROM messages WHERE session_id=? AND id=?)
                ORDER BY rowid DESC LIMIT 11""", (owner,owner,item["turn"])).fetchall()
    if (len(rows)<3 or len(rows)%2==0 or rows[0]["id"]!=turn
            or rows[-1]["id"]!=item["turn"] or rows[-1]["role"]!="user"):
        return
    goal = rows[-1]["content"].strip()
    for request, reply in zip(rows[::2], rows[1::2]):
        valid = (CANCEL.fullmatch(request["content"].strip()) if cancel and request["id"] == turn
                 else signin_reply(request["content"]))
        if request["role"]!="user" or not valid or reply["role"]!="assistant":
            return
        results = json.loads(reply["results"] or "[]")
        if len(results)!=1:
            return
        pause = results[0]
        if (pause["name"]!="browser_run_mission" or pause["status"]!="needs_input"
                or not pause["return"] or pause["owner"]!=owner or pause["goal"]!=goal):
            return
        if reply["id"]==rows[-2]["id"]:
            if "same tab and say Continue within 15 minutes" not in reply["content"]:
                return
        elif pause["steps"]!=0 or pause["answer"]!=STOP or STOP not in reply["content"]:
            return
    return dict(item, goal=goal)


def retire(browser, owner, token, message):
    """Clear just the matching in-memory handoff on the event-loop thread."""
    saved = getattr(browser, "_signin_return", None) or {}
    if not token or saved.get("owner") != owner or saved.get("token") != token:
        return
    browser._signin_return = None
    last = browser.latest_mission or {}
    if (last.get("chat_owner") == owner and last.get("signin_return")
            and last.get("status") == "needs_input" and last.get("goal") == saved.get("goal")):
        last.update(status="cancelled", signin_cancelled=True, signin_return=False, final_answer=message)


def interrupt(text):
    """Resolve a stop or stale continuation without running a browser or a model."""
    from app.services import activity, browser_draft, storage
    owner, turn = browser_draft.owner(), activity.chat_turn.get()
    cancel = CANCEL.fullmatch(text.strip())
    if not owner or not turn or not (cancel or signin_reply(text)):
        return
    item = waiting(cancel=bool(cancel))
    if item:
        if cancel and _consume(dict(owner=owner, token=item["token"])):
            return "Canceled the paused browser task. I left the tab open.", item["token"]
        return
    with closing(storage.get_db_connection()) as db:
        rows = db.execute("""SELECT id,role,CASE WHEN role='assistant' AND json_valid(tool_events)
            THEN (SELECT group_concat(json_extract(value,'$.type')) FROM json_each(tool_events)
                  WHERE type='object') END FROM messages WHERE session_id=? ORDER BY rowid DESC LIMIT 2""",
            (owner,)).fetchall()
        if (len(rows)!=2 or rows[0][0]!=turn or rows[0][1]!="user" or rows[1][1]!="assistant"):
            return
        if rows[1][2]=="signin_cancelled":
            return "That browser task was canceled. Send a new request to start it again.", None
        if cancel or rows[1][2]:
            return
        # Don't claim later follow-ups to unrelated tasks. Only guard the
        # first topic change directly after the paused browser response.
        if (db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='chat_signin_wait'").fetchone()
                and db.execute("""SELECT 1 FROM chat_signin_wait w JOIN messages m ON m.session_id=w.session_id
                    WHERE w.session_id=? AND w.expires>? AND m.role='assistant' AND m.rowid=(
                      SELECT rowid FROM messages WHERE session_id=? ORDER BY rowid DESC LIMIT 1 OFFSET 3)
                    AND EXISTS (SELECT 1 FROM json_each(CASE WHEN json_valid(m.tool_events)
                      THEN m.tool_events ELSE '[]' END) WHERE type='object'
                      AND json_extract(value,'$.data.signin_return')=1
                      AND json_extract(value,'$.data.chat_owner')=w.session_id)""",
                               (owner,time.time(),owner)).fetchone()):
            return "The conversation changed since sign-in. Please repeat the browser request. I left the tabs untouched.", None


async def reconnect(browser, token, goal):
    """Under the mission lock, recover only an existing sandbox tab. Never navigate."""
    from app.services import browser_draft
    if (browser.pending_submit or browser.claimed_tab_id or getattr(browser, "pending_draft_export", None)
            or browser.browser_mode!="sandbox" or browser._mission_steers):
        return False
    item = waiting()
    if (not item or token!=item["token"] or goal!=item["goal"]
            or not time.time()<item["expires"]<=time.time()+900):
        return False
    last = browser.latest_mission or {}
    saved = getattr(browser, "_signin_return", None) or {}
    if last.get("chat_owner") == item["session_id"]:
        # The existing restore path still checks the page, tab and expiry,
        # and consumes the same single-use token after claiming the tab.
        return bool(last.get("signin_return") and last.get("status") == "needs_input"
                    and last.get("goal") == goal and saved.get("token") == token
                    and saved.get("owner") == item["session_id"])
    if not idle_after_other_chat(browser, browser_draft.owner()):
        return False
    if await asyncio.to_thread(browser._probe_devtools,2.5)!="ready":
        return False
    tabs = (await browser.manage_tabs("list")).get("tabs",[])
    target = next((t.get("url") for t in tabs if t.get("id")==item["tab"]),None)
    port = browser.active_port()
    proof, _, stamp = item["proof"].partition(":")
    tab=item["tab"]
    if not target and stamp and not any(t.get("id")==tab for t in tabs):
        from app.services import browser_labels
        target=browser_labels.requested_url(goal)
        tab=await _restored_tab(browser,tabs,target,stamp)
    if not tab or not target or _proof(token,item["tab"],port,target,goal)!=proof:
        return False
    owner = item["session_id"]
    now = time.time()
    if (browser.browser_mode!="sandbox" or waiting()!=item or not idle_after_other_chat(browser, owner)
            or browser.pending_submit or browser.claimed_tab_id or browser._mission_steers):
        return False
    browser._signin_return = dict(tab=tab,mode="sandbox",port=port,target=target,goal=goal,token=token,
                                   stamp=stamp,restored=tab!=item["tab"],
                                   owner=owner,expires=time.monotonic()+item["expires"]-now)
    browser.latest_mission = dict(chat_owner=owner,goal=goal,signin_return=True,status="needs_input")
    return True


async def restore(browser, record, previous):
    saved = getattr(browser,"_signin_return",None)
    if not (saved and saved["expires"]>time.monotonic() and saved["owner"]
            and saved["owner"]==previous.get("chat_owner")==record.get("chat_owner")
            and saved["goal"]==previous.get("goal")==record.get("goal")
            and saved["mode"]==browser.browser_mode and saved["port"]==browser.active_port()
            and not browser.claimed_tab_id):
        return None
    try:
        tabs = (await browser.manage_tabs("list")).get("tabs",[])
        if not any(t.get("id")==saved["tab"] for t in tabs) and saved.get("stamp"):
            tab=await _restored_tab(browser,tabs,saved["target"],saved["stamp"])
            if not tab:
                return None
            saved.update(tab=tab,restored=True)
        if not any(t.get("id")==saved["tab"] and t.get("url")==saved["target"] for t in tabs):
            return None
        browser._mission_claim_id = record["mission_id"]
        pinned = await browser.claim_tab(saved["tab"],owner="mission:"+record["mission_id"])
        if (pinned.get("success") and browser.active_tab_id==browser.claimed_tab_id==saved["tab"]
                and browser.current_url==saved["target"] and browser.active_port()==saved["port"]
                and browser.browser_mode==saved["mode"]):
            if saved.get("restored"):
                fresh=(await browser.manage_tabs("list")).get("tabs",[])
                if await _restored_tab(browser,fresh,saved["target"],saved["stamp"])!=saved["tab"]:
                    return None
            if (saved["expires"]>time.monotonic() and browser.current_url==saved["target"]
                    and browser.active_tab_id==browser.claimed_tab_id==saved["tab"] and _consume(saved)):
                return pinned
    except Exception:
        return None
    return None


def mark_write(owner, turn):
    """Commit a minimal warning before the click. Never store a replayable action."""
    from app.services import storage
    if not owner or not turn:
        return False
    with closing(storage.get_db_connection()) as db, db:
        db.execute("PRAGMA busy_timeout=750")
        db.execute("BEGIN IMMEDIATE")
        db.execute("""CREATE TABLE IF NOT EXISTS chat_save_attempt (
            session_id TEXT PRIMARY KEY, turn TEXT NOT NULL, expires REAL NOT NULL)""")
        db.execute("""CREATE TRIGGER IF NOT EXISTS clear_chat_save_attempt AFTER DELETE ON messages
            BEGIN DELETE FROM chat_save_attempt WHERE session_id=OLD.session_id AND turn=OLD.id; END""")
        db.execute("""CREATE TRIGGER IF NOT EXISTS finish_chat_save_attempt AFTER INSERT ON messages
            WHEN NEW.role='assistant' AND EXISTS (
                SELECT 1 FROM chat_save_attempt WHERE session_id=NEW.session_id AND turn=(
                    SELECT id FROM messages WHERE session_id=NEW.session_id AND rowid<NEW.rowid
                    ORDER BY rowid DESC LIMIT 1))
            BEGIN DELETE FROM chat_save_attempt WHERE session_id=NEW.session_id; END""")
        row = db.execute("SELECT id,role FROM messages WHERE session_id=? ORDER BY rowid DESC LIMIT 1",
                         (owner,)).fetchone()
        if not row or row["id"] != turn or row["role"] != "user":
            return False
        now = time.time()
        db.execute("DELETE FROM chat_save_attempt WHERE expires<=?", (now,))
        db.execute("INSERT OR REPLACE INTO chat_save_attempt VALUES(?,?,?)", (owner,turn,now+900))
    return True


def _interrupted_write(db, rows, owner, turn):
    # A hard exit leaves two adjacent user turns with no intermediate tool event.
    if (len(rows)<2 or rows[0]["id"]!=turn or rows[0]["role"]!="user" or rows[1]["role"]!="user"
            or not confirmation(rows[0]["content"])):
        return
    if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='chat_save_attempt'").fetchone():
        return
    saved = db.execute("SELECT expires FROM chat_save_attempt WHERE session_id=? AND turn=?",
                       (owner,rows[1]["id"])).fetchone()
    now = time.time()
    if saved and now < saved["expires"] <= now+900:
        return dict(goal="Report the unverified save.", token="write_"+rows[1]["id"],
                    confirmed_write=None, expires=saved["expires"])


WRITE_WARNINGS = {
    "duplicate": "The page sent matching requests more than once. Check for a duplicate before retrying.",
    "disconnect": "The connection failed. Check for a saved result or duplicate before retrying.",
    "write_rejected": "The server reported a write failure. Check the saved record before retrying.",
    "conflict": "The server reported a conflict or unmet condition. Compare the current record with your draft before retrying.",
    "access_error": "The server reported an access error. Check your sign-in, permissions and the saved record before retrying.",
    "http_error": "A request returned an HTTP error. Check the saved record before retrying.",
    "queued": "The server accepted the request, but completion is still unverified. Check the job status first.",
    "failed": "The site reported that the operation failed. Check the saved result before retrying.",
    "processed": "The server reported that processing finished, but the page didn't confirm the result. Check the saved record before trying again.",
    "uncertain": "I couldn't verify the result. Check the original page before retrying.",
}


def _receipt_question(text):
    return re.fullmatch(
        r"(?:(?:what(?:'s| is| was)|show me|remind me of|give me) )?(?:(?:my|the) )?"
        r"(?:receipt|confirmation)(?: (?:number|code|id))?"
        r"(?P<draft> (?:for|from) (?:my |the )?(?:last|latest|previous) (?:saved )?draft)?"
        r"(?P<again> again)?[.?!]?", text.strip(), re.I)


def asks_prior_receipt(text):
    question = _receipt_question(text)
    return bool(question and (question["draft"] or question["again"] or text.strip().lower().startswith("what was ")))


def write_followup(text):
    # Only standalone questions about the preceding action. A new instruction
    # or a named target must not be swallowed by the read-only report.
    return confirmation(text) or bool(_receipt_question(text)) or bool(re.fullmatch(
        r"(?:did (?:it|that|the (?:save|submission)) (?:save|work|finish|go through|succeed)"
        r"|did you (?:save|submit) (?:it|that|the draft)"
        r"|(?:was|is) (?:it|that|the draft) (?:saved|submitted)"
        r"|has (?:it|that) (?:finished|gone through|been saved|been submitted)"
        r"|is (?:it|that) (?:still )?(?:pending|processing|queued|done))"
        r"(?: yet)?[.?!]*", " ".join(text.split()), re.I))


def _saved_draft(data, previous, reply, *, last_draft=False):
    """Replay only a chat-visible result from one completed draft save."""
    if (data.get("draft_done") is not True or data.get("write_issue") is not None
            or data.get("unverified_account_write") or data.get("awaiting_signin")):
        return
    if data.get("write_report"):
        if not write_followup(previous["content"]):
            return
        expires = float(data["write_expires"])
    elif data.get("write_turn") == previous["id"]:
        expires = reply["created_at"] + 900
    else:
        return
    receipt = data.get("draft_receipt")
    if receipt is not None and (
            not isinstance(receipt, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{2,63}", receipt)
            or not any(c.isdigit() for c in receipt)
            or not re.search(r"(?<![\w-])" + re.escape(receipt) + r"(?![\w-])", reply["content"])):
        return
    now = time.time()
    # Only explicit last-draft questions get the longer read-only window without
    # extending the fifteen-minute window for ordinary continuation.
    if now - (86400 if last_draft else 900) < expires - 900 <= now:
        proof = f"The page confirmed receipt {receipt}." if receipt else "The page confirmed the save."
        return dict(goal="Report the saved draft.", token="write_"+reply["id"], confirmed_write=proof,
                    draft_done=True, draft_receipt=receipt, chat_owner=data["chat_owner"], expires=expires)


def _receipt_source(rows, history, turn):
    """Walk over plain conversation only. Never jump over another task."""
    request = rows[0]
    if request["id"] != turn or request["role"] != "user":
        return
    question = _receipt_question(request["content"])
    if not question:
        return
    last_draft = bool(question["draft"])
    reply, prompt = rows[1:]
    while True:
        if reply["role"] != "assistant" or prompt["role"] != "user":
            return
        events = json.loads(reply["tool_events"] or "[]")
        if not isinstance(events, list):
            return
        if any(e.get("type") in ("tool_call","tool_result","error","approval_hold") for e in events):
            return reply, prompt, last_draft
        # Text alone cannot establish the outcome of a newer write.
        if re.search(r"\b(?:receipts?|confirmations?|drafts?|sav(?:e[ds]?|ing)|submit\w*|"
                     r"orders?|purchases?|payments?|applications?|reservations?|bookings?)\b",
                     prompt["content"] + "\n" + reply["content"], re.I):
            return
        pair = history.fetchmany(2)
        if len(pair) < 2:
            return
        reply, prompt = pair


_late_saves = {}


def remember_late_save(owner, turn, probe):
    now = time.monotonic()
    for key, (_, expiry, _) in list(_late_saves.items()):
        if expiry <= now:
            _late_saves.pop(key,None)
    if len(_late_saves)>=32:
        _late_saves.pop(next(iter(_late_saves)),None)
    _late_saves[owner] = turn, now+900, probe


async def followup_report(saved):
    from app.services import browser_draft
    owner = browser_draft.owner()
    issue = saved.get("write_issue")
    turn = saved.get("write_turn")
    item = _late_saves.get(owner)
    confirmed = saved.get("late_saved")
    if issue=="processed" and turn and item and item[0]==turn and item[1]>time.monotonic():
        state = await item[2].sample()
        current = waiting_write()
        if (current and current.get("token")==saved["token"] and _late_saves.get(owner)==item
                and item[1]>time.monotonic()):
            confirmed = state=="saved"
            if state=="failed":
                issue="failed"
    if confirmed:
        return dict(status="completed",chat_owner=owner,write_report=True,late_saved=True,
                    write_expires=saved["expires"],final_answer="The original page confirmed the save. I did not submit it again.")
    report=write_report(None,saved["expires"],issue)
    report.pop("steps")
    if issue=="processed":
        report["write_turn"]=turn
    return report


def waiting_write():
    """Recover an interrupted save or a stored tool result. Never replay a write."""
    from app.services import activity, browser_draft, storage
    owner, turn = browser_draft.owner(), activity.chat_turn.get()
    if not owner or not turn:
        return
    with closing(storage.get_db_connection()) as db:
        history = db.execute("""SELECT id,role,content,tool_events,created_at FROM messages
            WHERE session_id=? ORDER BY rowid DESC LIMIT 51""", (owner,))
        rows = history.fetchmany(3)
        if interrupted := _interrupted_write(db, rows, owner, turn):
            return interrupted
        last_draft = False
        if len(rows)==3 and _receipt_question(rows[0]["content"]):
            try:
                source = _receipt_source(rows, history, turn)
            except (TypeError, ValueError, AttributeError):
                return
            if not source:
                return
            rows[1], rows[2], last_draft = source
    if len(rows) < 3:
        return
    request, reply, previous = rows[:3]
    if (request["id"] != turn or request["role"] != "user" or not write_followup(request["content"])
            or reply["role"] != "assistant" or previous["role"] != "user"):
        return
    try:
        events = json.loads(reply["tool_events"] or "[]")
        results = [e for e in events if e.get("type") == "tool_result"]
        if len(results) != 1 or results[0].get("name") != "browser_run_mission":
            return
        data = results[0]["data"]
        if data.get("chat_owner") != owner:
            return
        if data.get("status") == "completed":
            if (data.get("late_saved") is True and data.get("write_report") is True and not last_draft
                    and not data.get("write_issue") and write_followup(previous["content"])
                    and "The original page confirmed the save." in reply["content"]):
                expires=float(data["write_expires"])
                if time.time()<expires<=time.time()+900:
                    return dict(goal="Report the confirmed save.",token="write_"+reply["id"],
                                late_saved=True,expires=expires)
                return
            return _saved_draft(data, previous, reply, last_draft=last_draft)
        proof = data.get("confirmed_write")
        if data.get("status") != "needs_input" or (not data.get("write_issue") and not confirmation(request["content"])):
            return
        issue = data.get("write_issue")
        if issue is not None and issue not in WRITE_WARNINGS:
            return
        uncertain = issue is not None or data.get("unverified_account_write") is True
        if uncertain:
            # An inconclusive save is a reason to stop, never a receipt or
            # authorization to retry. Do not restore the old task or tab.
            if proof is not None or data.get("awaiting_signin"):
                return
        elif (not isinstance(proof, str) or proof not in reply["content"]
                or not re.fullmatch(r"The page confirmed (?:the save|receipt [a-zA-Z0-9_, -]+)\.", proof)):
            return
        if data.get("account_return"):
            if data.get("goal") != previous["content"].strip():
                return
            expires = reply["created_at"] + 900
        elif data.get("write_report") and (write_followup(previous["content"]) if issue else confirmation(previous["content"])):
            expires = float(data["write_expires"])
        elif issue and not data.get("write_report") and data.get("write_turn") == previous["id"]:
            expires = reply["created_at"] + 900
        else:
            return
        now = time.time()
        if now < expires <= now+900:
            # Route a read-only report, never the original task or browser target.
            return dict(goal="Report the unverified save." if uncertain else "Report the confirmed write.",
                        token="write_"+reply["id"],
                        confirmed_write=proof, write_issue=issue, expires=expires,
                        write_turn=data.get("write_turn") if issue=="processed" else None)
    except (KeyError, TypeError, ValueError, AttributeError):
        return


def write_report(proof, expires, issue=None):
    from app.services import browser_draft
    if issue in WRITE_WARNINGS and proof is None:
        return dict(status="needs_input", steps=[], chat_owner=browser_draft.owner(),
                    write_report=True, write_issue=issue, write_expires=expires,
                    final_answer=WRITE_WARNINGS[issue] + " I did not repeat the action.")
    if proof is None:
        return dict(status="needs_input", steps=[], chat_owner=browser_draft.owner(),
                    write_report=True, unverified_account_write=True, write_expires=expires,
                    final_answer="A save may have gone through before the pause. Check the account and the saved "
                                 "result on the original page. I did not repeat the action.")
    return dict(status="needs_input", steps=[], chat_owner=browser_draft.owner(),
                write_report=True, confirmed_write=proof, write_expires=expires,
                final_answer=proof + " I did not repeat the action. Tell me which remaining steps to work on.")


def remember_account(saved):
    """Only store opaque checks and routing IDs. Recover the goal from chat history."""
    from app.services import activity, browser_choice, storage
    prior = saved["previous"]
    owner, turn, goal = prior["chat_owner"], activity.chat_turn.get(), prior["goal"]
    port, tab, _, address = saved["target"]
    requested = browser_choice.requested_account(goal)
    if (not turn or not saved["instance"] or not saved["form"] or saved["write_attempted"]
            or activity.origin.get() != "chat:"+owner or not address or (requested and requested != address)):
        return
    token = secrets.token_hex(16)
    binding = [owner, turn, saved["instance"], saved["url"]]
    linked = prior.get("linked_handoff")
    if linked:
        binding.append("linked_handoff")
        if prior.get("linked_count"):
            binding.append(prior["linked_count"])
    if not requested:
        binding.append(address)
    proof = _proof(token, tab, port, binding, goal)
    form = (_proof(token, tab, port, saved["form"], proof) if linked else
            hashlib.sha256((token+saved["form"]).encode()).hexdigest())
    now = time.time()
    with closing(storage.get_db_connection()) as db, db:
        row = db.execute("SELECT id,role,content FROM messages WHERE session_id=? ORDER BY rowid DESC LIMIT 1",
                         (owner,)).fetchone()
        if not row or row["id"] != turn or row["role"] != "user" or (not linked and row["content"].strip() != goal):
            return
        db.execute("""CREATE TABLE IF NOT EXISTS chat_chrome_wait (
            session_id TEXT PRIMARY KEY, turn TEXT, token TEXT, tab TEXT, port INTEGER,
            proof TEXT, form TEXT, expires REAL)""")
        db.execute("DELETE FROM chat_chrome_wait WHERE expires<=?", (now,))
        db.execute("INSERT OR REPLACE INTO chat_chrome_wait VALUES(?,?,?,?,?,?,?,?)",
                   (owner, turn, token, tab, port, proof, form, now+900))
    saved["token"] = token


def waiting_account():
    from app.services import activity, browser_draft, storage
    owner, turn = browser_draft.owner(), activity.chat_turn.get()
    if not owner or not turn:
        return
    with closing(storage.get_db_connection()) as db:
        if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='chat_chrome_wait'").fetchone():
            return
        item = db.execute("SELECT * FROM chat_chrome_wait WHERE session_id=?", (owner,)).fetchone()
        if not item:
            return
        rows = db.execute("SELECT id,role,content,tool_events FROM messages WHERE session_id=? ORDER BY rowid DESC LIMIT 11",
                          (owner,)).fetchall()
    if not rows or rows[0]["id"] != turn:
        return
    # An early Continue while the account is still wrong must leave the same
    # request recoverable. Never skip an unrelated instruction or a completed turn.
    for n in range(0, len(rows)-2, 2):
        request, reply, previous = rows[n:n+3]
        if (request["role"]!="user" or not confirmation(request["content"])
                or reply["role"]!="assistant" or previous["role"]!="user"):
            return
        try:
            results = [e["data"] for e in json.loads(reply["tool_events"] or "[]")
                       if e.get("type") == "tool_result" and e.get("name") == "browser_run_mission"]
        except (KeyError, TypeError, ValueError, AttributeError):
            return
        if len(results)>1 or (results and not isinstance(results[0], dict)):
            return
        pause = results[0] if results else {}
        if previous["id"] == item["turn"]:
            if pause.get("linked_handoff"):
                # The user picked an email on this turn. The original goal is
                # authenticated by the page proof before attaching or editing.
                if (n==0 and pause.get("account_return") and pause.get("chat_owner")==owner
                        and pause.get("status")=="needs_input" and isinstance(pause.get("goal"),str)):
                    return dict(item, goal=pause["goal"], linked_handoff=True,
                                linked_count=pause.get("linked_count", 0))
                return
            if "awaiting_signin" in pause:
                if (pause["awaiting_signin"] and pause.get("account_return") and pause.get("chat_owner")==owner
                        and pause.get("goal")==previous["content"].strip() and pause.get("status")=="needs_input"):
                    return dict(item, goal=previous["content"].strip())
                return
            # Older chat records predate the structured pause reason.
            if "same tab and say Continue within 15 minutes" in reply["content"]:
                return dict(item, goal=previous["content"].strip())
            return
        if pause.get("missing_tab") and pause.get("status")=="needs_input":
            continue
        if "I couldn't verify the original Chrome tab, page and account." not in reply["content"]:
            return


def waiting_mail():
    """Only restore the original choice across consecutive requests for a reminder."""
    from app.services import activity, browser_draft, mail_results, storage
    owner, turn = browser_draft.owner(), activity.chat_turn.get()
    if not owner or not turn:
        return
    with closing(storage.get_db_connection()) as db:
        saved = None
        if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='chat_chrome_wait'").fetchone():
            saved = db.execute("SELECT * FROM chat_chrome_wait WHERE session_id=?", (owner,)).fetchone()
        rows = db.execute("SELECT id,role,content,tool_events FROM messages WHERE session_id=? ORDER BY rowid DESC LIMIT 11",
                          (owner,)).fetchall()
    if len(rows)<3 or rows[0]["id"]!=turn or rows[0]["role"]!="user":
        return
    reminders=[]
    for n in range(1,len(rows)-1,2):
        reply, request = rows[n:n+2]
        if reply["role"]!="assistant" or request["role"]!="user":
            return
        try:
            events=json.loads(reply["tool_events"] or "[]")
            if not events:
                reminders.append((request["content"],reply["content"]))
                continue
            results=[e for e in events if e.get("type")=="tool_result"]
            if len(results)!=1 or results[0]["name"]!="browser_run_mission":
                return
            data=results[0]["data"]
            info=data["mail_results"]
            goal=request["content"].strip()
            if (not data.get("account_return") or data.get("chat_owner")!=owner or data.get("goal")!=goal
                    or data.get("status")!="needs_input" or data.get("mail_turn")!=request["id"]
                    or not mail_results.intent(goal) or not 2<=info["count"]<=9
                    or not re.fullmatch("[0-9a-f]{64}",info["digest"])):
                return
            # A cleared or expired checkpoint may explain a choice, but
            # cannot authorize connecting to a browser or opening a message.
            if not saved or saved["turn"]!=request["id"] or not time.time()<saved["expires"]<=time.time()+900:
                saved={"token":None}
                info=dict(info,time=0)
            prior=dict(chat_owner=owner,goal=goal,status="needs_input",mail_turn=rows[2]["id"],
                       mission_id=saved["token"],account_return=True,mail_results=info,mail_question=data["final_answer"])
            if any(answer.strip()!=mail_results.reminder(info["count"]) or not mail_results.needs_reminder(query,prior)
                   for query,answer in reminders):
                return
            if mail_results.needs_reminder(rows[0]["content"],prior) or mail_results.reply(rows[0]["content"],prior) is not None:
                return dict(saved,goal=goal,previous=prior)
        except (TypeError,ValueError,KeyError,AttributeError):
            return
        return


def consume_account(saved):
    if not saved.get("token"):
        return True
    from app.services import storage
    with closing(storage.get_db_connection()) as db, db:
        return db.execute("DELETE FROM chat_chrome_wait WHERE session_id=? AND token=? AND expires>?",
                          (saved["previous"]["chat_owner"], saved["token"], time.time())).rowcount==1


async def recover_account(browser, token, goal, *, diagnostic=None, mail=False):
    """Rebuild a paused account task from the exact surviving Chrome document."""
    from app.services import browser_choice
    pending = waiting_mail if mail else waiting_account
    item = pending()
    if (not token or not item or item["token"] != token or item["goal"] != goal or browser.claimed_tab_id
            or browser.pending_submit or browser.pending_draft_export or browser._mission_steers
            or not time.time() < item["expires"] <= time.time()+900):
        return
    port, tab, owner = item["port"], item["tab"], item["session_id"]
    address = browser_choice.requested_account(goal)
    if port not in await asyncio.to_thread(browser_choice.ports, browser.sandbox_port):
        return
    info = await browser.identify_chrome(port)
    instance = info.get("browser_instance")
    if not instance or info.get("kind") != "user_chrome":
        return
    pages = json.loads(await browser._devtools(f"http://127.0.0.1:{port}/json", 2))
    url = next((p.get("url") for p in pages if p.get("type")=="page" and p.get("id")==tab), None)
    if not url:
        if diagnostic is not None and isinstance(pages, list) and not any(p.get("id")==tab for p in pages):
            diagnostic["missing_tab"] = True
        return
    binding = [owner, item["turn"], instance, url]
    linked = item.get("linked_handoff", False)
    if linked:
        binding.append("linked_handoff")
        if item.get("linked_count"):
            binding.append(item["linked_count"])
    if not address:
        address = await browser_choice.visible_account(browser, port, {"id":tab, "url":url})
        if not address:
            return
        binding.append(address)
    if item["proof"] != _proof(token, tab, port, binding, goal):
        return
    parsed = urlsplit(url)
    if (not await browser_choice.account_matches(browser, port, {"id":tab,"url":url}, address)
            or browser.claimed_tab_id or pending() != item):
        return
    result = await browser.adopt_user_chrome(port=port, expected_instance=instance)
    if not result.get("success"):
        return
    form = await browser_choice.form_stamp(browser, port, tab, url, bind_document=linked)
    if not form or (_proof(token, tab, port, form, item["proof"]) if linked else
                    hashlib.sha256((token+form).encode()).hexdigest())!=item["form"]:
        form = None
    prior = item["previous"] if mail else dict(mission_id=token, chat_owner=owner, goal=goal, account_return=True,
                 log=["Resuming in the original tab after a restart. Check the existing values before acting."])
    if linked:
        prior.update(linked_handoff=True, linked_turn=item["turn"], linked_count=item.get("linked_count", 0))
    return dict(token=token, mission=token, target=(port, tab, (parsed.scheme, parsed.netloc), address),
                previous=prior, form=form, instance=instance, url=url, context="", write_attempted=False,
                until=time.monotonic()+item["expires"]-time.time())


def remember_popup(saved):
    """Bind the next chat reply to the surviving tab without storing its URL or values."""
    from app.services import storage
    prior = saved["previous"]
    owner, turn, goal = prior["chat_owner"], saved["turn"], prior["goal"]
    token = secrets.token_hex(16)
    binding = [owner, turn, prior["mission_id"], saved["instance"], saved["url"]]
    page = _proof(token, saved["tab"], saved["port"], binding, goal)
    proof = page + ":" + _proof(token, saved["tab"], saved["port"], saved["form"], page)
    now = time.time()
    with closing(storage.get_db_connection()) as db, db:
        row = db.execute("SELECT id,role,content FROM messages WHERE session_id=? ORDER BY rowid DESC LIMIT 1",
                         (owner,)).fetchone()
        if not row or row["id"] != turn or row["role"] != "user" or row["content"].strip() != goal:
            return
        db.execute("""CREATE TABLE IF NOT EXISTS chat_popup_wait (
            session_id TEXT PRIMARY KEY, turn TEXT, token TEXT, tab TEXT, port INTEGER,
            proof TEXT, expires REAL)""")
        db.execute("DELETE FROM chat_popup_wait WHERE expires<=?", (now,))
        db.execute("INSERT OR REPLACE INTO chat_popup_wait VALUES(?,?,?,?,?,?,?)",
                   (owner, turn, token, saved["tab"], saved["port"], proof, now+900))
    saved["popup_token"] = token


def remember_lookup(owner, saved):
    """Store opaque page identity and fingerprints, never the URL, query or receipt text."""
    from app.services import desktop_resume, storage
    turn, goal, tab, port = saved["turn"], saved["goal"], saved["tab"], saved["port"]
    token = secrets.token_hex(16)
    now = time.time()
    expires = now + min(900, saved["until"] - time.monotonic())
    prior = saved.get("prior_codes")
    if prior is None:
        prior = [token, [_proof(token, tab, port, code.casefold(), "prior") for code in saved["baseline"][1]]]
    meta = json.dumps([saved["baseline"][0], prior], separators=(",",":"))
    binding = [owner, turn, saved["mission_id"], saved["instance"], saved["url"], meta, saved["query"].casefold()]
    page = _proof(token, tab, port, binding, goal)
    proof = page + ":" + _proof(token, tab, port, saved["form"], page)
    with closing(storage.get_db_connection()) as db, db:
        db.execute("BEGIN IMMEDIATE")
        row = db.execute("SELECT id,role,content FROM messages WHERE session_id=? ORDER BY rowid DESC LIMIT 1",
                         (owner,)).fetchone()
        if (not row or row["id"] != turn or row["role"] != "user" or expires <= time.time() or
                (row["content"].strip() != goal and not desktop_resume.command(row["content"]))):
            return None
        db.execute("""CREATE TABLE IF NOT EXISTS chat_lookup_wait (
            session_id TEXT PRIMARY KEY, turn TEXT, token TEXT, tab TEXT, port INTEGER,
            proof TEXT, expires REAL, meta TEXT)""")
        db.execute("DELETE FROM chat_lookup_wait WHERE expires<=?", (now,))
        db.execute("INSERT OR REPLACE INTO chat_lookup_wait VALUES(?,?,?,?,?,?,?,?)",
                   (owner, turn, token, tab, port, proof, expires, meta))
    return token


def consume_lookup(owner, saved):
    """A live and a restarted worker must not both consume the same pause."""
    from app.services import activity, storage
    token = saved.get("lookup_token")
    if not token:
        return True
    with closing(storage.get_db_connection()) as db, db:
        db.execute("BEGIN IMMEDIATE")
        return db.execute("""DELETE FROM chat_lookup_wait WHERE session_id=? AND token=? AND expires>?
                          AND ?=(SELECT id FROM messages WHERE session_id=? AND role='user'
                                 ORDER BY created_at DESC,rowid DESC LIMIT 1)""",
                          (owner, token, time.time(), activity.chat_turn.get(), owner)).rowcount == 1


def prior_lookup_code(saved, code):
    if not saved.get("prior_codes"):
        return False
    salt, codes = saved["prior_codes"]
    return _proof(salt, saved["tab"], saved["port"], code.casefold(), "prior") in codes


def waiting_lookup():
    return _waiting_tab(lookup=True)


def waiting_popup():
    return _waiting_tab(lookup=False)


def _waiting_tab(*, lookup):
    from app.services import activity, browser_draft, desktop_resume, storage
    owner, turn = browser_draft.owner(), activity.chat_turn.get()
    if not owner or not turn:
        return
    with closing(storage.get_db_connection()) as db:
        table = "chat_lookup_wait" if lookup else "chat_popup_wait"
        if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)).fetchone():
            return
        item = db.execute(f"SELECT * FROM {table} WHERE session_id=?", (owner,)).fetchone()
        if not item:
            return
        rows = db.execute("SELECT id,role,content,tool_events FROM messages WHERE session_id=? ORDER BY rowid DESC LIMIT 3",
                          (owner,)).fetchall()
    if len(rows)!=3:
        return
    request, reply, previous = rows
    if (request["id"]!=turn or request["role"]!="user" or reply["role"]!="assistant"
            or not desktop_resume.command(request["content"])
            or previous["id"]!=item["turn"] or previous["role"]!="user"):
        return
    try:
        pause, = [e["data"] for e in json.loads(reply["tool_events"] or "[]")
                  if e.get("type")=="tool_result" and e.get("name")=="browser_run_mission"]
    except (KeyError, TypeError, ValueError, AttributeError):
        return
    if (isinstance(pause,dict) and pause.get("lookup_handoff" if lookup else "popup_handoff") and pause.get("mission_id")
            and pause.get("status")=="needs_input" and pause.get("chat_owner")==owner
            and pause.get("tab_id")==item["tab"] and pause.get("goal")
            and (pause["goal"]==previous["content"].strip()
                 or (lookup and desktop_resume.command(previous["content"])))):
        return dict(item, goal=pause["goal"], mission_id=pause["mission_id"])


def consume_popup(saved):
    if not saved.get("popup_token"):
        return True
    from app.services import storage
    with closing(storage.get_db_connection()) as db, db:
        return db.execute("DELETE FROM chat_popup_wait WHERE session_id=? AND token=? AND expires>?",
                          (saved["previous"]["chat_owner"], saved["popup_token"], time.time())).rowcount==1


async def recover_popup(browser, mission, goal):
    return await _recover_tab(browser, mission, goal, lookup=False)


async def recover_lookup(browser, mission, goal):
    return await _recover_tab(browser, mission, goal, lookup=True)


async def _recover_tab(browser, mission, goal, *, lookup):
    from app.services import browser_choice
    item = await asyncio.to_thread(waiting_lookup if lookup else waiting_popup)
    if (not item or item["mission_id"]!=mission or item["goal"]!=goal or browser.claimed_tab_id
            or browser.pending_submit or browser.pending_draft_export or browser._mission_steers
            or not time.time() < item["expires"] <= time.time()+900):
        return
    port, tab, owner = item["port"], item["tab"], item["session_id"]
    if port not in await asyncio.to_thread(browser_choice.ports, browser.sandbox_port):
        return
    info = await browser.identify_chrome(port)
    instance = info.get("browser_instance")
    if not instance or info.get("kind")!="user_chrome":
        return
    pages = json.loads(await browser._devtools(f"http://127.0.0.1:{port}/json", 2))
    url = next((p.get("url") for p in pages if p.get("type")=="page" and p.get("id")==tab), None)
    binding = [owner, item["turn"], mission, instance, url]
    page, _, expected = item["proof"].partition(":")
    if lookup:
        identity, prior_codes = json.loads(item["meta"])
        candidates = re.findall(r"[a-zA-Z0-9_-]{4,60}", goal)
        query = next((v for v in candidates if any(c.isdigit() for c in v)
                      and page == _proof(item["token"], tab, port, binding + [item["meta"],v.casefold()], goal)), None)
        if not query:
            return
        binding.extend([item["meta"],query.casefold()])
    if (not url or not expected or browser.claimed_tab_id
            or page != _proof(item["token"], tab, port, binding, goal)):
        return
    result = await browser.adopt_user_chrome(port=port, expected_instance=instance)
    if not result.get("success"):
        return
    form = await browser_choice.form_stamp(browser, port, tab, url, bind_document=True)
    if not form or expected!=_proof(item["token"], tab, port, form, page):
        return
    if lookup:
        return dict(mission_id=mission, goal=goal, turn=item["turn"], tab=tab, port=port,
                    instance=instance, url=url, form=form, context="", query=query,
                    baseline=(tuple(identity), [], False), prior_codes=prior_codes, lookup_token=item["token"],
                    until=time.monotonic()+item["expires"]-time.time())
    prior = dict(mission_id=mission, chat_owner=owner, goal=goal,
                 log=["Already opened the linked form. Continue here without reopening it."])
    return dict(previous=prior, popup_token=item["token"], turn=item["turn"], tab=tab, port=port,
                instance=instance, url=url, form=form, context="",
                until=time.monotonic()+item["expires"]-time.time())
