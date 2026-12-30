"""No browser, accounts or model. Fail closed if a sign-in handoff changes."""
import asyncio
import json
import os
import sqlite3
import tempfile
import time
from contextlib import closing
from unittest.mock import patch
from pathlib import Path
import sys
from types import SimpleNamespace
from unittest.mock import AsyncMock

sys.path.insert(0,os.environ.get("XOD_BENCH_BACKEND",str(Path(__file__).resolve().parents[2])))
from app.services import browser_signin as S


def retry_history():
    from app.services import activity, storage
    with tempfile.TemporaryDirectory() as temp:
        def connect():
            db=sqlite3.connect(Path(temp)/"test.db")
            db.row_factory=sqlite3.Row
            return db
        goal="Read the heading"
        def reply(answer, **extra):
            data=dict(status="needs_input", chat_owner="one", goal=goal, signin_return=True,
                      final_answer=answer, step_count=0)
            data.update(extra)
            return json.dumps([dict(type="tool_result",name="browser_run_mission",data=data)])
        start="Return to the requested page in the same tab and say Continue within 15 minutes."
        with closing(connect()) as db, db:
            db.executescript("""CREATE TABLE messages (session_id,id,role,content,tool_events);
                              CREATE TABLE chat_signin_wait (session_id,turn,token,expires);""")
            db.execute("INSERT INTO chat_signin_wait VALUES('one','0','test',?)",(time.time()+600,))
            db.executemany("INSERT INTO messages VALUES('one',?,?,?,?)",[
                ("0","user",goal,None),("1","assistant",start,reply(start)),
                ("2","user","continue",None),("3","assistant",S.STOP,reply(S.STOP)),
                ("4","user","please resume",None),("5","assistant",S.STOP,reply(S.STOP)),
                ("6","user","I'm signed in now, continue",None)])
        origin=activity.origin.set("chat:one")
        turn=activity.chat_turn.set("6")
        try:
            with patch.object(storage,"get_db_connection",connect), closing(connect()) as db:
                assert S.waiting()["goal"]==goal
                for change in [dict(chat_owner="another"),dict(goal="different"),dict(status="completed"),
                               dict(step_count=1),dict(signin_return=False),dict(final_answer="unrelated")]:
                    db.execute("UPDATE messages SET tool_events=? WHERE id='3'",(reply(S.STOP,**change),))
                    db.commit()
                    assert not S.waiting(), change
                db.execute("UPDATE messages SET tool_events=? WHERE id='3'",(reply(S.STOP),))
                db.execute("UPDATE messages SET content='cancel this' WHERE id='2'")
                db.commit()
                assert not S.waiting()
                db.execute("UPDATE messages SET content='continue' WHERE id='2'")
                db.commit()
                saved=dict(owner="one",token="test")
                assert S.waiting()["goal"]==goal
                db.execute("INSERT INTO messages VALUES('one','7','user','stop',NULL)")
                db.commit()
                assert not S.waiting() and not S._consume(saved)
                db.execute("DELETE FROM messages WHERE id='7'")
                db.commit()
                assert S._consume(saved) and not S._consume(saved)
                db.execute("INSERT INTO chat_signin_wait VALUES('one','0','test',?)",(time.time()+600,))
                db.execute("UPDATE messages SET content='Do not continue' WHERE id='6'")
                db.commit()
                assert not S.waiting()
                assert S.waiting(cancel=True)["goal"] == goal
                assert S.interrupt("Do not continue")[1] == "test"
                assert not S._consume(saved) and not S.interrupt("Do not continue")
                print("PASS a stop consumes only the current login and cannot be replayed")
                print("PASS early retries, unrelated messages, stale turns, changed evidence and one-time consumption")
        finally:
            activity.chat_turn.reset(turn)
            activity.origin.reset(origin)


async def run():
    retry_history()
    for stop in ["stop", "never mind", "Cancel the browser task", "Don't continue", "Never mind, cancel that"]:
        assert S.CANCEL.fullmatch(stop)
    for unrelated in ["continue", "please don't cancel", "cancel my flight", "stop and open a new tab"]:
        assert not S.CANCEL.fullmatch(unrelated)
    waiting = dict(owner="one", token="abc", goal="title")
    paused = dict(chat_owner="one", goal="title", status="needs_input", signin_return=True)
    browser = SimpleNamespace(_signin_return=waiting, latest_mission=paused)
    S.retire(browser, "other", "abc", "cancelled")
    S.retire(browser, "one", "stale", "cancelled")
    assert browser._signin_return and paused["signin_return"]
    S.retire(browser, "one", "abc", "cancelled")
    assert browser._signin_return is None and paused["status"] == "cancelled"
    assert not S.resume_signin(browser, "Continue") and S.idle_after_other_chat(browser, "other")
    browser = SimpleNamespace(sandbox_port=5555, active_tab_id="login", claimed_tab_id=None,
                              manage_tabs=AsyncMock(return_value={"success":False}))
    with patch.object(S, "_waiting_tabs", return_value={"login"}):
        assert not await S.separate_navigation(browser)
        browser.manage_tabs.assert_awaited_once_with("new", url="about:blank")
        browser.manage_tabs.reset_mock()
        browser.claimed_tab_id="login"
        assert not await S.separate_navigation(browser)
        browser.manage_tabs.assert_not_called()
        browser.claimed_tab_id=None
        browser.active_tab_id="work"
        browser.manage_tabs.return_value={"tabs":[{"id":t,"type":"page"} for t in ("login","work")]}
        assert await S.separate_navigation(browser)
        browser.manage_tabs.assert_awaited_once_with("list")
    print("PASS protected login tab, failed tab creation and reuse of separate work tab")
    from app.services import browser_labels
    for text in ["Continue", "I'm signed in now, continue", "Logged in. Please resume!", "keep going"]:
        assert S.confirmation(text)
    for text in ["continue and submit", "don't continue", "resume with a different account"]:
        assert not S.confirmation(text)
    browser = SimpleNamespace(_signin_return={"token":"one"})
    for text in ["I'm signed in now", "logged in!", "I just signed in.", "im now logged in"]:
        assert S.signin_reply(text) and not S.confirmation(text)
        with patch.object(S, "waiting", side_effect=[None, {"token":"two"}, {"token":"one"}]):
            assert not S.resume_signin(browser, text)
            assert not S.resume_signin(browser, text)
            assert S.resume_signin(browser, text)
    for text in ["I am not signed in", "logged in?", "signed in, submit", "I signed in elsewhere", "done"]:
        assert not S.signin_reply(text)
    for status in ("running", "needs_input", "needs_confirmation", "completed"):
        browser.latest_mission = dict(chat_owner="two", status=status)
        assert S.idle_after_other_chat(browser, "one") == (status=="completed")
        assert not S.idle_after_other_chat(browser, "two")
    browser.latest_mission = dict(chat_owner="two", goal="title", status="needs_input", signin_return=True)
    browser._signin_return = dict(owner="two", goal="title", token="ticket", mode="sandbox")
    browser.claimed_tab_id = browser.pending_submit = browser.pending_draft_export = None
    assert S.idle_after_other_chat(browser, "one")
    for key in ("claimed_tab_id", "pending_submit", "pending_draft_export"):
        setattr(browser, key, "busy")
        assert not S.idle_after_other_chat(browser, "one")
        setattr(browser, key, None)
    for key in ("token", "owner", "goal", "mode"):
        with patch.dict(browser._signin_return, {key:None}):
            assert not S.idle_after_other_chat(browser, "one")
    browser.browser_mode, browser._mission_steers = "sandbox", []
    item = dict(session_id="two", goal="title", token="ticket", expires=time.time()+60)
    with patch.object(S, "waiting", return_value=item):
        assert await S.reconnect(browser, "ticket", "title")
        assert not await S.reconnect(browser, "stale", "title")
        assert not await S.reconnect(browser, "ticket", "heading")
        browser._signin_return["token"] = "different"
        assert not await S.reconnect(browser, "ticket", "title")
    print("PASS overlapping login pauses reject a busy tab, changed token or unrelated goal")
    print("PASS short login updates require the same pause and never authorize submission")
    target="https://portal.example/account"
    assert not browser_labels.requested_url(f"Go to {target} and tell me the title and submit")
    restored=SimpleNamespace(browser_mode="sandbox")
    tabs=[dict(type="page",id=k,url=target) for k in ("original","decoy")]
    stamp=S._entry_stamp("profile","key")
    with patch.object(S,"_profile",AsyncMock(return_value="profile")) as profile, patch.object(
            S,"_entries",AsyncMock(side_effect=[["key"],["other"],["key"],["key"]])) as entries:
        assert await S._restored_tab(restored,tabs,target,stamp)=="original"
        assert not await S._restored_tab(restored,tabs,target,stamp)
        profile.return_value="other profile"
        entries.side_effect=[["key"],["other"]]
        assert not await S._restored_tab(restored,tabs,target,stamp)
        restored.browser_mode="user_chrome"
        assert not await S._restored_tab(restored,tabs,target,stamp)
    print("PASS unique navigation entry required, cloned entry and different profile rejected")
    prior=dict(goal="Read my balance",chat_owner="one",mission_id="old")
    current=dict(prior,mission_id="new")
    sb=SimpleNamespace(active_tab_id="original",claimed_tab_id="original",browser_mode="sandbox",
                       active_port=lambda:12345,current_url="https://portal.example/login")
    for bad in ["","http://portal.example/account","https://user@portal.example/account"]:
        assert not S.remember(sb,prior,bad)
    assert S.remember(sb,prior,target)
    assert set(prior)=={"goal","chat_owner","mission_id","signin_return"}
    sb.claimed_tab_id=None
    sb.active_tab_id="decoy"
    sb.manage_tabs=AsyncMock(return_value=dict(tabs=[dict(id="decoy",url=target)]))
    sb.claim_tab=AsyncMock()
    assert not await S.restore(sb,current,prior)
    sb.manage_tabs.return_value["tabs"].append(dict(id="original",url=target+"?other"))
    assert not await S.restore(sb,current,prior)
    sb.manage_tabs.return_value["tabs"][-1]["url"]=target
    for changes in [dict(goal="different"),dict(chat_owner="two")]:
        assert not await S.restore(sb,dict(current,**changes),prior)
    for key,value in [("mode","user_chrome"),("port",12346),("expires",0)]:
        saved=sb._signin_return[key]
        sb._signin_return[key]=value
        assert not await S.restore(sb,current,prior)
        sb._signin_return[key]=saved
    sb.claimed_tab_id="busy"
    assert not await S.restore(sb,current,prior)
    sb.claim_tab.assert_not_called()
    print("PASS other tab, changed URL, chat, goal, browser mode, endpoint, expiration and existing claim")
    sb.claimed_tab_id=None
    async def claim(tab,owner):
        assert tab=="original" and owner=="mission:new"
        sb.claimed_tab_id=sb.active_tab_id=tab
        return dict(success=True)
    sb.claim_tab=claim
    assert not await S.restore(sb,current,prior)
    sb.claimed_tab_id=None
    sb.current_url=target
    assert await S.restore(sb,current,prior)
    print("PASS page changed while claiming rejected and matching original tab reselected")
    data=dict(url=target,title="Book list",heads=[[1,"Books"],[2,"Mystery"],[2,"History"]])
    sb.evaluate_js=AsyncMock(return_value={"result":data})
    async def read(what):
        return await browser_labels.read(sb,f"Go to {target} and tell me the {what}.")
    assert await read("main heading")=="Books"
    assert await read("title")=="Book list"
    assert await read("section headings")=="- Mystery\n- History"
    assert not await read("title and log out")
    sb.evaluate_js.return_value={"result":dict(data, heads=[], ready=True, hasText=True)}
    assert await read("main heading") is False and await read("title")=="Book list"
    sb.evaluate_js.side_effect=[{"result":data},{"result":dict(data,title="Other")}]
    assert not await read("title")
    sb.active_tab_id="decoy"
    assert not await read("title")
    print("PASS heading, title, section list, changed page, decoy and compound request")


if __name__=="__main__":
    asyncio.run(run())
