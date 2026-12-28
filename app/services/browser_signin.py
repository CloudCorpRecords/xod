"""Short-lived continuation after an initial navigation hits a login wall."""
import asyncio
from contextlib import closing
import hashlib
import json
import logging
import secrets
import re
import time
from urllib.parse import urlsplit

STOP = ("I couldn't verify the original tab and requested page after sign-in. "
        "Return to the requested page in that same tab and say Continue, or repeat the request.")


def confirmation(text):
    return bool(re.fullmatch(
        r"(?:(?:i(?:['’]m| am| have)?\s+)?(?:signed|logged) in(?: now)?[.,! ]*)?"
        r"(?:please )?(?:continue|resume|keep going|carry on)[.!]?",text.strip(),re.I))


def remember(browser, record, target):
    if not (target and record.get("chat_owner") and browser.claimed_tab_id
            and browser.claimed_tab_id == browser.active_tab_id):
        return False
    url = urlsplit(target)
    if url.scheme != "https" or not url.hostname or url.username is not None or url.password is not None:
        return False
    browser._signin_return = dict(tab=browser.claimed_tab_id,mode=browser.browser_mode,
        port=browser.active_port(),target=target,goal=record["goal"],owner=record["chat_owner"],
        expires=time.monotonic()+900)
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
    now = time.time()
    with closing(storage.get_db_connection()) as db, db:
        db.execute("""CREATE TABLE IF NOT EXISTS chat_signin_wait (
            session_id TEXT PRIMARY KEY, turn TEXT, token TEXT, tab TEXT, proof TEXT, expires REAL)""")
        db.execute("DELETE FROM chat_signin_wait WHERE expires<=?",(now,))
        db.execute("INSERT OR REPLACE INTO chat_signin_wait VALUES(?,?,?,?,?,?)",
                   (saved["owner"],turn,token,saved["tab"],proof,now+900))
    saved["token"] = token


def _consume(saved):
    """A surviving process and a replacement cannot both resume the same handoff."""
    if not saved.get("token"):
        return True
    from app.services import storage
    with closing(storage.get_db_connection()) as db, db:
        return db.execute("DELETE FROM chat_signin_wait WHERE session_id=? AND token=? AND expires>?",
                          (saved["owner"],saved["token"],time.time())).rowcount==1


def waiting():
    """Only the next user turn can resume a saved request after a restart."""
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
        rows = db.execute("SELECT id,role,content FROM messages WHERE session_id=? "
                          "ORDER BY rowid DESC LIMIT 3", (owner,)).fetchall()
    if (len(rows)==3 and rows[0]["id"]==turn and rows[0]["role"]=="user"
            and confirmation(rows[0]["content"]) and rows[1]["role"]=="assistant"
            and "same tab and say Continue within 15 minutes" in rows[1]["content"]
            and rows[2]["role"]=="user" and rows[2]["id"]==item["turn"]):
        return dict(item, goal=rows[2]["content"].strip())


async def reconnect(browser, token, goal):
    """Under the mission lock, recover only an existing sandbox tab. Never navigate."""
    if (browser.latest_mission or browser.pending_submit or browser.claimed_tab_id
            or browser.browser_mode!="sandbox" or browser._mission_steers):
        return False
    item = waiting()
    if (not item or token!=item["token"] or goal!=item["goal"]
            or not time.time()<item["expires"]<=time.time()+900):
        return False
    if await asyncio.to_thread(browser._probe_devtools,2.5)!="ready":
        return False
    tabs = (await browser.manage_tabs("list")).get("tabs",[])
    target = next((t.get("url") for t in tabs if t.get("id")==item["tab"]),None)
    port = browser.active_port()
    if not target or _proof(token,item["tab"],port,target,goal)!=item["proof"]:
        return False
    owner = item["session_id"]
    now = time.time()
    if browser.browser_mode!="sandbox" or waiting()!=item:
        return False
    browser._signin_return = dict(tab=item["tab"],mode="sandbox",port=port,target=target,goal=goal,token=token,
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
        if not any(t.get("id")==saved["tab"] and t.get("url")==saved["target"] for t in tabs):
            return None
        browser._mission_claim_id = record["mission_id"]
        pinned = await browser.claim_tab(saved["tab"],owner="mission:"+record["mission_id"])
        if (pinned.get("success") and browser.active_tab_id==browser.claimed_tab_id==saved["tab"]
                and browser.current_url==saved["target"] and browser.active_port()==saved["port"]
                and browser.browser_mode==saved["mode"] and _consume(saved)):
            return pinned
    except Exception:
        return None
    return None
