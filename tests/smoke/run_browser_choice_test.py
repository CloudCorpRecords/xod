"""Run from repo root. --live launches one temporary Xod sandbox on a free port.
--live --delayed-popup checks whether a timer-driven popup hides a foreground draft.
"""
import asyncio
import json
import os
import sys
import tempfile
from pathlib import Path
from unittest.mock import patch

checkout = Path(__file__).resolve().parents[2]
backend = Path(os.environ.get("XOD_BENCH_BACKEND", str(checkout))).resolve()
sys.path[:0] = [str(backend), str(checkout)]
sandbox_dir = tempfile.TemporaryDirectory(prefix="xod_choice_", ignore_cleanup_errors=True)
root = sandbox_dir.name
os.environ.update(XOD_DATA_DIR=root, XOD_NO_UPDATE_CHECK="1", XOD_SPEECH="off",
                  PYTHON_KEYRING_BACKEND="tests.support.filekeyring.FileKeyring",
                  XOD_TEST_KEYRING_FILE=root + "/keys.json")
from app.services import browser_choice as bc, browser_ops, desktop_task
from app.services.browser_sandbox import BrowserSandboxService
from app.agent import tools
assert Path(bc.__file__).resolve().parents[2] == backend


def page(url, key="a"):
    return {"id": key, "url": url, "type": "page"}


async def delayed_link():
    from unittest.mock import AsyncMock
    sb = BrowserSandboxService()
    sb.browser_mode = "user_chrome"
    sb.cdp_port = 9222
    sb.attached_identity = dict(browser_instance="guest")
    sb.claimed_tab_id = sb.active_tab_id = "a"
    original, link = "https://inbox.test/message", "https://survey.test/form"
    for pages, expected in (
            ([page(link)], link),
            ([page(link, "other")], original),
            ([page(link), page(link, "other")], original),
            ([page(link+"/redirect")], original),
            ([], original)):
        sb.current_url = original
        sb._devtools = AsyncMock(side_effect=[json.dumps([page(original)]),json.dumps(pages)])
        await sb._wait_for_link_navigation(9222, "a", {"a"}, original, link)
        assert sb.current_url == expected and sb._devtools.await_count == 2
        assert all(c.args == ("http://127.0.0.1:9222/json",1) for c in sb._devtools.await_args_list)
    sb._navigate_internal = AsyncMock(side_effect=TimeoutError())
    sb.restart_browser = AsyncMock()
    result = await sb.navigate(link)
    assert result["outcome"]=="UNKNOWN" and not result["success"] and not result["retryable"]
    sb._navigate_internal.assert_awaited_once()
    sb.restart_browser.assert_not_called()
    from app.services.browser_catalog import price_sort, tab_comparison
    query = ("Use the Swag Labs tab where I'm signed in on Chrome. "
             "What are the two cheapest products and how much are they together?")
    assert tab_comparison(query + " Just look, don't change anything.")["count"] == "two"
    for extra in (" Add both to my cart.", " Sort them.", " Check another tab.", " Checkout."):
        assert not tab_comparison(query + extra)
    goal="In Chrome use my open https://www.example.org/inventory.html tab. Put the two cheapest products in my cart. Don't check out."
    assert price_sort(goal,"Sort products","Price (low to high)")
    assert price_sort("Show me the most expensive items","Sort items","Price: high to low")
    assert not price_sort(goal,"Sort products","Price (high to low)")
    assert not price_sort(goal,"Preferred delivery","Price (low to high)")
    assert not price_sort(goal+" Do not sort.","Sort products","Price (low to high)")
    assert not price_sort(goal,"Sort products","Price (low to high) and pay")
    assert not price_sort("Don't put the two cheapest products in my cart.","Sort products","Price (low to high)")
    from decimal import Decimal
    from app.services.browser_catalog import item_total_requested, item_summary
    request="Put the two cheapest products in my cart. Open the cart and tell me what's in it and the total. Don't check out."
    assert item_total_requested(request)
    assert not item_total_requested(request.replace("two","three"))
    assert not item_total_requested(request.replace("the total","the total including taxes"))
    summary=item_summary([(Decimal("7.99"),"$","First","1"),(Decimal("9.99"),"$","Second","2")])
    assert "$17.98" in summary and "$17.99" not in summary
    print("PASS adopted navigation timeout does not replay and product ordering stays scoped")
    print("PASS delayed navigation accepts only the exact URL on the claimed tab")


async def account_restart():
    from app.services import activity, browser_signin as signin, storage
    from contextlib import closing
    from unittest.mock import AsyncMock, Mock
    import concurrent.futures
    import time
    storage.init_db()
    owner = storage.create_session("Return to Chrome")["id"]
    goal = "Use Chrome signed in as me@example.test to save the draft"
    url = "https://example.test/private-link"
    origin = activity.origin.set("chat:"+owner)
    turn = activity.chat_turn.set(storage.add_message(owner,"user",goal)["id"])
    try:
        saved = dict(previous=dict(chat_owner=owner,goal=goal), form="field-signature", instance="browser-1",
                     target=(9222,"page",("https","example.test"),"me@example.test"), url=url,write_attempted=True)
        signin.remember_account(saved)
        assert "token" not in saved
        saved["write_attempted"]=False
        signin.remember_account(saved)
        with closing(storage.get_db_connection()) as db:
            contents=str(tuple(db.execute("SELECT * FROM chat_chrome_wait").fetchone()))
            assert not any(v in contents for v in (goal,"me@example.test",url,"field-signature","browser-1"))
        storage.add_message(owner,"assistant","Return to the same tab and say Continue within 15 minutes.")
        activity.chat_turn.set(storage.add_message(owner,"user","continue")["id"])
        assert signin.waiting_account()["goal"]==goal
        sb = BrowserSandboxService()
        sb.browser_mode = "user_chrome"
        sb.cdp_port = 9222
        sb.attached_identity = dict(browser_instance="browser-1")
        sb._account_pauses[owner] = dict(saved, mission="active", until=time.monotonic()+900,
            previous=dict(saved["previous"],mission_id="active"))
        for state, pages, missing in (
                ("slow", [], False), ("replaced", [], True),
                ("ready", [page(url,"different-id")], True),
                ("ready", [page(url,"page")], False)):
            with patch.object(sb,"_probe_devtools",return_value=state), \
                    patch.object(bc,"account_matches",return_value=False), \
                    patch.object(sb,"_devtools",return_value=json.dumps(pages)), \
                    patch.object(sb,"_run_browser_mission_unlocked") as dispatch:
                result = await sb.run_browser_mission(goal,start_url="current",account_return="active")
                dispatch.assert_not_called()
                assert result["status"]=="needs_input" and bool(result.get("missing_tab"))==missing, result
        print("PASS distinguishes slow Chrome and changed accounts from replaced browsers and missing tabs")
        other=activity.origin.set("chat:other")
        assert not signin.waiting_account()
        activity.origin.reset(other)
        browser=Mock(claimed_tab_id=None,pending_submit=None,pending_draft_export=None,_mission_steers=(),
                     sandbox_port=9300,identify_chrome=AsyncMock(return_value=dict(kind="user_chrome",browser_instance="browser-2")),
                     _devtools=AsyncMock(return_value=json.dumps([dict(id="page",url=url,type="page")])),
                     adopt_user_chrome=AsyncMock(return_value=dict(success=True)))
        with patch.object(bc,"ports",return_value=[9222]), patch.object(bc,"account_matches",return_value=True), \
             patch.object(bc,"form_stamp",return_value=saved["form"]):
            assert not await signin.recover_account(browser,saved["token"],goal)
            browser.adopt_user_chrome.assert_not_called()
            browser.identify_chrome.return_value["browser_instance"]="browser-1"
            restored=await signin.recover_account(browser,saved["token"],goal)
            assert restored["target"]==saved["target"]
            with closing(storage.get_db_connection()) as db, db:
                db.execute("UPDATE chat_chrome_wait SET expires=?", (time.time()-1,))
            assert not await signin.recover_account(browser,saved["token"],goal)
            assert not signin.consume_account(saved)
            with closing(storage.get_db_connection()) as db, db:
                db.execute("UPDATE chat_chrome_wait SET expires=?", (time.time()+30,))
            storage.add_message(owner,"assistant","Unrelated work")
            activity.chat_turn.set(storage.add_message(owner,"user","continue")["id"])
            assert not signin.waiting_account()
            with concurrent.futures.ThreadPoolExecutor(2) as pool:
                assert sum(pool.map(signin.consume_account,[saved,restored]))==1
        print("PASS restart checks chat, browser replacement, expiry, intervening messages and one-time consumption")
        # A link selected in a follow-up is bound to the original request
        # even though the selection itself contains no field instructions.
        activity.chat_turn.set(storage.add_message(owner,"user","the second one")["id"])
        pause=dict(chat_owner=owner,goal=goal,linked_handoff=True,account_return=True,status="needs_input")
        linked=dict(saved,previous=pause,form=("loader-1","field-signature"))
        signin.remember_account(linked)
        assert linked["token"]!=saved["token"]
        with closing(storage.get_db_connection()) as db:
            contents=str(tuple(db.execute("SELECT * FROM chat_chrome_wait WHERE session_id=?", (owner,)).fetchone()))
            assert not any(v in contents for v in (goal,"me@example.test",url,"loader-1","field-signature","browser-1"))
        storage.add_message(owner,"assistant","Paused",tool_events=[
            dict(type="tool_result",name="browser_run_mission",data=pause)])
        activity.chat_turn.set(storage.add_message(owner,"user","continue")["id"])
        assert signin.waiting_account()["goal"]==goal
        with patch.object(bc,"ports",return_value=[9222]), patch.object(bc,"account_matches",return_value=True), \
             patch.object(bc,"form_stamp",return_value=linked["form"]) as stamp:
            assert not await signin.recover_account(browser,linked["token"],goal+" and submit")
            restored=await signin.recover_account(browser,linked["token"],goal)
            assert restored["form"]==linked["form"] and restored["previous"]["linked_handoff"]
            assert stamp.call_args.kwargs["bind_document"]
            stamp.return_value=("loader-2","field-signature")
            assert (await signin.recover_account(browser,linked["token"],goal))["form"] is None
        storage.add_message(owner,"assistant","A different task")
        activity.chat_turn.set(storage.add_message(owner,"user","continue")["id"])
        assert not signin.waiting_account()
        print("PASS linked handoff binds the original goal, document and immediate reply without persisting fields")
    finally:
        activity.origin.reset(origin)
        activity.chat_turn.reset(turn)


async def delayed_move():
    class Socket:
        def __init__(self):
            self.sent = []
            self.responses = asyncio.Queue()

        async def send(self, message):
            command = json.loads(message)
            self.sent.append(command)
            if command["method"]=="Page.captureScreenshot":
                assert command["params"] == dict(captureBeyondViewport=False, format="jpeg", quality=1)
                await self.responses.put(json.dumps(dict(id=command["id"],result=dict(data="ignored"))))

        async def recv(self):
            return await self.responses.get()

    token = bc.background.set("Background move")
    try:
        sb = BrowserSandboxService()
        for event, extra in [("mouseMoved",{}),("mousePressed",{}),("mouseMoved",{"button":"left"})]:
            ws = Socket()
            try:
                await sb._send_cdp(ws,"Input.dispatchMouseEvent",dict(type=event,**extra),timeout=.65)
            except TimeoutError:
                pass
            else:
                raise AssertionError("Unacknowledged input treated as delivered")
            expected=["Input.dispatchMouseEvent"]
            if event=="mouseMoved" and not extra:
                expected.append("Page.captureScreenshot")
            assert [item["method"] for item in ws.sent]==expected
        print("PASS delayed move renders once, never repeats input or accepts a render as delivery")
    finally:
        bc.background.reset(token)


async def previous_chrome_tab():
    import time
    from unittest.mock import AsyncMock
    from app.services import storage
    goal = "In that same tab, search for the new report"
    address = "https://example.org/search"
    pick = dict(port=9224,account=None,document="d"*64,stamp=bc.tab_stamp("chrome-A",dict(id="origin",url=address)))
    def request(age=0,goal=goal,field=None,source="Read the site in Chrome",cart=None,sandbox=False):
        owner=storage.create_session("Previous Chrome page")["id"]
        old=storage.add_message(owner,"user",source)["id"]
        data=dict(status="completed",browser_mode="user_chrome",goal=source,latest_screenshot_uri="x"*150000,
                  chrome_followup=dict(pick,turn=old,at=time.time()-age,draft_field=field,cart_digest=cart))
        if sandbox:
            data["browser_mode"]="sandbox"
            data["sandbox_followup"]=data.pop("chrome_followup")
        storage.add_message(owner,"assistant","Done",tool_events=[
            dict(type="tool_result",name="browser_run_mission",data=data)])
        current=storage.add_message(owner,"user",goal)["id"]
        return owner,current,goal
    for prompt,which in (("Actually, remove the more expensive one. What's left and how much is it?", "high"),
                         ("Just keep the cheaper item", "high"), ("Drop the cheapest one", "low"),
                         ("Please keep the pricier product in my cart.", "low")):
        result=bc.tab_reply(*request(goal=prompt,cart="a"*64))
        assert result["prior_tab"]["cart_edit"]==which and result["content"]==prompt
        assert bc.tab_reply(*request(901,prompt,cart="a"*64))["notice"]==bc.SAME_TAB_STOP
        assert bc.tab_reply(*request(goal=prompt)) is None
    for prompt in ("Don't remove the cheaper one", "Remove the cheaper one and check out",
                   "How do I remove the cheaper one?", "Remove the cheaper one from my list"):
        assert not bc.tab_reply(*request(goal=prompt,cart="a"*64))
    print("PASS relative cart requests require a recent cart, clear comparison and no unrelated actions")
    for prompt in ("What does that page say about fees?", "According to that article, how long does it take?",
                   "And what does this document say about the deadline?"):
        reply=bc.tab_reply(*request(goal=prompt))
        assert reply["prior_tab"]["page_question"] and reply["goal"]==prompt
        assert bc.tab_reply(*request(901,prompt))["notice"]==bc.SAME_TAB_STOP
    for prompt in ("What does another page say?", "How do I submit this page?",
                   "What was the price?", "What does that page say? Search the web instead."):
        assert not bc.page_question(prompt)
    print("PASS page questions bind to a recent browser result and exclude unrelated tasks")
    source = "In Chrome, search for Austin and tell me the opening hours."
    follow = "What about San Diego?"
    args = request(source=source, goal=follow)
    result = bc.tab_reply(*args)
    assert result["goal"] == 'In that same tab, search for "San Diego" and tell me the opening hours.'
    assert result["content"] == follow and result["prior_tab"]["stamp"] == pick["stamp"]
    assert bc.tab_reply(*request(source=source, goal="how about San Diego"))["goal"] == result["goal"]
    assert bc.tab_reply(*request(source=source, goal="and another thing")) is None
    assert bc.tab_reply(*request(901, follow, source=source))["notice"] == bc.SAME_TAB_STOP
    for prev in ("Tell me the time", "Search for Austin and tell me the hours and send a message",
                 "Search for Austin and tell me the hours then reserve a table",
                 "In Chrome, search for Austin and save the draft."):
        assert bc.tab_reply(*request(source=prev, goal=follow)) is None
    for question in ("What about me?", "What about deleting it?", "What about the other tab?",
                     "And submit?", "What about Houston and open a new tab?"):
        assert bc.tab_reply(*request(source=source, goal=question)) is None
    storage.add_message(args[0], "assistant", "Done")
    storage.add_message(args[0], "user", "Tell me about clouds")
    storage.add_message(args[0], "assistant", "Clouds are visible.")
    current = storage.add_message(args[0], "user", follow)["id"]
    assert bc.tab_reply(args[0], current, follow) is None
    print("PASS short search follow-up, stale tab, unrelated prior topic, actions and changed topic")
    args=request()
    entry=bc.tab_reply(*args)["prior_tab"]
    for follow in ("Can you search for tomllib in that same tab and tell me which Python version added it?",
                   "Look up graphlib on the same tab.", "What changed in that tab?", "Please read this in that same tab"):
        result=bc.tab_reply(*request(goal=follow))
        assert result["prior_tab"]["stamp"]==pick["stamp"] and result["goal"]==follow
        assert bc.tab_reply(*request(901,follow))["notice"]==bc.SAME_TAB_STOP
    for other in ('Search for "in that same tab and click" online', "Find it but not in that tab.",
                  "Write a tutorial on the same tab.", "Search in that table"):
        assert not bc.tab_reply(*request(goal=other))
    print("PASS action-first tab references preserve the verified previous profile and expire")
    simple = "Actually change it to Cedar and save it again. What's the new receipt?"
    resumed = bc.tab_reply(*request(goal=simple,field="Project"))
    assert resumed["goal"] == "In that same tab, change the Project to Cedar, save the draft and tell me the new receipt number."
    assert resumed["content"]==simple
    assert bc.tab_reply(*request(901,simple,"Project"))["notice"]==bc.SAME_TAB_STOP
    assert bc.tab_reply(*request(goal=simple))["notice"]==bc.SAME_TAB_STOP
    assert bc.tab_reply(*request(goal="Change it to Cedar and save it but don't click",field="Project")) is None
    assert bc.tab_reply(*request(goal="Change it to Cedar or Oak and save it",field="Project"))["notice"]==bc.SAME_TAB_STOP
    assert bc.tab_reply(*request(901))["notice"]==bc.SAME_TAB_STOP
    assert bc.tab_reply(request()[0],*args[1:])["notice"]==bc.SAME_TAB_STOP
    sb=BrowserSandboxService()
    sb.identify_chrome=AsyncMock(return_value=dict(browser_instance="chrome-A",pid=55,kind="user_chrome"))
    sb.adopt_user_chrome=AsyncMock(return_value=dict(success=True))
    sb._devtools=AsyncMock()
    sb.manage_tabs=AsyncMock(return_value=dict(success=True))
    sb.browser_mode="user_chrome"
    sb.attached_identity=sb.identify_chrome.return_value
    sb.active_tab_id="origin"
    sb.current_url=address
    with patch.object(bc,"ports",return_value=[9224]),patch.object(sb,"active_port",return_value=9224), \
            patch.object(bc,"document_proof",return_value="d"*64) as proof:
        for tab,url,instance in [("replacement",address,"chrome-A"),("origin",address+"/changed","chrome-A"),("origin",address,"chrome-B")]:
            sb._devtools.return_value=json.dumps([page(url,tab)])
            sb.attached_identity["browser_instance"]=instance
            assert not (await bc.select_previous(sb,entry))["success"]
        sb.manage_tabs.assert_not_called()
        sb.attached_identity["browser_instance"]="chrome-A"
        proof.return_value="e"*64
        assert not (await bc.select_previous(sb,entry))["success"]
        sb.manage_tabs.assert_not_called()
        proof.return_value="d"*64
        assert (await bc.select_previous(sb,entry))["success"]
        storage.add_message(args[0],"user","stop")
        assert not (await bc.select_previous(sb,entry))["success"]
        sb.manage_tabs.assert_awaited_once_with("switch",target_id="origin")
    print("PASS same-tab follow-up checks chat, age, newer turns, exact URL, browser and original tab ID")
    from app.services.browser_sandbox import _browser_instance
    sb=BrowserSandboxService(port=9224)
    sb.active_tab_id="origin"
    sb.current_url=address
    version={"webSocketDebuggerUrl":"ws://127.0.0.1:9224/devtools/browser/test"}
    pick["stamp"]=bc.tab_stamp("sandbox:"+_browser_instance(version),dict(id="origin",url=address))
    entry=bc.tab_reply(*request(sandbox=True))["prior_tab"]
    assert entry["mode"]=="sandbox"
    assert bc.tab_reply(*request(901,sandbox=True))["notice"]==bc.SAME_TAB_STOP
    tabs=[page(address,"origin")]
    async def endpoint(url,*args):
        return json.dumps(version if url.endswith("/version") else tabs)
    sb._devtools=endpoint
    sb.manage_tabs=AsyncMock(return_value=dict(success=True))
    with (patch.object(bc,"ports",side_effect=AssertionError("scanned personal profiles")),
          patch.object(sb,"adopt_user_chrome",side_effect=AssertionError("adopted Chrome")),
          patch.object(bc,"document_proof",return_value="d"*64) as proof):
        sb.browser_mode="user_chrome"
        assert not (await bc.select_previous(sb,entry))["success"]
        sb.browser_mode="sandbox"
        assert not (await bc.select_previous(sb,dict(entry,port=9225)))["success"]
        tabs[0]["id"]="other"
        assert not (await bc.select_previous(sb,entry))["success"]
        tabs[0]["id"]="origin"
        original=version["webSocketDebuggerUrl"]
        version["webSocketDebuggerUrl"]+="-replaced"
        assert not (await bc.select_previous(sb,entry))["success"]
        version["webSocketDebuggerUrl"]=original
        proof.return_value="e"*64
        assert not (await bc.select_previous(sb,entry))["success"]
        sb.manage_tabs.assert_not_called()
        proof.return_value="d"*64
        assert (await bc.select_previous(sb,entry))["success"]
        sb.manage_tabs.assert_awaited_once_with("switch",target_id="origin")
    print("PASS sandbox tab continuity rejects changed profile, port, tab, browser and document without Chrome discovery")
    from app.services.browser_labels import record_value, record_lookup, other_record
    from app.services.browser_sandbox import _unverified_record_link, _lookup_scroll, _compact_element_map
    named = "I have the Cedar tab open. Can you check what my locker number is?"
    shown = [("one", "a"), ("two", "b")]
    assert bc.named_start(named, shown, {"one":"Cedar Annex - Desk","two":"Cedar - Desk"}) == 2
    assert not bc.named_start(named, shown, {"one":"Cedar - Desk","two":"Cedar - Other"})
    assert not bc.named_start(named, shown, {"one":"Cedar Annex","two":"Cedar Park"})
    assert not bc.reveal_request(named, "View details", "https://example.org")
    assert bc.reveal_request(named, "View details", "https://example.org", linked=True) == ("Cedar","locker number")
    request = "I have the Cedar tab open. What's the locker number there?"
    assert bc.reveal_request(request, "Show locker number", "https://example.org") == ("Cedar","locker number")
    assert not bc.reveal_request(request+" Also send it.", "Show locker number", "https://example.org")
    assert not bc.reveal_request(request, "Show previous locker number", "https://example.org")
    assert not bc.reveal_request("I have https://example.org/a open. What's the ID?", "Reveal ID", "https://example.org/b")
    assert bc.revealed_answer("locker number", "Locker number: K-309", "Cedar") == "Locker number: K-309"
    for value in ("Locker number: K-309 or K-391","Previous locker number K-309","Locker number expired",
                  "Locker number K-309 pending","Locker number K-301"):
        assert not bc.revealed_answer("locker number", value, "Cedar K-301")
    async def check_watch(interrupt):
        watch = BrowserSandboxService(port=9224)
        watch.active_tab_id = watch.claimed_tab_id = "code"
        watch.claim_owner = "owner"
        watch.current_url = address
        watch._mission_steers = []
        async def snapshot(*args, **kwargs):
            if interrupt == "steer":
                watch._mission_steers.append("stop")
            elif interrupt == "owner":
                watch.claim_owner = "other"
            elif interrupt == "tab":
                watch.active_tab_id = "other"
            return ""
        with patch.object(bc, "reveal_snapshot", side_effect=snapshot):
            return await watch._stable_reveal("code",address,"owner","proof","Show ID","Cedar",
                                              .05 if interrupt=="timeout" else 1)
    for stop in ("tab","owner","steer","timeout"):
        assert await check_watch(stop) == ("timeout" if stop=="timeout" else "changed","","")
    print("PASS result wait stops on ownership, tab, steering and timeout")
    field = dict(tag="textarea", index=2, label="Driver note", value="private123", text="private123")
    for request in ("Find the delivery time", "What's the code? Leave my notes alone."):
        preview = _compact_element_map([field], request)
        assert "private123" not in preview and "Driver note" in preview and "[filled]" in preview
    for request in ("Read the driver note", "What's in my draft?", "Proofread this"):
        assert "private123" in _compact_element_map([field], request)
    sb.claimed_tab_id=sb.active_tab_id
    query="Visit https://example.org/projects and find the desk number for project A-337."
    lookup = record_lookup(query)
    assert lookup == ("project","A-337") and not record_lookup(query+" Then export it.")
    assert other_record(lookup, {"row_context":"Project A-337-B"})
    assert not other_record(lookup, {"text":"Project A-337"})
    assert not other_record(lookup, {"text":"Next page"})
    current = "https://example.org/projects"
    links = [{"text":"Project A-337-B","href":"?id=3"},{"text":"Next","href":"?page=2"}]
    assert _unverified_record_link(lookup, "?id=3", current, query, links)
    assert _unverified_record_link(lookup, "?id=2", current, query, links)
    assert not _unverified_record_link(lookup, "?page=2", current, query, links)
    assert not _unverified_record_link(lookup, current, current, query, links)
    assert _lookup_scroll(query.replace("A-337","ALPHA"), [dict(name="Projects",below=True,panel=1)], [], "")
    print("PASS exact lookup separates near matches, guessed records, paging and supplied links")
    from app.services.browser_labels import record_page
    next_link = dict(links[1], index=5, next_page=True)
    seen = set()
    assert record_page(lookup, current, [links[0],next_link], seen)["index"] == 5
    assert record_page(lookup, current+"?page=2", [links[0],dict(next_link, href=current)], seen)["stop"]
    for target in ("//other.example/list", "javascript:void(0)", "/partial...", "https://a@example.org/list"):
        assert not record_page(lookup,current,[links[0],dict(next_link,href=target)],set())
    for options in ([next_link], [links[0],next_link,next_link], [links[0],dict(next_link,is_disabled=True)],
                    [links[0],next_link,dict(text="Project A-337")]):
        assert not record_page(lookup,current,options,set())
    exact = dict(text="Project A-337", href="/record", local_link=True, index=9)
    assert record_page(lookup, current, [exact,next_link], {"https://example.org/start"})["index"] == 9
    for options in ([exact,exact], [dict(exact,href="//another.org/path")],
                    [dict(exact,label="Print record")], [dict(exact,local_link=False)]):
        assert not record_page(lookup, current, options, {"https://example.org/start"})
    print("PASS exact pagination avoids cross-site, partial, duplicate, circular and unnecessary continuations")
    from app.services.browser_labels import wait_for_results, result_ids
    button = dict(index=8,page_button=True,text="Next page")
    before = [links[0],dict(text="Project A-337-C"),button]
    seen = set()
    assert record_page(lookup, current, before, seen)["index"] == 8
    assert record_page(lookup, current, list(reversed(before)), seen)["stop"]
    assert not record_page(lookup, current, before+[next_link], set())
    assert result_ids(lookup,before+[dict(text="Loading 3")]) == result_ids(lookup,before)
    from types import SimpleNamespace
    view = SimpleNamespace(active_tab_id="test",claimed_tab_id="test",claim_owner="chat",current_url=current,
                           _mission_steers=[],observe=AsyncMock(side_effect=[
                               dict(url=current,elements=before),
                               dict(url=current,elements=[exact]),
                               dict(url=current,elements=[exact])]))
    assert await wait_for_results(view,lookup,seen,"test",current,"chat")
    assert view.observe.await_count == 3
    view.active_tab_id = "changed"
    assert not await wait_for_results(view,lookup,seen,"test",current,"chat")
    assert view.observe.await_count == 3
    print("PASS same-URL pagination requires two stable reads and rejects a lost tab or reordered results")
    snapshot=dict(url=address,heads=["Workspace", "Project A-337"],fields=["Desk number: G16"])
    sb.evaluate_js=AsyncMock(return_value=dict(result=snapshot))
    assert "G16" in await record_value(sb,query)
    assert not await record_value(sb,query.replace("example.org","other.org"))
    assert not await record_value(sb,query+" Then export it.")
    for change in (dict(heads=["Project A-337", "Project B-337"]),dict(heads=["Project B-337"]),
                   dict(fields=["Desk number: Z11","Desk number: G16"]),dict(fields=["Desk number: pending"])):
        sb.evaluate_js=AsyncMock(return_value=dict(result={**snapshot,**change}))
        assert not await record_value(sb,query)
    sb.evaluate_js=AsyncMock(side_effect=[dict(result=snapshot),dict(result={**snapshot,"fields":["Desk number: B17"]})])
    assert not await record_value(sb,query)
    print("PASS named record requires a stable field, one matching record, same origin and no remaining task")


async def selected_tab_checks():
    from contextlib import nullcontext
    from types import SimpleNamespace
    tabs=[dict(page("https://example.org/docs",key),title="Docs") for key in ("one","two")]
    pick={"text":bc.SELECTED_TAB,"options":[bc.tab_stamp("chrome",t) for t in tabs]}
    states={"one":"hidden","two":"visible"}
    async def send(key,method,args=None):
        if method=="Page.getFrameTree":
            return {"frameTree":{"frame":{"id":key}}}
        if method=="Page.createIsolatedWorld":
            return {"executionContextId":key}
        assert method=="Runtime.evaluate" and args["contextId"]==key
        if states[key]=="lost":
            raise ConnectionError()
        return {"result":{"value":[tabs[0]["url"],"Docs",states[key]]}}
    async def resolve(matches=tabs,instance="chrome"):
        return await bc.resolve_tab_pick(SimpleNamespace(_send_cdp=send),1,matches,instance,pick)
    with patch("websockets.connect",side_effect=lambda url,**k:nullcontext(url.split("/")[-1])):
        assert await resolve()==[tabs[1]] and await resolve(tabs[::-1])==[tabs[1]]
        assert not await resolve(instance="another")
        assert not await resolve([tabs[1]])
        assert not await resolve([dict(tabs[0],id="new"),tabs[1]])
        for state in ("visible","lost","unknown"):
            states["one"]=state
            assert not await resolve()
        states.update(one="hidden",two="hidden")
        assert not await resolve()
    print("PASS selected tab requires one visible original, stable browser, full readable candidate set")


def tab_followup():
    import time
    from app.services import storage
    goal = "In Chrome use the dashboard tab. Get the report."
    team = dict(page("https://example.org/a","team"),title="Team dashboard")
    personal = dict(page("https://example.org/b","other"),title="Personal dashboard")
    choices = [team,personal]
    def prompt(reply, age=0, *, marker=True):
        sid = storage.create_session("Clarify tab")["id"]
        original = storage.add_message(sid,"user",goal)["id"]
        events = [{"type":"tool_call","id":"mission_1","name":"browser_run_mission","args":{"goal":goal}},
                  {"type":"tab_clarification","turn":original,"at":time.time()-age,
                   "options":[bc.tab_stamp("browser",t) for t in choices]}]
        storage.add_message(sid,"assistant","Which one?",tool_events=events if marker else [])
        turn = storage.add_message(sid,"user",reply)["id"]
        return sid,turn,reply
    args = prompt("the team one")
    resumed = bc.tab_reply(*args)
    assert resumed["goal"] == goal and resumed["tab_pick"]["text"] == "team"
    pick = resumed["tab_pick"]
    assert bc.narrow_tabs(choices,"browser",pick) == [team]
    assert bc.narrow_tabs(choices,"browser",bc.tab_reply(*prompt(personal["url"]))["tab_pick"]) == [personal]
    assert not bc.narrow_tabs(choices,"replacement",pick)
    for change in (dict(id="new"),dict(url="https://example.org/changed"),dict(title="Team dashboard two")):
        assert not bc.narrow_tabs([dict(team,**change),personal],"browser",pick)
    assert not bc.narrow_tabs(choices+[dict(team,id="copy")],"browser",pick)
    print("PASS tab clarification verifies Chrome instance, tab identity, URL, title and fresh uniqueness")
    for text in ("team","Team!","the team one","use team","the one with team in the title"):
        selected = bc.tab_reply(*prompt(text))
        assert selected and selected["tab_pick"]["text"].casefold()=="team", text
    assert bc.tab_reply(*prompt('"Team dashboard"'))["tab_pick"]["text"] == "Team dashboard"
    for text in ("use the tab I selected","the active tab","Use the selected tab please."):
        assert bc.tab_reply(*prompt(text))["tab_pick"]["text"]==bc.SELECTED_TAB
    assert bc._tab_clue("don't use the selected tab")!=bc.SELECTED_TAB
    print("PASS one-word and natural title clues keep the original task")
    def respond(args, text):
        reply = bc.tab_reply(*args)
        assert reply and "notice" in reply and "tab_pick" not in reply
        storage.add_message(args[0],"assistant",reply["notice"],tool_events=reply.get("events"))
        return args[0],storage.add_message(args[0],"user",text)["id"],text
    for text in ("continue","yes","do it","the other one","the first tab"):
        first = prompt(text)
        again = respond(first, "the second one")
        final = respond(again, "team")
        assert bc.tab_reply(*final)["goal"] == goal
    print("PASS unclear replies ask again locally without treating confirmation as a selection")
    for text in ("stop","cancel","never mind","forget it"):
        assert bc.tab_reply(*respond(prompt(text),"team")) is None
    for text in ("open a new tab","what time is it?","do a different task"):
        assert not bc.tab_reply(*prompt(text))
    assert bc.tab_reply(*respond(prompt("the team one",601),"team")) is None
    print("PASS cancellation and expiration clear the pending question")
    assert not bc.tab_reply(*prompt("the team one",marker=False))
    assert not bc.tab_reply(prompt("the team one")[0],args[1],args[2])
    storage.add_message(args[0],"assistant","Unrelated")
    assert not bc.tab_reply(*args)
    print("PASS stale, unrelated, ambiguous and cross-chat replies cannot resume tab selection")


async def popup_restart(command="continue"):
    from app.agent.researcher import AgenticResearcher
    from app.services import activity, browser_signin as signin, storage
    from contextlib import closing
    from unittest.mock import AsyncMock
    owner = storage.create_session("Popup restart")["id"]
    goal, url = "Use the open tracking form", "https://example.test/secret-url"
    origin = activity.origin.set("chat:"+owner)
    turn = activity.chat_turn.set(storage.add_message(owner,"user",goal)["id"])
    try:
        data = dict(mission_id="mission", chat_owner=owner, goal=goal, status="needs_input",
                    popup_handoff=True, tab_id="target")
        saved = dict(previous=data, turn=activity.chat_turn.get(), tab="target", port=9222,
                     instance="instance-A", url=url, form=("loader","fingerprint"))
        signin.remember_popup(saved)
        with closing(storage.get_db_connection()) as db:
            row = db.execute("SELECT * FROM chat_popup_wait WHERE session_id=?",(owner,)).fetchone()
            assert all(v not in str(dict(row)) for v in (goal,url,"instance-A","loader","fingerprint"))
        storage.add_message(owner,"assistant","Paused",tool_events=[
            dict(type="tool_result",name="browser_run_mission",data=data)])
        activity.chat_turn.set(storage.add_message(owner,"user",command)["id"])
        resumed = AgenticResearcher()._mission_request(command, {})
        assert resumed and resumed["popup_return"] == "mission" and resumed["goal"] == goal
        assert resumed["allow_submit"] is False
        assert signin.waiting_popup()["goal"]==goal
        other = activity.origin.set("chat:other")
        assert not signin.waiting_popup()
        activity.origin.reset(other)
        print("PASS popup receipt is scoped to its chat and omits raw goal, URL and form values")
        sb=BrowserSandboxService()
        sb.identify_chrome=AsyncMock(return_value=dict(kind="user_chrome",browser_instance="instance-A"))
        sb.adopt_user_chrome=AsyncMock(return_value=dict(success=True))
        sb._devtools=AsyncMock(return_value=json.dumps([page(url,"target")]))
        with patch.object(bc,"ports",return_value=[9222]), patch.object(bc,"form_stamp",new_callable=AsyncMock) as stamp:
            sb.identify_chrome.return_value["browser_instance"]="instance-B"
            assert not await signin.recover_popup(sb,"mission",goal)
            sb.identify_chrome.return_value["browser_instance"]="instance-A"
            sb._devtools.return_value=json.dumps([page(url,"different")])
            assert not await signin.recover_popup(sb,"mission",goal)
            sb._devtools.return_value=json.dumps([page(url+"/changed","target")])
            assert not await signin.recover_popup(sb,"mission",goal)
            sb.adopt_user_chrome.assert_not_awaited()
            print("PASS changed Chrome instance, tab or URL rejected before adoption")
            sb._devtools.return_value=json.dumps([page(url,"target")])
            for stamp.return_value in [("new","fingerprint"),("loader","changed"),None]:
                assert not await signin.recover_popup(sb,"mission",goal)
            stamp.return_value=saved["form"]
            recovered=await signin.recover_popup(sb,"mission",goal)
            assert recovered and recovered["tab"]=="target"
            print("PASS only the original document and unchanged form can resume")
        results=await asyncio.gather(*(asyncio.to_thread(signin.consume_popup,s) for s in [saved,recovered]))
        assert sorted(results)==[False,True] and not signin.waiting_popup()
        print("PASS live and restarted workers cannot both consume a popup continuation")
    finally:
        activity.origin.reset(origin)
        activity.chat_turn.reset(turn)


async def lookup_restart(command="continue"):
    from app.agent.researcher import AgenticResearcher
    from app.services import activity, browser_signin as signin, storage
    from contextlib import closing
    from unittest.mock import AsyncMock
    import time
    owner = storage.create_session("Lookup restart")["id"]
    goal, url = "Track PINE-47 and tell me the receipt number.", "https://example.test/secret-url"
    origin = activity.origin.set("chat:"+owner)
    turn = activity.chat_turn.set(storage.add_message(owner,"user",goal)["id"])
    try:
        saved = dict(mission_id="track", goal=goal, turn=activity.chat_turn.get(), tab="target", port=9222,
                     instance="instance-A", url=url, form=("loader","fingerprint"), query="PINE-47",
                     baseline=(("loader","frame","child",73),["OLD-123"],False), until=time.monotonic()+900)
        saved["lookup_token"] = signin.remember_lookup(owner,saved)
        assert saved["lookup_token"]
        with closing(storage.get_db_connection()) as db:
            row = db.execute("SELECT * FROM chat_lookup_wait WHERE session_id=?",(owner,)).fetchone()
            assert all(v not in str(dict(row)) for v in (goal,url,"instance-A","fingerprint","PINE-47","OLD-123"))
        data = dict(mission_id="track", chat_owner=owner, goal=goal, status="needs_input",
                    lookup_handoff=True, tab_id="target")
        storage.add_message(owner,"assistant","Paused",tool_events=[
            dict(type="tool_result",name="browser_run_mission",data=data)])
        activity.chat_turn.set(storage.add_message(owner,"user",command)["id"])
        resumed = AgenticResearcher()._mission_request(command, {})
        assert resumed and resumed["lookup_return"] == "track" and resumed["goal"] == goal
        assert resumed["allow_submit"] is False
        assert signin.waiting_lookup()["goal"]==goal and not signin.waiting_popup()
        other = activity.origin.set("chat:other")
        assert not signin.waiting_lookup()
        activity.origin.reset(other)
        print("PASS persisted lookup excludes raw query, URL, goal and previous receipt and stays in one chat")
        sb=BrowserSandboxService()
        sb.identify_chrome=AsyncMock(return_value=dict(kind="user_chrome",browser_instance="instance-A"))
        sb.adopt_user_chrome=AsyncMock(return_value=dict(success=True))
        sb._devtools=AsyncMock(return_value=json.dumps([]))
        with patch.object(bc,"ports",return_value=[9222]), patch.object(bc,"form_stamp",new_callable=AsyncMock) as stamp:
            for pages in ([],[page(url,"other")],[page(url+"/different","target")]):
                sb._devtools.return_value=json.dumps(pages)
                assert not await signin.recover_lookup(sb,"track",goal)
            sb._devtools.return_value=json.dumps([page(url,"target")])
            sb.identify_chrome.return_value["browser_instance"]="instance-B"
            assert not await signin.recover_lookup(sb,"track",goal)
            sb.adopt_user_chrome.assert_not_awaited()
            sb.identify_chrome.return_value["browser_instance"]="instance-A"
            stamp.return_value=("different","fingerprint")
            assert not await signin.recover_lookup(sb,"track",goal)
            stamp.return_value=saved["form"]
            recovered=await signin.recover_lookup(sb,"track",goal)
            assert recovered and recovered["baseline"][0]==saved["baseline"][0]
            assert signin.prior_lookup_code(recovered,"old-123") and not signin.prior_lookup_code(recovered,"NEW-124")
            print("PASS restarted lookup rejects closed and replaced tabs, changed profile, URL, document and prior codes")
        results=await asyncio.gather(*(asyncio.to_thread(signin.consume_lookup,owner,s) for s in [saved,recovered]))
        assert sorted(results)==[False,True] and not signin.waiting_lookup()
        print("PASS live and restarted workers cannot both resume one lookup")
        saved["turn"]=activity.chat_turn.get()
        saved["lookup_token"]=signin.remember_lookup(owner,saved)
        assert saved["lookup_token"]
        storage.add_message(owner,"assistant","Paused")
        activity.chat_turn.set(storage.add_message(owner,"user","continue")["id"])
        with closing(storage.get_db_connection()) as db, db:
            db.execute("UPDATE chat_lookup_wait SET expires=0 WHERE session_id=?", (owner,))
        assert not signin.consume_lookup(owner,saved)
        with closing(storage.get_db_connection()) as db, db:
            db.execute("UPDATE chat_lookup_wait SET expires=? WHERE session_id=?", (time.time()+60,owner))
        storage.add_message(owner,"user","stop")
        assert not signin.consume_lookup(owner,saved)
        with closing(storage.get_db_connection()) as db:
            assert db.execute("SELECT token FROM chat_lookup_wait WHERE session_id=?", (owner,)).fetchone()[0]==saved["lookup_token"]
        print("PASS expired and superseded continuations cannot consume the pending lookup")
    finally:
        activity.origin.reset(origin)
        activity.chat_turn.reset(turn)


async def checks():
    from app.services.browser_sandbox import _menu_hover
    menu = dict(index=1, text="Reports", menu_trigger=True, collapsed_menu=True)
    child = dict(menu, index=2, text="Summaries")
    item = dict(index=3, role="menuitem", text="Weekly summary")
    goal = "Find the weekly summary under Reports."
    tried = set()
    assert _menu_hover(goal, [menu], tried)["action"] == "hover"
    assert _menu_hover(goal, [menu], tried) is None
    assert _menu_hover(goal, [menu, child], tried)["index"] == 2
    for candidates in ([menu,dict(menu,index=4)], [dict(menu,is_disabled=True)],
                       [dict(menu,collapsed_menu=False)], [menu,item], [item]):
        assert _menu_hover(goal, candidates, set()) is None
    assert _menu_hover("Do not use the Reports menu.", [menu], set()) is None
    assert _menu_hover("Use the Projects menu.", [menu], set()) is None
    print("PASS reveal each matching submenu once, defer visible commands, ambiguous and excluded controls")
    from app.services.browser_sandbox import _only_lookup_receipt
    goal="Track PINE-47 and tell me the receipt number."
    address="https://shop.test/lookup"
    for request in (goal,"Look up PINE-47 and tell me its tracking receipt.","Please look up my order PINE-47 and give me its reference code.",
                    "In my Chrome browser use the already open tracking tab at https://shop.test. "+goal):
        assert _only_lookup_receipt(request,"PINE-47",address),request
    for request in ("Check my inbox first. "+goal, goal+" Save a copy.",goal.replace("47","470"),
                    "Use the tab at https://other.test. "+goal, "Track PINE-47 and MAPLE-12 and report the receipt."):
        assert not _only_lookup_receipt(request,"PINE-47",address),request
    print("PASS direct receipt requires a single matching task and site")
    await delayed_link()
    await account_restart()
    await popup_restart()
    await popup_restart("okay, continue")
    from app.services import browser_draft
    def replacement(goal,value="Cedar",index=1):
        guard=dict(state=["https://example.org","Project",[
            ["https://example.org","1","project","","text","Harbor",False,False,None,None,None,"","",["Project"],None]]])
        browser_draft.allow_replacement(guard,index,goal,value)
        return guard.get("replace")
    change="In that same tab, change the project name to Cedar, save the draft."
    assert replacement(change)==["1","Cedar"]
    assert not replacement(change.replace("Cedar","Cedar.2"))
    assert not replacement(change.replace("Cedar",'"Cedar, Inc."'))
    assert replacement(change.replace("Cedar",'"Cedar, Inc."'),"Cedar, Inc.")
    assert not replacement(change,"Ced") and not replacement(change,index=2)
    assert not replacement(change.replace("change", "do not change"))
    assert not replacement(change.replace("project", "other"))
    print("PASS draft replacement binds the requested field, exact value and action")
    await previous_chrome_tab()
    await delayed_move()
    await lookup_restart()
    await lookup_restart("alright, resume")
    tab_followup()
    await selected_tab_checks()
    from app.services.browser_sandbox import _displayed_total, _displayed_sum
    import unittest.mock as mock
    from app.services import browser_draft
    sb = BrowserSandboxService()
    sb.browser_mode, sb.cdp_port, sb.active_tab_id = "user_chrome", 4321, "a"
    sb.attached_identity = dict(browser_instance="original")
    lookup=dict(mission_id="read",goal=goal,port=4321,tab="a",url=address,turn="first",
                instance="original",form=("loader","digest"),until=float("inf"),context="original")
    with (patch.object(browser_draft,"owner",return_value="mine") as who,
          patch.object(bc,"next_chat_turn",return_value=True) as next_turn,
          patch.object(bc,"form_stamp",return_value=lookup["form"]) as fingerprint,
          patch.object(sb,"_run_browser_mission_unlocked",new_callable=mock.AsyncMock) as dispatch):
        async def read_again(**change):
            sb._lookup_pauses["mine"]={**lookup,**change}
            result=await sb.run_browser_mission(goal,start_url="current",lookup_return="read")
            assert result["status"]=="needs_input",result
            dispatch.assert_not_called()
        for change in (dict(port=4322),dict(instance="wrong"),dict(until=0),dict(mission_id="other"),dict(goal="different")):
            await read_again(**change)
        next_turn.return_value=False
        await read_again()
        next_turn.return_value=True
        who.return_value="unrelated"
        await read_again()
        assert "mine" in sb._lookup_pauses
        who.return_value="mine"
        fingerprint.return_value=("new-loader","digest")
        await read_again()
        assert not sb._lookup_pauses
        print("PASS delayed lookup rejects wrong chat, turn, mission, goal, instance, port, document and expiry")
    sb.latest_mission = dict(mission_id="m", chat_owner="mine", account_return=True, goal="rename")
    saved = dict(form="original", previous=sb.latest_mission, mission="m", instance="original", target=(4321,"a",("https","a.test"),"me@example.test"),
                 url="https://a.test/item", context="original context", until=float("inf"), write_attempted=False)
    async def run(*args, **kwargs):
        assert bc.background.get()=="original context"
        assert kwargs["account_target"]==saved["target"] and kwargs["return_url"]==saved["url"]
        return dict(status="completed")
    with patch.object(browser_draft,"owner",return_value="mine") as owner, patch.object(sb,"_probe_devtools",return_value="ready") as probe, \
            patch.object(bc,"form_stamp",return_value="original") as stamp, \
            patch.object(bc,"account_matches",return_value=True), patch.object(sb,"_run_browser_mission_unlocked",run):
        async def resume(**change):
            sb._account_pauses["mine"] = {**saved, **change}
            return (await sb.run_browser_mission("rename",start_url="current",account_return="m"))["status"]
        for item in [dict(mission="stale"),dict(instance="other"),dict(until=0),dict(write_attempted=True)]:
            assert await resume(**item)=="needs_input"
        owner.return_value="other"
        assert await resume()=="needs_input"
        owner.return_value="mine"
        probe.return_value="replaced"
        assert await resume()=="needs_input"
        probe.return_value="ready"
        for stamp.return_value in ("edited", None):
            assert await resume()=="needs_input"
        stamp.return_value="original"
        assert await resume()=="completed" and bc.background.get() is None
        assert "mine" not in sb._account_pauses
    print("PASS account pause checks chat, expiry, instance, previous writes and background restoration")
    from app.services.browser_sandbox import _receipt_requested, _receipt_ids, _lookup_receipt
    from app.services.browser_sandbox import _save_signal, _save_button, _chain_inputs_intact, _element_sig
    prior_field = dict(tag="input", label="Reference", index=2, value="AB 123")
    observed = {_element_sig(prior_field): None}
    assert _chain_inputs_intact([prior_field], observed)
    assert _chain_inputs_intact([dict(prior_field, index=9)], observed)
    assert not _chain_inputs_intact([], observed)
    assert not _chain_inputs_intact([prior_field, dict(prior_field, index=4)], observed)
    assert not _chain_inputs_intact([dict(prior_field, value="")], observed)
    assert not _chain_inputs_intact([dict(prior_field, value="default")], observed)
    assert all(_save_button(label) for label in ("Save", "Save draft", "SAVE AS DRAFT", "Save changes"))
    assert not any(_save_button(label) for label in ("View saved", "Save as PDF", "Saved", "Save and continue"))
    old = "Draft saved successfully."
    for status in ("Saving...", "Pending", "No changes saved", "Saved locally", "Saved for offline use"):
        assert _save_signal(old, old + "\n" + status) is None
    for status in ("Draft saved for North / Harbor.", "All changes have been saved", "Saved!", "Saved: Riley"):
        assert _save_signal(old, old + "\n" + status) == "saved"
    assert _save_signal(old, "Saved\nChanges were not saved.") == "rejected"
    assert _save_signal(old, "Save failed. Project locked.") == "rejected"
    for status in ('Changes saved ["item", "Blue"]', 'Profile saved {"revision": 4}', 'Saved {"count": 2}'):
        assert _save_signal(old, status) == "saved"
        assert _save_signal(status, status) is None
        assert _save_signal(old, status + "\nSync pending") is None
        assert _save_signal(old, status + "\nSave failed") == "rejected"
    for status in ('Saved [pending]', 'Saved {"ok":false}', 'Changes saved []',
                   'Changes saved ["a"] temporarily', 'Saved\nUnsaved changes',
                   'Saved\nWaiting to sync', 'Saved\nChanges queued'):
        assert _save_signal(old, status) is None
    print("PASS save evidence excludes stale, pending, negative and offline status messages")
    assert _lookup_receipt("Tracking receipt?", "Look up", "Order", "Success. Receipt ABC123") == "ABC123"
    assert not _lookup_receipt("Tracking receipt?", "Look up", "Receipt abc123", "Receipt ABC123")
    assert not _lookup_receipt("Tracking receipt?", "Search", "Order", "Receipt A89 and receipt B51")
    assert not _lookup_receipt("Tracking receipt?", "Submit", "Order", "Receipt ABC123")
    for line in ("Order OAK-28: Receipt WRONG-93", "PINE-47 previous receipt OLD123",
                 "PINE-47 failed confirmation BAD123", "PINE-470 receipt WRONG-93"):
        assert not _lookup_receipt("Tracking receipt?", "Track", "Order", line, query="PINE-47")
    assert _lookup_receipt("Tracking receipt?", "Track", "Order", "PINE-47 Receipt OK123", query="PINE-47")=="OK123"
    print("PASS plain text receipts reject conflicting order IDs and negative status")
    assert not _lookup_receipt("Find my order", "Look up", "Order", "Receipt ABC123")
    assert _receipt_requested("Save and get the confirmation code", "Save draft")
    assert not _receipt_requested('Enter note: "reference number AB12", then save.', "Save")
    assert _receipt_requested('Enter note: "reference number AB12", save and get the "confirmation code".', "Save")
    assert not _receipt_requested("Show my receipt", "Download receipt")
    assert not _receipt_requested("Read this document", "Save")
    assert _receipt_ids("Receipt: R-240. Reference number 3192") == {"R-240","3192"}
    from app.services.browser_sandbox import _receipt_report
    args = ("New receipt R-241 (old was R-240).", ["Old receipt R-240", "Saved R-241"], {"R-240"}, ["R-241"])
    assert _receipt_report("Give me the new receipt", *args) == ("New receipt R-241.", ["Saved R-241"])
    assert _receipt_report("Compare the new receipt with the old one", *args) == args[:2]
    tab = BrowserSandboxService()
    tab.active_tab_id = tab.claimed_tab_id = "form"
    tab.claim_owner = "mission"
    tab.evaluate_js = mock.AsyncMock(return_value={"success": True, "result": []})
    prior = "Receipt: R-240"
    with patch.object(tab, "_page_text_snapshot", mock.AsyncMock(return_value="Reference number AB12")):
        assert not await tab._new_receipt("form", prior, .1, entered=("ref ab12",))
    with patch.object(tab, "_page_text_snapshot", mock.AsyncMock(return_value="Reference number AB12. Receipt NEW-19")):
        assert (await tab._new_receipt("form", prior, .1, entered=("ref ab12",)))[0] == "NEW-19"
    checked = {_element_sig(prior_field): ("AB 123", None)}
    with patch.object(tab, "_field_state", mock.AsyncMock(return_value="matched")) as field_state:
        assert await tab._changed_edit([dict(prior_field, index=8)], checked) is None
        field_state.assert_awaited_once_with(8, expected="AB 123")
        assert await tab._changed_edit([prior_field, prior_field], checked) == "ambiguous"
    with patch.object(tab, "_field_state", mock.AsyncMock(side_effect=["", "changed"])):
        assert await tab._changed_edit([prior_field], checked) == (_element_sig(prior_field), 2)
    with patch.object(tab, "_field_state", mock.AsyncMock(return_value="")):
        assert await tab._changed_edit([prior_field], checked) == "ambiguous"
    with patch.object(tab, "_page_text_snapshot", mock.AsyncMock(side_effect=[
            prior, prior + " Confirmation code A19B"])):
        assert (await tab._new_receipt("form", prior))[0] == "A19B"
    with patch.object(tab, "_page_text_snapshot", mock.AsyncMock(return_value=prior)):
        assert not await tab._new_receipt("form", prior, .05)
    with patch.object(tab, "_page_text_snapshot", mock.AsyncMock(return_value="Receipt X25 Receipt Y27")):
        assert not await tab._new_receipt("form", prior)
    async def lost():
        tab.claim_owner="other"
        return "Receipt: A19B"
    with patch.object(tab, "_page_text_snapshot", lost):
        assert not await tab._new_receipt("form", prior)
    print("PASS new receipt excludes stale and ambiguous codes and rejects a lost claim")
    draft = "Calculate a net total for this draft"
    formula = "Freight $102 + Fuel fee $8 \u2212 Discount $15"
    assert _displayed_total(formula, draft) == "95.00"
    assert _displayed_sum(formula, draft) == ("95.00", "102 + 8 - 15")
    assert _displayed_sum(formula + "\n" + formula, draft) == ("", "")
    assert _displayed_total("$0.10 + $0.20", draft) == "0.30"
    assert not _displayed_total(formula + "\n" + formula, draft)
    assert not _displayed_total(formula, "Open a survey")
    assert not _displayed_total("$5 + $10 * 2", draft)
    assert not _displayed_total("$10 - $20", draft)
    check = BrowserSandboxService()
    check.active_tab_id = "t"
    check.current_url = "https://mail.google.com/mail/u/0/"
    check.type_text = mock.AsyncMock(return_value={"success": True})
    check.press_key = mock.AsyncMock()
    check.evaluate_js = mock.AsyncMock(side_effect=[{"result": True}, {"result": False}])
    assert not (await check.search_gmail("survey"))["success"]
    check.press_key.assert_not_called()
    check.evaluate_js = mock.AsyncMock(return_value={"result": True})
    assert (await check.search_gmail("survey"))["search_verified"]
    check.press_key.assert_awaited_once_with("Enter", gmail_query="survey")
    print("PASS decimal draft totals, ambiguous math, Gmail focus loss and verified search")
    for bad in ("file:///c:/", "javascript:alert(1)", "https://github.com@evil.test", "data:,hello",
                "https://foo.test\\@example.com", "bad input", "https://a.test:70000"):
        try:
            bc.destination(bad)
        except ValueError:
            continue
        raise AssertionError(bad)
    for decoy in ("https://notgithub.com", "https://github.com.example.org", "http://github.com",
                  "https://example.org/?next=github.com", "https://github.com:8443/", "https://gist.github.com"):
        assert not bc.score(bc.destination("github"), decoy)
    target = bc.destination("https://github.com/a/b?test=1#ABC")
    assert not bc.score(target, "https://github.com/a/b?test=1#abc")
    assert bc.score(target, target[0]) == 2
    for scheme,port in (("https",443),("http",80)):
        link=bc.destination(f"{scheme}://work.test:{port}/caf\u00e9?report=1#\u6771\u4eac")
        serialized=f"{scheme}://work.test/caf%C3%A9?report=1#%E6%9D%B1%E4%BA%AC"
        assert bc.score(link,serialized)==2
        for other in (serialized.replace("report=1","report=2"),serialized.split("#")[0],
                      serialized.replace("/caf","/%2Fcaf"),serialized.replace(".test/",".test:8080/")):
            assert not bc.score(link,other)
    assert not bc.score(bc.destination("https://work.test/a%2Fb"),"https://work.test/a/b")
    print("PASS default ports and Unicode match serialized URLs without folding paths, query or fragment")
    assert bc.goal_site("Go to github.com/a/b please") == "github.com/a/b"
    from app.services.browser_sandbox import _practice_expression
    prompt = "Solve the practice exercises"
    question = "Write a Python expression for pairs of n items"
    assert _practice_expression(prompt,question,"n*(n-1)//2","Coding practice")
    for value in ("1234","z+1","n+print(5)","n+personal","n**10"):
        assert not _practice_expression(prompt,question,value,"Coding practice")
    for field in ("password","email","phone","salary","signature","application"):
        assert not _practice_expression(prompt,question+" "+field,"n+2","Coding practice")
    assert not _practice_expression("Fill my details",question,"n+2","Coding practice")
    assert not _practice_expression(prompt,question,"n+2","Exam")
    for name in ("codesignal","codesignal.com","https://codesignal.com","https://codesignal.com/"):
        surface = bc.lookup_target(name)
        home = dict(type="page",id="home",url="https://codesignal.com/")
        work = dict(type="page",id="work",url="https://codesignal.com/example/session")
        decoy = dict(type="page",id="wrong",url="https://codesignal.com.evil.example/example")
        assert bc.best_tabs(surface,[home,work,decoy],prefer_page=True)[1]==[work]
        assert len(bc.best_tabs(surface,[home,work,dict(work,id="other")],prefer_page=True)[1])==2
        assert not bc.best_tabs(surface,[decoy],prefer_page=True)[1]
        assert not bc.best_tabs(bc.lookup_target(work["url"]+"?x=2"),[home,work],prefer_page=True)[1]
    assert bc.goal_site("check my Google Drive") == "drive"
    assert bc.needs_session("Check my orders", "example.com")
    assert bc.needs_session("Open Facebook", "facebook")
    assert not bc.needs_session("Look up public docs for my report", "github")
    from app.services.browser_sandbox import _guess_start_url
    from app.services.browser_sandbox import _draft_completion
    reviewed = mock.AsyncMock(return_value={"content": '{"done": true, "value":"B53"}'})
    step = {"action": "type", "verified": "read-back", "status": "success"}
    draft_goal = "Fill in the code. Don't submit."
    held = '"Code" now = "B53"'
    for request, last, value in (("Fill in the code, then submit", step, "B53"),
                                 (draft_goal, dict(step, verified="state-read"), "B53"),
                                 (draft_goal, dict(step, status="failed"), "B53"),
                                 (draft_goal, step, "different")):
        assert not await _draft_completion(request, [last], held, value, reviewed)
    reviewed.assert_not_awaited()
    assert "B53" in await _draft_completion(draft_goal, [step], held, "B53", reviewed)
    for bad in ("", "{}", '{"done":false}', '{"done":true,"value":"B54"}'):
        reviewed.return_value = {"content": bad}
        assert not await _draft_completion(draft_goal, [step], held, "B53", reviewed)
    print("PASS draft review requires explicit intent, exact read-back and a matching verdict")
    from app.agent.researcher import AgenticResearcher
    router = AgenticResearcher()
    for goal in ("Search my Gmail for a survey from hello@research.example.com",
                 "Find the invitation from invite@research.example.com in Gmail",
                 "Go through Gmail and open the invite from survey.example.org"):
        assert bc.goal_site(goal) == "gmail" and _guess_start_url(goal) == bc.destination("gmail")[0]
        assert router._mission_request(goal, {})["allow_submit"] is False
    generic = "Go through my email and look for the surveys sent by feedback@example.com"
    with mock.patch.object(sys, "platform", "win32"):
        assert router._mission_request(generic, {})["named_surface"] == "your email inbox"
    with mock.patch.object(sys, "platform", "darwin"):
        assert router._mission_request(generic, {}) is None
    assert not bc.mailbox_target("Find my email address in notes.txt")
    assert bc.goal_site("Open my email at https://mail.example.org/") == "https://mail.example.org/"
    assert not _guess_start_url(generic)
    assert bc.goal_site("Open https://example.com/help about Gmail") == "https://example.com/help"
    assert bc.goal_site("Find a survey from pat@company.example.com") == ""
    assert bc.goal_site("Check Outlook for a survey") == "outlook"
    assert bc.needs_session("Check Outlook for a survey", "outlook")
    link = "https://forms.example.org/invite?id=22"
    good = page(link, "new")
    other = dict(page("https://other.test", "noise"), openerId="unrelated")
    for pages in ([other, good], [good, other]):
        assert bc.clicked_tab(pages, ["src"], "src", link) == good
    assert not bc.clicked_tab([other], ["src"], "src", "")
    assert not bc.clicked_tab([good, page(link, "second")], ["src"], "src", link)
    twin = page(link, "second")
    assert bc.popup_matches([good, twin, other], ["src"], "src", link) == [good, twin]
    assert bc.popup_matches([good, twin], ["src", "second"], "src", link) == [good]
    assert not bc.popup_matches([other], ["src"], "src", link)
    assert len(bc.popup_matches([dict(good, openerId="src"), dict(twin, openerId="src")],
                                ["src"], "src", "")) == 2
    child = dict(page("https://forms.example.org/review","child"), openerId="src")
    binding = (9222, "src", ("https", "forms.example.org"), "riley@example.test")
    editor = "https://editor.example.org/drafts/17"
    request = "Use the project dashboard. Follow Edit project to https://editor.example.org."
    assert bc.account_destination(request, editor, editor) == ("https","editor.example.org")
    assert bc.account_child(binding, "src", dict(child,url=editor), editor, request)
    assert not bc.account_child(binding, "src", dict(child,url=editor), editor)
    assert not bc.account_destination(request, editor, editor+"/redirect")
    assert bc.account_destination("Open the editor on editor.example.org.", editor, editor)
    assert not bc.account_destination("Do not open "+editor, editor, editor)
    assert not bc.account_destination("Follow the link but do not go to "+editor, editor, editor)
    assert not bc.account_destination("Open "+editor+"8", editor, editor)
    assert not bc.account_destination("Open "+editor+"?n=1", editor, editor)
    assert not bc.account_destination("Open http://editor.example.org", "http://editor.example.org", "http://editor.example.org")
    for wrong in ("https://editor.example.org.invalid", "https://editor.example.org@other.test",
                  "https://editor.example.org:8443", "http://editor.example.org"):
        assert not bc.account_destination(request, wrong, wrong)
    assert bc.account_child(binding, "src", child, link)
    assert bc.account_child(binding, "src", good, link)
    assert not bc.account_child(binding, "src", good, link+"-other")
    assert not bc.account_child(binding, "src", dict(child,openerId="other"), link)
    assert not bc.account_child(binding, "src", dict(child,url="https://elsewhere.example.org/review"), link)
    assert not bc.account_child(binding, "src", dict(child,url="http://forms.example.org/review"), link)
    assert bc.clicked_tab([good, child], ["src"], "src", link) == child
    assert not bc.clicked_tab([dict(good, openerId="src"), child], ["src"], "src", link)
    assert not bc.clicked_tab([good], [], "src", link)
    assert not bc.clicked_tab([dict(good, openerId="unrelated")], ["src"], "src", link)
    assert not bc.mailbox_target("Find the Gmail API documentation")
    assert bc.goal_site("Open https://example.com/user/pat@example.com") == "https://example.com/user/pat@example.com"
    race = BrowserSandboxService()
    race.active_tab_id = "src"
    source = page("https://example.org", "src")
    race.manage_tabs = mock.AsyncMock(return_value={"tabs": [source, good]})
    await race._tabs_block()
    race.manage_tabs.side_effect = [{"tabs": [other, good, source]}, {"success": True, "target_id": "src"}]
    switched = await race._mission_tab_action("switch_tab", 1)
    race.manage_tabs.assert_called_with("switch", target_id="src")
    race.manage_tabs.side_effect = None
    race.manage_tabs.return_value = {"tabs": [other, source], "active_tab_id": "src", "success": True}
    assert (await race._mission_step_landing("switch_tab", {"tab": 1}, None, switched, "", 2))[0]
    assert not (await race._mission_step_landing("close_tab", {"tab": 1}, None, switched, "", 3))[0]
    retitled=dict(source,title="Changed record")
    race.manage_tabs.return_value = {"tabs":[retitled,good],"active_tab_id":"src","success":True}
    assert not (await race._mission_step_landing("switch_tab",{"tab":1},None,switched,"",2))[0]
    for action in ("close_tab","switch_tab"):
        race.manage_tabs.reset_mock()
        stale=await race._mission_tab_action(action,1)
        assert not stale["success"] and stale["retryable"] is False
        race.manage_tabs.assert_awaited_once_with("list")
    print("PASS a retitled tab fails before switch or close and after selection")
    race.manage_tabs.return_value = {"tabs": [source, dict(good, url="https://changed.example.org")]}
    for number in (0, -1, 2, 3, 1.2, None):
        assert not (await race._mission_tab_action("close_tab", number))["success"]
    print("PASS mailbox routing, sender isolation, popup correlation and competing tabs")
    assert _guess_start_url("read docs.example.com/x?q=A") == "https://docs.example.com/x?q=A"
    assert browser_ops.named_surface("Use my default browser to open GitHub") == "your default browser"
    assert browser_ops.named_surface("Open Edge and check my inbox") == "Microsoft Edge"
    q="Use the Swag Labs tab where I'm signed in on Chrome. Which product is cheapest?"
    assert browser_ops.named_surface(q)=="Google Chrome" and bc.wants_signed_in_tab(q)
    assert bc.tab_reference(q)==("title-words:Swag Labs",None)
    assert not browser_ops.named_surface("How do I open a tab on Chrome?")
    assert not browser_ops.named_surface("Search for tab managers on Chrome Web Store")
    print("PASS destination validation, aliases, exact paths and lookalikes")
    sb = BrowserSandboxService()
    tabs = {1: [page("https://github.com/unrelated")], 2: [page("about:blank")]*15 + [page(target[0])],
            3: [page(target[0])], 4: [page(target[0])]}
    async def identity(port):
        return {"kind": "other_agent_chrome" if port == 3 else "user_chrome",
                "pid": port, "exe": "chrome.exe" if port != 4 else "msedge.exe"}
    async def read(url, *_):
        return json.dumps(tabs[int(url.split(":")[-1].split("/")[0])])
    sb.identify_chrome, sb._devtools = identity, read
    with patch.object(bc, "ports", return_value=list(tabs)), patch.dict(os.environ, XOD_USER_CHROME_PORT=""):
        for action, title in (("named", "'Team dashboard'"), ("called", '"Team dashboard"'),
                              ("titled", "“Team dashboard”")):
            q = f"Use my Chrome tab {action} {title} at example.org. Read the receipt."
            assert bc.tab_reference(q) == ("title:Team dashboard", "example.org")
            assert bc.background_site(q, browser_ops.named_surface(q)) == "title:Team dashboard"
        assert bc.tab_reference("In Chrome use the tab named Team dashboard and get the receipt.") == (
            "title-words:Team dashboard", None)
        assert bc.background_site('Use my Chrome tab called "Gmail" and read the heading.', "Google Chrome") == "title:Gmail"
        assert bc.tab_reference('On example.org, use my Chrome tab titled "Reports".') == ("title:Reports", "example.org")
        assert bc.tab_reference("Use the tab named example.com in Chrome.") == ("title-words:example.com", None)
        assert bc.tab_reference("Use the tab named Gmail in Chrome.") == ("title-words:Gmail", None)
        for suffix in ("while I use Edge", "while I browse in Firefox"):
            assert bc.background_site('Use my Chrome tab called "Team dashboard" ' + suffix, "your Chrome profile")
        assert not bc.background_site('Use my Chrome tab called "Team dashboard" and then open Edge', "your Chrome profile")
        for q in ('Use the tab called "Work" or "Home"', 'Use the tab named Work or Home',
                  'Open a new tab called "Home"', 'Use the tab named Work and the tab named Home'):
            assert not bc.named_tab(q), q
        phrase = bc.named_tab("In Chrome use the dashboard tab.", phrases=True)
        exact = bc.named_tab('Use the "dashboard" tab', phrases=True)
        board = dict(page("https://example.org/reports","board"), title="Team Dashboard | Work")
        duplicate = dict(board, id="second", title="Dashboard")
        assert bc.named_candidates(phrase, [board, duplicate], []) == [board,duplicate]
        assert bc.named_candidates(exact, [board, duplicate], []) == [duplicate]
        assert not bc.named_candidates(phrase, [board,dict(duplicate,title="Dashboards")], ["board"])
        assert not bc.named_candidates(phrase, [dict(board,title="MyDashboard"),dict(board,type="worker")], [])
        assert not bc.named_tab("use the other tab", phrases=True)
        assert not bc.named_tab("use my first tab or the last tab", phrases=True)
        assert bc.named_candidates(bc.named_tab("Use the team dashboard tab",phrases=True),[board],[]) == [board]
        docs_key, site = bc.tab_reference("In Chrome, use the Python docs tab I have open. Search for tomllib.")
        assert docs_key=="title-words:Python docs" and not site, (docs_key,site)
        docs = dict(board,title="Python 3.15.3 documentation")
        old = dict(duplicate,title="Python 3.12.1 documentation")
        assert bc.named_candidates(docs_key,[docs,old],[])==[docs,old]
        assert not bc.named_candidates("title:Python docs",[docs],[])
        assert not bc.named_candidates(docs_key,[dict(docs,title="CPython 3.15.3 documentation")],[])
        assert not bc.named_candidates("title-words:Python 3.11 docs",[docs],[])
        assert bc.named_candidates("title-words:Project docs",[dict(docs,title="Project documentation")],[])
        legacy = dict(old, title="3.12.16 Documentation",url="https://docs.python.org/3.12/")
        assert bc.named_candidates(docs_key,[docs,legacy],[])==[docs,legacy]
        for host in ("docs.python.org.example.org","docs.cpython.org","example.org","docs.python.org@other.net"):
            assert not bc.named_candidates(docs_key,[dict(legacy,url="https://"+host+"/")],[])
        explicit, constraint = bc.tab_reference("In Chrome, use the Python 3.12 docs tab I have open.")
        assert not constraint and bc.named_candidates(explicit,[docs,legacy],[])==[legacy], explicit
        assert not bc.named_candidates("title-words:Python 3.1 docs",[docs,legacy],[])
        pick = dict(text=bc._tab_clue("the 3.12 one"),options=[bc.tab_stamp("test",legacy)])
        assert bc.narrow_tabs([docs,legacy],"test",pick)==[legacy]
        assert not bc.narrow_tabs([docs,legacy,dict(legacy,id="duplicate")],"test",pick)
        assert not bc._tab_clue("the 3.12 one or 3.15")
        print("PASS version replies stay bound to the offered tab and reject duplicate or unrelated hosts")
        print("PASS versioned documentation titles support shorthand, preserve ambiguity and respect quoted titles")
        scoped = "https://example.org"
        assert bc.tab_reference("Use the dashboard tab at https://example.org in Chrome.") == (phrase,scoped)
        assert bc.tab_reference("On example.org, use the dashboard tab.") == (phrase,"example.org")
        assert bc.tab_reference("Use the dashboard tab on example.org:8443?account=test#weekly") == (
            phrase,"example.org:8443?account=test#weekly")
        assert bc.tab_reference("Use the dashboard tab to look up GitHub") == (phrase,None)
        assert bc.tab_reference('Use the "GitHub Issues" tab') == ("title:GitHub Issues",None)
        assert bc.tab_reference('Use the "GitHub" tab') == ("title:GitHub",None)
        assert bc.tab_reference('Use the Google Drive tab') == ("drive",None)
        print("PASS site qualifiers keep ports, queries and fragments and ignore unrelated search terms")
        decoys = [dict(board,id=str(i),url=url) for i,url in enumerate((
            "https://example.org.evil.test/reports", "http://example.org/reports",
            "https://example.org:443/reports", "https://www.example.org/reports",
            "https://alice@example.org/reports"))]
        section = dict(board,id="notes",title="Notes",url=scoped+"/dashboard/notes")
        landing = dict(board,url=scoped)
        assert bc.named_candidates(phrase,[landing,section]+decoys,[],site=scoped) == [landing]
        assert bc.named_candidates(phrase,[section]+decoys,[],site=scoped) == []
        assert bc.named_candidates(phrase,[board,section],[],site=section["url"]) == []
        assert bc.named_candidates(phrase,[board],[],site=board["url"]+"?other") == []
        assert bc.named_candidates(phrase,[board],[],site=board["url"]+"#other") == []
        assert bc.named_candidates(phrase,[board]+decoys,[],site=board["url"]) == [board]
        with patch.dict(tabs,{1:decoys,2:[section,board]}):
            assert await bc.choose_chrome(sb,phrase,named_site=scoped) == 2
        home = dict(landing,title="Practice homepage",id="home")
        exercise = dict(board,title="Training desk",url=scoped+"/practice/42")
        practice = bc.named_tab("Use the already open practice tab",phrases=True)
        assert bc.named_candidates(practice,[home,exercise],[],site=scoped) == [exercise]
        assert bc.named_candidates("title:Practice homepage",[home,exercise],[],site=scoped) == [home]
        print("PASS scoped tab lookup rejects title conflicts, lookalike sites and wrong paths across profiles")
        print("PASS unquoted title phrases, exact quotes, reader exclusions and competing matches")
        with patch.dict(tabs,{1:[board],2:[duplicate]}), patch.dict(os.environ,XOD_USER_CHROME_PORT="1"):
            try:
                await bc.choose_chrome(sb,phrase)
            except ValueError as exc:
                assert "Multiple Chrome profiles" in str(exc)
            else:
                raise AssertionError("profile preference displaced a competing named tab")
        print("PASS partial tab names cannot silently choose between Chrome profiles")
        for stage in ("before", "after", "same_url"):
            named = BrowserSandboxService()
            named.identify_chrome = mock.AsyncMock(return_value=dict(kind="user_chrome", pid=1,
                exe="chrome.exe", browser_instance="test"))
            named._devtools = mock.AsyncMock(return_value=json.dumps([board]))
            named.adopt_user_chrome = mock.AsyncMock(return_value={"success":True})
            async def select(action, target_id=None):
                if action=="list":
                    current = dict(board,title="Notes") if stage=="before" else board
                    return {"success":True,"tabs":[current,dict(duplicate,title="Notebook")]}
                assert action=="switch" and target_id=="board" and stage!="before"
                named.active_tab_id=target_id
                named.current_title="Notes" if stage=="after" else board["title"]
                named.current_url=board["url"]
                return {"success":True}
            named.manage_tabs = select
            with patch.object(bc,"ports",return_value=[1]):
                outcome=await named.find_tab(phrase)
            assert outcome["success"] == (stage=="same_url"), (stage,outcome)
        print("PASS title rechecked before and after switching including same-URL tabs")
        assert await bc.choose_chrome(sb, target) == 2
        assert bc.existing_tab_request("Use my open Chrome tab at the reports site")
        assert bc.reuse_requested("Use the existing tab for https://app.test/reload", "navigate",
                                  "https://app.test/reload", "https://app.test/reload")
        assert not bc.reuse_requested("Refresh the existing tab", "navigate", "https://app.test", "https://app.test")
        assert not bc.reuse_requested("Use the existing tab and open a new tab", "open_tab", None, "")
        assert bc.reuse_requested("Do not open a new tab", "open_tab", None, "")
        for change in ("vanished","reassigned","offline"):
            changing = BrowserSandboxService()
            changing.ensure_browser_running = mock.AsyncMock()
            changing.active_tab_id = changing.claimed_tab_id = "original"
            changing.current_url = "https://app.test/original"
            changing.claim_owner = "first"
            async def inspect_tabs(endpoint, *args):
                if "/activate/" in endpoint:
                    return "activated"
                if change=="reassigned":
                    changing.claim_owner = "second"
                if change=="offline":
                    raise TimeoutError()
                return json.dumps([] if change=="vanished" else [page("https://app.test/other","other")])
            changing._devtools = inspect_tabs
            result = await changing.manage_tabs("switch",target_id="other")
            assert not result["success"] and result.get("retryable") is False, result
            assert changing.active_tab_id==changing.claimed_tab_id=="original"
            assert changing.current_url=="https://app.test/original"
        print("PASS missing tab, changed owner and lost connection cannot move the claim")
        attached = BrowserSandboxService()
        attached.browser_mode, attached.cdp_port = "user_chrome", 55001
        attached.attached_identity = {"browser_instance":"bound"}
        attached.identify_chrome = mock.AsyncMock(return_value=dict(kind="user_chrome", pid=100,
            exe="chrome.exe", browser_instance="bound"))
        attached._devtools = mock.AsyncMock(return_value=json.dumps([page(target[0])]))
        with patch.object(bc, "ports", return_value=[]):
            assert await bc.choose_chrome(attached, target) == 55001
            attached.identify_chrome.return_value["browser_instance"] = "replaced"
            try:
                await bc.choose_chrome(attached, target)
            except bc.AccountReadError:
                pass
            else:
                raise AssertionError("Replaced Chrome at a dynamic port was reused")
        print("PASS dynamic Chrome binding and replacement detection")
        tabs[1] = tabs[2]
        assert bc.requested_account("search for mail from sam@example.test") is None
        assert bc.requested_account("signed in as Sam@example.test") == "sam@example.test"
        for instruction in ("logged into Sam@example.test.", "signed in to Sam@example.test",
                            "use my Sam@example.test account", "with the Sam@example.test account",
                            "under Sam@example.test account", "using my account: Sam@example.test"):
            assert bc.requested_account(instruction) == "sam@example.test",instruction
        for data in ("Send the report to sam@example.test", "Search for mail from sam@example.test account",
                     "Fill the email field with sam@example.test", "Use sam@example.test as my contact email"):
            assert bc.requested_account(data) is None,data
        for ambiguous in ("Use my a@example.test account, logged into b@example.test",
                          "Don't use my a@example.test account"):
            try:
                bc.requested_account(ambiguous)
            except ValueError:
                continue
            raise AssertionError(ambiguous)
        print("PASS account wording distinguishes login identity, recipients, negation and conflicts")
        try:
            bc.requested_account("signed in as a@example.test or logged in as b@example.test")
        except ValueError:
            pass
        else:
            raise AssertionError("conflicting account instructions")
        async def matching(browser, port, tab, expected):
            return port == 1 or expected == "both"
        async def partial(browser, port, tab, expected):
            return True if port==1 else None
        with patch.object(bc, "account_matches", partial):
            try:
                await bc.choose_chrome(sb, target, account="one")
            except bc.AccountReadError:
                pass
            else:
                raise AssertionError("Unreadable matching profile was silently excluded")
        with patch.object(bc, "account_matches", side_effect=[None,True]):
            assert await bc.account_tabs(sb, 1, [tabs[1][-1]], "one", mode="user_chrome")
        with patch.object(bc, "account_matches", matching):
            assert await bc.choose_chrome(sb, target, account="one") == 1
            try:
                await bc.choose_chrome(sb, target, account="both")
            except ValueError:
                pass
            else:
                raise AssertionError("duplicate account across profiles")

        try:
            await bc.choose_chrome(sb, target)
        except ValueError:
            pass
        else:
            raise AssertionError("ambiguous profiles")
    with patch.object(bc, "ports", return_value=[3, 4]):
        assert (await sb.find_or_open_site_tab("github"))["next_tool"] == "desktop_task"
    sb.claimed_tab_id = "busy"
    assert not (await sb.find_or_open_site_tab("github"))["success"]
    assert not bc.best_tabs(target, [page(target[0])], {"a"})[0]
    assert not (await tools._execute_tool("browser_run", {"steps": [{"action": "click"}]}))["success"]
    print("PASS competing profiles, busy claims, reader isolation and restricted agent steps")
    with patch.object(desktop_task.desktop, "_win_windows_raw", return_value=[
            {"app": "Microsoft Edge", "_hwnd": 1}, {"app": "Firefox", "_hwnd": 2}]), \
            patch.object(desktop_task.desktop, "_win_elements", return_value=(
                [{"role": "TabItem", "label": "Gmail - private title"}], [])):
        hint = desktop_task._windows_tab_hint("Use Edge for Gmail")
        assert "Microsoft Edge" in hint and "Firefox" not in hint and "private" not in hint
    print("PASS native desktop preference and title privacy")


async def live():
    import socket
    import threading
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    redirect_requests = []
    saved_forms = []
    class Handler(BaseHTTPRequestHandler):
        def handle_one_request(self):
            # Chrome may drop a speculative connection before sending any request.
            self.raw_requestline = None
            try:
                super().handle_one_request()
            except ConnectionResetError:
                if self.raw_requestline is not None:
                    raise
                self.close_connection = True

        def do_POST(self):
            body = self.rfile.read(int(self.headers.get("Content-Length", "0")))
            if self.path.startswith("/silent-save/"):
                case=self.path.split("/")[-1]
                import time
                saved_forms.append((case,body,time.monotonic()))
                payload={"rejected":b'{"success":false,"error":"private-test-detail"}',
                         "confirmed":b'{"ok":true}'}.get(case,b"")
                self.send_response({"conflict":409,"offline":503,"silent":204}.get(case,200))
                self.send_header("Content-Type","application/json")
                self.send_header("Content-Length",str(len(payload)))
                self.end_headers()
                if payload:
                    self.wfile.write(payload)
                return
            if self.path == "/save-record":
                from urllib.parse import parse_qs
                saved_forms.append(parse_qs(body.decode(),keep_blank_values=True))
                self.send_response(204)
                self.end_headers()
                return
            if self.path != "/submit-search":
                return self.send_error(404)
            redirect_requests.append((self.command, self.path))
            self.send_response(303)
            self.send_header("Location", "/search-complete")
            self.end_headers()

        def do_GET(self):
            if self.path in ("/find?q=atlas", "/leave?q=atlas", "/find?q="+"x"*140):
                redirect_requests.append((self.command, self.path))
                self.send_response(302)
                self.send_header("Location", "/search-complete" if self.path.startswith("/find")
                                 else f"http://localhost:{self.server.server_port}/search-complete")
                self.end_headers()
                return
            if self.path == "/slow":
                self.send_response(302)
                self.send_header("Location", "/delayed")
                self.end_headers()
                return
            self.send_response(200)
            self.send_header("Content-Type", "text/html")
            self.end_headers()
            if self.path == "/status-panel":
                self.wfile.write(b"""<output>Waiting</output><output hidden>PINE-47 Receipt FAKE123</output>
                    <script>onmessage=e=>{if(e.source===parent){
                        document.querySelector('output').innerText=e.data;parent.postMessage('ack','*')
                    }};parent.postMessage('ready','*')</script>""")
                return
            if self.path == "/embedded-editor":
                self.wfile.write(b"""<input style="width:200px;height:40px"><script>
                    document.querySelector('input').oninput=e=>{if(e.isTrusted) parent.postMessage('trusted','*')};
                    parent.postMessage('ready','*');
                    </script>""")
                return
            if self.path in ("/delayed", "/busy"):
                import time
                self.wfile.write(b'<html><head><title>Working</title></head><body>')
                self.wfile.flush()
                time.sleep(15 if self.path == "/busy" else 2)
                self.wfile.write(b'<input id="ready"><script>document.title="Ready"</script></body></html>')
                return
            self.wfile.write(b'<title>Test</title><main><input id="item"><button id="go" '
                             b'onclick="document.querySelector(\'output\').textContent=document.querySelector(\'input\').value">'
                             b'Preview</button><output>Waiting</output>'
                             b'<button id="remove" onclick="document.querySelectorAll(\'#go\').forEach(el=>el.remove())">Remove</button>'
                             b'<button id="add" onclick="go.before(go.cloneNode(true))">Add duplicate</button></main>')
        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    url = f"http://127.0.0.1:{server.server_port}"
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    sb = BrowserSandboxService(port=port, data_dir=root + "/xod_ai_browser_sandbox")
    try:
        with (patch.object(tools, "browser_sandbox_service", sb),
              patch("app.services.browser_sandbox.browser_sandbox_service", sb)):
            async def run(*steps):
                return await tools._execute_tool("browser_run", {"steps": list(steps)})
            if "--tab-open-race" in sys.argv:
                seed=await sb.find_or_open_site_tab(url+"/keep",False)
                assert seed["success"],seed
                manage=sb.manage_tabs
                async def matches(address):
                    return [t["id"] for t in (await manage("list"))["tabs"]
                            if t["type"]=="page" and t["url"]==address]
                failures=[]
                for case in ("stale","competing","concurrent","lookup"):
                    address=url+"/draft?race="+case
                    if case in ("stale","competing"):
                        opened=await manage("new",url=address)
                        assert opened["success"],opened
                        await sb.evaluate_js("document.body.innerHTML='<textarea id=note></textarea>';note.value='Keep draft';true")
                        if case=="competing":
                            assert (await manage("new",url=address))["success"]
                        assert (await manage("switch",target_id=seed["tab_id"]))["success"]
                    original=await matches(address)
                    reads=[]
                    async def delay(action,**kwargs):
                        result=await manage(action,**kwargs)
                        if action=="list":
                            reads.append(1)
                            if len(reads)==1 and case in ("stale","competing"):
                                result["tabs"]=[t for t in result["tabs"] if t["id"] not in original]
                            if case=="concurrent":
                                await asyncio.sleep(.15)
                        return result
                    async def locate():
                        return await sb.find_tab(address,adopt_first=False,open_if_missing=case!="lookup")
                    with patch.object(sb,"manage_tabs",delay):
                        results=await asyncio.gather(locate(),locate()) if case=="concurrent" else [await locate()]
                    remaining=await matches(address)
                    if case=="concurrent":
                        ok=len(remaining)==1 and all(r.get("tab_id")==remaining[0] and r["success"] for r in results)
                    elif case=="stale":
                        ok=(len(original)==1 and remaining==original and results[0].get("reused_existing_tab")
                            and (await sb.evaluate_js("note.value"))["result"]=="Keep draft")
                    else:
                        ok=not results[0]["success"] and set(remaining)==set(original)
                    print("PASS" if ok else "FAIL","tab open",case,len(original),len(remaining),[r.get("success") for r in results])
                    if not ok:
                        failures.append((case,results))
                for case in ("lost","rebound"):
                    inventory=sb._tab_inventory
                    calls=[]
                    async def unavailable():
                        calls.append(1)
                        items=await inventory()
                        if len(calls)==2:
                            if case=="lost":
                                return None
                            sb._invalidate_page_view()
                        return items
                    address=url+"/never?case="+case
                    with patch.object(sb,"_tab_inventory",unavailable):
                        blocked=await sb.find_tab(address,adopt_first=False,open_if_missing=True)
                    assert len(calls)==2 and blocked.get("opened") is False and not await matches(address),(case,blocked)
                    print("PASS tab open",case,"no creation")
                # Chrome serializes non-ASCII paths, queries and fragments.
                raw=url+"/caf\u00e9?city=\u6771\u4eac#r\u00e9sum\u00e9"
                encoded=url+"/caf%C3%A9?city=%E6%9D%B1%E4%BA%AC#r%C3%A9sum%C3%A9"
                assert (await manage("new",url=encoded))["success"]
                before=await matches(encoded)
                assert len(before)==1
                selected=await sb.find_tab(raw,adopt_first=False,open_if_missing=True)
                after=await matches(encoded)
                ok=selected.get("reused_existing_tab") and selected.get("tab_id")==before[0] and after==before
                print("PASS" if ok else "FAIL","tab open Unicode",len(before),len(after))
                if not ok:
                    failures.append(("Unicode",selected))
                assert not failures,failures
                return
            if "--cart-controls" in sys.argv:
                from app.services import browser_catalog
                await sb.find_or_open_site_tab(url + "/cart",False)
                async def js(expr):
                    return (await sb.evaluate_js(expr))["result"]
                await js("""document.body.innerHTML=`
                  <a data-testid="cart-link" style="display:block;width:60px;height:25px">2</a>
                  <div class="cart-item"><span class="product-name">Dear</span>
                  <span class="product-price">$10.00</span><span class="quantity">1</span><button>Remove</button></div>
                  <div style="height:3000px"></div>
                  <div class="cart-item"><span class="product-name">Cheap</span>
                  <span class="product-price">$3.00</span><span class="quantity">1</span><button>Remove</button></div>`;true""")
                assert any(e["label"]=="Shopping cart" for e in (await sb.observe())["elements"])
                await js("window.scrollTo(0,document.body.scrollHeight);true")
                position=await js("window.scrollY")
                assert position>50
                assert any(e["label"]=="Shopping cart" for e in (await sb.observe())["elements"])
                assert not browser_catalog.removal(await browser_catalog.cart_rows(sb),"high")
                await sb.observe(cart_controls=True)
                selected=browser_catalog.removal(await browser_catalog.cart_rows(sb),"high")
                assert selected and selected[1][2]=="Cheap" and position==await js("window.scrollY")
                print("PASS icon cart and offscreen removal indexed without scrolling")
                return
            if "--menus" in sys.argv:
                from app.services.browser_run import run_browser_steps
                async def js(expr):
                    return (await sb.evaluate_js(expr))["result"]
                spare = await sb.find_or_open_site_tab(url + "/keep", False)
                menu = await sb.find_or_open_site_tab(url + "/work", False)
                await js("""document.body.innerHTML='<style>#options{display:none}nav:hover #options{display:block}</style>'
                    +'<nav><button id=reports>Reports</button><div id=options><button id=export>Export CSV</button></div></nav>'
                    +'<output>Waiting</output><button hidden id=never>Never</button>';
                    window.sent=[];document.querySelector('#export').onclick=e=>{
                        sent.push(e.isTrusted);document.querySelector('output').textContent='File exported'};
                    true""")
                assert (await sb.manage_tabs("switch",target_id=spare["tab_id"]))["success"]
                await js("item.focus();item.value='unsaved';true")
                token = bc.background.set("Review reports")
                try:
                    assert (await sb.manage_tabs("switch",target_id=menu["tab_id"]))["success"]
                    assert await js("document.visibilityState") == "hidden"
                    viewport = await js("[innerWidth,innerHeight]")
                    assert min(viewport) > 100
                    async def leave_menu():
                        import websockets
                        async with websockets.connect(await sb._get_active_tab_ws_url()) as ws:
                            await sb._send_cdp(ws, "Input.dispatchMouseEvent", {"type":"mouseMoved","x":300,"y":280})
                        assert await js("options.offsetWidth") == 0
                        assert await js("[innerWidth,innerHeight]") == viewport
                    assert await js("options.offsetWidth") == 0
                    for selector, visible in (("#never",False),("#export",True)):
                        direct = await tools._execute_tool("browser_hover",{"target":"Reports","expect_selector":selector})
                        assert direct["success"] is visible, direct.get("error")
                        assert direct.get("visible_selector") == (selector if visible else None)
                        await leave_menu()
                    print("PASS agent hover tool distinguishes hidden and rendered menu items")
                    hover = {"action":"hover","target":"Reports","expect":{"selector":"#export"}}
                    wrong = await run_browser_steps(sb,[{**hover,"expect":{"selector":"#never"}}],max_recoveries=0)
                    assert wrong["status"] == "incomplete", "invisible menu reported open"
                    await leave_menu()
                    print("PASS hidden selector fails hover verification")
                    result = await run_browser_steps(sb,[hover,{"action":"click","target":"Export CSV",
                        "expect":{"text_contains":"File exported"}}])
                    assert result["status"] == "completed", str(result["steps"])[:900]
                    await leave_menu()
                    assert await js("[sent,options.offsetWidth,document.visibilityState]") == [[True],0,"hidden"]
                    print("PASS CSS menu opens in background with one trusted click, receipt and cleanup")
                    await js("""document.body.innerHTML='<style>.list{display:none}.group{width:200px}.group:hover>.list{display:block}'
                        +'button{display:block;width:190px;padding:10px}</style><h1>Team dashboard</h1>'
                        +'<div class=group><button aria-haspopup=menu>Reports</button><div class=list>'
                        +'<div class=group><button aria-haspopup=menu>Summaries</button><div class=list>'
                        +'<button id=weekly role=menuitem>Weekly summary</button><button role=menuitem>Monthly summary</button>'
                        +'</div></div><button role=menuitem>Activity history</button></div></div>';
                        window.eventsSeen=[];document.onclick=e=>eventsSeen.push([e.target.textContent,e.isTrusted]);true""")
                    async def menu_index(text):
                        observed=await sb.observe()
                        from app.services.browser_sandbox import _compact_element_map
                        found = next(e for e in observed["elements"] if e["text"] == text)
                        marker = "[menu item]" if text == "Weekly summary" else "[opens menu]"
                        assert marker in _compact_element_map([found])
                        return found["index"]
                    async def numbered(text):
                        result=await sb.interact_by_index(index=await menu_index(text),action="click")
                        assert result["success"], (text,result.get("error"))
                    await numbered("Reports")
                    await numbered("Summaries")
                    await numbered("Weekly summary")
                    assert await js("eventsSeen") == [[label,True] for label in ("Reports","Summaries","Weekly summary")]
                    print("PASS nested background menu uses three trusted numbered clicks in order")
                    if "--menu-stress" in sys.argv:
                        import websockets
                        done = asyncio.Event()
                        async def type_notes():
                            count = 0
                            async with websockets.connect(f"ws://127.0.0.1:{port}/devtools/page/{spare['tab_id']}") as ws:
                                async def note(expr):
                                    result = await sb._send_cdp(ws, "Runtime.evaluate", {"expression":expr,"returnByValue":True})
                                    return result["result"]["value"]
                                assert await note("window.losses=0;item.onblur=()=>losses++;item.value==='unsaved'")
                                while not done.is_set():
                                    await sb._send_cdp(ws,"Input.insertText",{"text":"x"})
                                    count += 1
                                    await asyncio.sleep(.035)
                                assert await note("[item.value,losses,document.hasFocus()]") == ["unsaved"+"x"*count,0,True]
                                await note("item.value='unsaved'")
                                return count
                        typing = asyncio.create_task(type_notes())
                        try:
                            for sequence in range(20):
                                await js("eventsSeen=[];true")
                                for label in ("Reports","Summaries","Weekly summary"):
                                    await numbered(label)
                                assert await js("eventsSeen") == [[n,True] for n in ("Reports","Summaries","Weekly summary")]
                                assert await js("[document.hidden,innerWidth,innerHeight]") == [True,*viewport]
                        finally:
                            done.set()
                            count = await typing
                        assert count >= 20
                        print("PASS 60 trusted background menu clicks while typing", count, "characters")
                    idx=await menu_index("Weekly summary")
                    await js("eventsSeen=[];weekly.onmousemove=()=>weekly.style.marginTop='60px';true")
                    moved=await sb.interact_by_index(index=idx,action="click")
                    assert not moved["success"] and moved["retryable"] is False and await js("eventsSeen") == []
                    print("PASS nested menu reflow after pointer movement prevents stale click")
                    await js("weekly.onmousemove=null;weekly.style.marginTop='';true")
                    idx=await menu_index("Weekly summary")
                    await js("weekly.parentNode.style.display='none';true")
                    hidden=await sb.interact_by_index(index=idx,action="click")
                    assert not hidden["success"] and hidden["retryable"] is False and await js("eventsSeen") == [], (
                        hidden.get("success"),await js("eventsSeen"))
                    print("PASS collapsed submenu cannot receive a synthetic click after observation")
                    assert (await sb.manage_tabs("switch",target_id=spare["tab_id"]))["success"]
                    assert await js("[document.visibilityState,document.activeElement.id,item.value]") == ["visible","item","unsaved"]
                    print("PASS background menu preserves other tab focus and text")
                finally:
                    bc.background.reset(token)
                return

            if "--geometry" in sys.argv:
                page = await sb.find_or_open_site_tab(url + "/work", False)
                assert page["success"] and (await sb.claim_tab(page["tab_id"]))["success"]

                async def js(expr):
                    return (await sb.evaluate_js(expr))["result"]

                token = bc.background.set("Work on the embedded order")
                try:
                    await js("""document.body.innerHTML='<div id=wrap style="position:absolute;left:120px;top:80px;transform-origin:0 0">'
                        +'<iframe id=outer style="display:block;width:600px;height:300px;border:4px solid;padding:6px;transform-origin:0 0"></iframe></div>';
                        window.eventsSeen=[];
                        outer.contentDocument.body.innerHTML='<iframe id=inner style="position:absolute;left:30px;top:20px;'
                            +'width:500px;height:250px;border:0;transform-origin:0 0"></iframe>';
                        window.nested=outer.contentDocument.querySelector('#inner');
                        nested.contentDocument.body.innerHTML='<button id=target style="position:absolute;left:160px;top:60px;width:80px;height:40px">Review</button>'
                            +'<button id=trap style="position:absolute;left:320px;top:130px;width:80px;height:40px">Discard</button>'
                            +'<input aria-label="Project" style="position:absolute;left:150px;top:15px;width:120px;height:30px">';
                        nested.contentDocument.onclick=e=>eventsSeen.push([e.target.id,e.isTrusted]);true""")
                    # Independent hit-test oracle. Ask Chrome which node sees the old
                    # coordinates on this local fixture without dispatching a click.
                    import websockets
                    await js("""outer.style.transform='scale(.6)';window.hovered=null;
                        nested.contentDocument.onmousemove=e=>hovered=e.target.id;true""")
                    async with websockets.connect(await sb._get_active_tab_ws_url()) as ws:
                        await sb._send_cdp(ws, "Input.dispatchMouseEvent", {"type":"mouseMoved","x":360,"y":190})
                    assert await js("hovered") == "trap"
                    print("PASS Chrome confirms old coordinates hit Discard")
                    for label, parent, outer_css, inner, expected in [
                        ("scaled", "none", "scale(.6)", "none", [264,146,48,24]),
                        ("nested", "scale(1.2,.8)", "none", "scale(.75,1.25)", [348,184,72,40]),
                        ("rotated", "none", "rotate(90deg)", "none", [10,320,40,80]),
                        ("skewed", "none", "matrix(1,0,.5,1,0,0)", "none", [415,190,100,40]),
                        ("mirrored", "none", "translateX(620px) scaleX(-1)", "none", [500,190,80,40]),
                    ]:
                        await js("wrap.style.transform="+json.dumps(parent)+";outer.style.transform="+json.dumps(outer_css)
                            +";nested.style.transform="+json.dumps(inner)+";eventsSeen=[];true")
                        obs = await sb.observe()
                        target = next(e for e in obs["elements"] if e["text"] == "Review")
                        actual = [target[k] for k in ("x","y","w","h")]
                        assert all(abs(a-b)<=1 for a,b in zip(actual,expected)), (label,actual,expected)
                        box = await sb.find_element_box("#target")
                        assert [box["cx"],box["cy"],box["width"],box["height"]] == actual
                        for direct in (False, True):
                            result = await sb.click("#target") if direct else await sb.interact_by_index(
                                index=target["index"], action="click")
                            assert result["success"], (label,direct,result.get("error"))
                        assert await js("eventsSeen") == [["target",True],["target",True]], label
                        print("PASS transformed nested frame",label)
                    await js("outer.style.transform='scale(.6)';eventsSeen=[];true")
                    await js("""window.doc=nested.contentDocument;
                        window.btn=doc.querySelector('#target');
                        window.copy=btn.cloneNode(true);copy.id='copy';copy.style.left='20px';
                        doc.body.appendChild(copy);hovered=null;true""")
                    result = await sb.hover("Review")
                    assert not result["success"] and not result.get("retryable",True), "ambiguous hover accepted"
                    assert await js("hovered") is None
                    print("PASS ambiguous hover does not move the pointer")
                    await js("""copy.remove();window.cover=document.createElement('div');
                        cover.style='position:fixed;inset:0;z-index:9999';document.body.appendChild(cover);
                        window.coverHits=0;cover.onmousemove=()=>coverHits++;true""")
                    obs = await sb.observe()
                    idx = next(e["index"] for e in obs["elements"] if e["text"] == "Review")
                    for direct in (True,False):
                        result = await sb.hover("#target") if direct else await sb.interact_by_index(index=idx,action="hover")
                        assert not result["success"] and await js("coverHits") == 0
                    print("PASS overlay blocks direct and numbered hover before dispatch")
                    await js("cover.remove();hovered=null;true")
                    result = await sb.hover("Review")
                    assert result["success"] and result["hovered"]["tagName"] == "BUTTON" and await js("hovered") == "target", (result.get("error"), await js("[hovered, btn.matches(':hover')]"))
                    print("PASS direct text hover reaches the scaled nested control")
                    await js("btn.onmousemove=()=>btn.style.left='220px';true")
                    result = await sb.interact_by_index(index=idx,action="hover")
                    assert not result["success"] and result.get("outcome") == "UNKNOWN"
                    await js("btn.onmousemove=null;btn.style.left='160px';true")
                    print("PASS moved hover target is not reported as reached")
                    guard = {}
                    obs = await sb.observe(draft_guard=guard)
                    idx = next(e["index"] for e in obs["elements"] if e["text"] == "Project")
                    result = await sb.interact_by_index(index=idx,action="type",text="Harbor",draft_guard=guard)
                    assert result["success"] and await js("nested.contentDocument.querySelector('input').value") == "Harbor"
                    print("PASS draft focus validation inside scaled frame")
                    await js("""nested.contentDocument.querySelector('#target').onmousemove=()=>{
                        outer.style.transform='scale(.35)';
                    };true""")
                    from app.services import action_ladder
                    result = await action_ladder.browser_click_escalated(sb,"#target",coords_hint=(360,190))
                    assert len(result["attempts"]) == 1
                    assert not result["success"] and result.get("retryable") is False and await js("eventsSeen") == []
                    print("PASS changed frame scale during hover prevents click")
                    await js("outer.style.transform='perspective(700px) rotateY(35deg)';eventsSeen=[];true")
                    result = await sb.click("#target")
                    assert not result["success"] and await js("eventsSeen") == []
                    print("PASS unsupported 3D perspective does not dispatch a guessed click")
                    from unittest.mock import AsyncMock
                    for reason in ({"outcome":"UNKNOWN"}, {"refused":True}, {"retryable":False}, {"needs_app_ok":True}):
                        desktop = AsyncMock()
                        desktop.click.return_value = {"success":False,**reason}
                        result = await action_ladder.desktop_click_escalated(
                            desktop, element=1, coords_hint=(20,20), vision_locator=AsyncMock())
                        assert not result["success"] and desktop.click.await_count == 1
                        browser = AsyncMock()
                        browser.click.return_value = {"success":False}
                        browser.click_coordinates.return_value = {"success":False,**reason}
                        locate = AsyncMock()
                        result = await action_ladder.browser_click_escalated(
                            browser,"Review",coords_hint=(20,20),vision_locator=locate)
                        assert not result["success"] and not locate.called
                    print("PASS no desktop or browser replay after a refusal, uncertain dispatch or terminal stop")
                finally:
                    bc.background.reset(token)
                    sb.release_tab_claim()
                return
            if "--embedded" in sys.argv:
                page = await sb.find_or_open_site_tab(url + "/work", False)
                assert page["success"] and (await sb.claim_tab(page["tab_id"]))["success"]

                async def js(expr):
                    return (await sb.evaluate_js(expr))["result"]

                token = bc.background.set("Check the embedded tracking widget")
                try:
                    await js("""document.body.innerHTML='<input aria-label="Outside" value="leave alone"><br>'
                        + '<iframe id=panel style="margin:40px;border:5px solid;padding:3px;width:500px;height:230px"></iframe>'
                        + '<iframe id=hidden hidden></iframe>';
                        window.eventsSeen=[];
                        hidden.contentDocument.body.innerHTML='<input aria-label="Hidden">';
                        const root=panel.contentDocument.body;
                        root.innerHTML='<span id=label>Order number</span><input aria-labelledby=label required>'
                            + '<div id=widget></div><input type=password value="opaque-test">';
                        const shadow=root.querySelector('#widget').attachShadow({mode:"open"});
                        shadow.innerHTML='<label>Reference <input></label><button>Look up</button>';
                        shadow.querySelector("button").onclick=e=>eventsSeen.push([e.isTrusted,
                            root.querySelector("input").value,shadow.querySelector("input").value]);true""")
                    before = {t["id"]:t["url"] for t in (await sb.manage_tabs("list"))["tabs"] if t["type"] == "page"}
                    observed = await sb._page_read(sb.observe)
                    controls = observed["elements"]
                    assert len(controls) == 5, [(c["text"],c["index"]) for c in controls]
                    assert len(set(c["index"] for c in controls)) == 5
                    assert "opaque-test" not in str(observed) and "Hidden" not in observed["text_map"]
                    ids = {c["text"]:c["index"] for c in controls}
                    assert await sb._field_question(ids["Order number"]) == "Order number"
                    assert "Order number" in await sb._invalid_form_fields()
                    button = next(c for c in controls if c["text"] == "Look up")
                    assert button["x"] > 40 and button["y"] > 80
                    print("PASS unique numbered controls, labels, validation and masked password across embedded roots")
                    for label, val in [("Order number","PINE-47"),("Reference","external")]:
                        idx = ids[label]
                        result = await sb.interact_by_index(index=idx,action="type",text=val)
                        assert result["success"], result.get("error")
                        assert val in await sb._field_state(idx)
                    assert not await sb._invalid_form_fields()
                    assert (await sb.interact_by_index(index=ids["Look up"], action="click"))["success"]
                    assert await js("eventsSeen") == [[True,"PINE-47","external"]]
                    assert await js("document.querySelector('input').value") == "leave alone"
                    after = {t["id"]:t["url"] for t in (await sb.manage_tabs("list"))["tabs"] if t["type"] == "page"}
                    assert before == after and sb.active_tab_id == page["tab_id"], (before, after)
                    print("PASS two embedded entries, verified read-back and one trusted click on the original tab")
                    await js("""hidden.contentDocument.body.innerHTML='<p>hidden-frame-receipt</p>';
                        panel.contentDocument.querySelector('#widget').shadowRoot.innerHTML +=
                            '<p>Receipt XYZ-92</p><p hidden>hidden-shadow-receipt</p><script>/*script-receipt*/</script>';true""")
                    for text in [await sb._page_text_snapshot(), (await sb.extract_clean_markdown())["markdown"],
                                 (await sb.extract_content())["text_preview"]]:
                        assert "Receipt XYZ-92" in text and "opaque-test" not in text
                        assert not any(x in text for x in ("hidden-frame-receipt","hidden-shadow-receipt","script-receipt"))
                    print("PASS visible embedded receipt reaches all three readers without hidden templates")
                    await js("""panel.contentDocument.body.innerHTML='<button id=copy>Look up</button>';
                        const dup=panel.contentDocument.querySelector('button');
                        dup.setAttribute("data-xod-idx", """ + str(ids["Look up"]) + """);
                        dup.onclick=()=>eventsSeen.push("bad");true""")
                    stale = await sb.interact_by_index(index=ids["Look up"],action="click")
                    assert not stale["success"] and not stale["retryable"] and await js("eventsSeen.length") == 1
                    print("PASS replaced embedded control cannot inherit the earlier click")
                    await js("""panel.contentDocument.body.innerHTML='<div id=widget></div>';
                        panel.contentDocument.querySelector('#widget').attachShadow({mode:'open'}).innerHTML=
                        '<label>Project <input id=project></label><input id=other>';true""")
                    for changed in (True,False):
                        guard = {}
                        obs = await sb.observe(draft_guard=guard)
                        assert guard["state"][:2] == [sb.current_url, await sb._page_text_snapshot()]
                        project = next(c["index"] for c in obs["elements"] if c["text"] == "Project")
                        widget_root = "panel.contentDocument.querySelector('#widget').shadowRoot"
                        if changed:
                            await js(widget_root + ".querySelector('#other').value='my edit';true")
                        result = await sb.interact_by_index(index=project, action="type", text="Harbor", draft_guard=guard)
                        assert result["success"] == (not changed), result.get("error")
                        assert await js(widget_root + ".querySelector('#project').value") == ("" if changed else "Harbor")
                    print("PASS guarded nested draft rejects sibling edits and accepts fresh entry")
                finally:
                    bc.background.reset(token)
                    sb.release_tab_claim()
                return
            if "--selectors" in sys.argv:
                page = await sb.find_or_open_site_tab(url + "/work", False)
                assert page["success"] and (await sb.claim_tab(page["tab_id"]))["success"]

                async def js(expr):
                    return (await sb.evaluate_js(expr))["result"]

                async def setup(html):
                    await js("document.body.innerHTML="+json.dumps(html)+";window.actions=[];"
                             "document.oninput=e=>actions.push('input');document.onclick=e=>actions.push('click');true")

                token = bc.background.set("Check one exact field")
                try:
                    for alt in (False, True):
                        async def enter(sel):
                            if alt:
                                return await sb.interact_by_index(selector=sel, action="type", text="new")
                            return await sb.type_text(sel, "new")

                        async def click(sel):
                            if alt:
                                return await sb.interact_by_index(selector=sel, action="click")
                            return await sb.click(sel)

                        for label, html, op, target in [
                            ("duplicate inputs", '<input name=city><input name=city>', enter, '[name=city]'),
                            ("duplicate buttons", '<button>Save</button><button>Save</button>', click, 'button'),
                            ("shadow duplicate", '<input id=town><div id=host></div>', enter, '#town'),
                            ("frame duplicate", '<input id=town><iframe id=frame></iframe>', enter, '#town'),
                            ("blank", '<input>', enter, '   '),
                        ]:
                            await setup(html)
                            if label == "shadow duplicate":
                                await js("host.attachShadow({mode:'open'}).innerHTML='<input id=town>';true")
                            if label == "frame duplicate":
                                await js("frame.contentDocument.body.innerHTML='<input id=town>';true")
                            result = await op(target)
                            assert await js("actions") == [], (label,alt,await js("actions"))
                            assert not result["success"] and result.get("retryable") is False, (label,alt)
                        print("PASS duplicate, shadow, frame and blank targets blocked",alt)
                        await setup('<input id=town onfocus="this.value=123">')
                        result = await enter("#town")
                        assert not result["success"] and not result["retryable"]
                        assert await js("[town.value,actions]") == ["123",[]]
                        await setup('<input id=town onfocus="this.after(this.cloneNode())">')
                        result = await enter("#town")
                        assert not result["success"] and not result["retryable"] and await js("actions") == []
                        print("PASS focus-time value and selector changes preserved",alt)
                        await setup('<input hidden name=city><input id=town name=city>')
                        assert (await enter("[name=city]"))["success"]
                        assert await js("[town.value,actions]") == ["new",["input"]]
                        print("PASS one visible target selected",alt)
                        await setup('<div id=host></div><iframe id=frame></iframe>')
                        await js("""host.attachShadow({mode:'open'}).innerHTML='<input id=inner>';
                            frame.contentDocument.body.innerHTML='<input id=nested><button id=inside>Save</button>';
                            frame.contentDocument.querySelector('button').onclick=e=>actions.push(e.isTrusted);true""")
                        for selector in ("#inner","#nested"):
                            assert (await enter(selector))["success"], (alt,selector)
                        assert await js("[host.shadowRoot.querySelector('input').value,frame.contentDocument.querySelector('input').value]") == ["new","new"]
                        assert (await click("#inside"))["success"] and await js("actions") == [True]
                        print("PASS shadow and frame entry with one trusted frame click",alt)
                        await setup('<input id=town oninput="setTimeout(()=>this.value=123,30)">')
                        result = await enter("#town")
                        assert not result["success"] and result.get("retryable") is False
                        reset_state=await js("[town.value,actions]")
                        assert reset_state == ["123",["input"]],(alt,reset_state,result.get("error"))
                        print("PASS delayed reset never reported as successful entry",alt)
                    await setup('<input placeholder="Billing city"><input id=town placeholder="City">')
                    assert (await sb.type_text("City","new"))["success"]
                    assert await js("town.value") == "new"
                    await setup('<button><span>Save</span></button><button>Save copy</button>')
                    assert (await sb.click("Save"))["success"] and await js("actions") == ["click"]
                    print("PASS exact field and nested button win over partial matches")
                    await setup('<button>Save</button><button>Save</button>')
                    for op in (sb.click("Save"),sb.interact_by_index(text_target="Save",action="click")):
                        result = await op
                        assert not result["success"] and not result["retryable"] and await js("actions") == []
                    print("PASS duplicate text actions blocked")
                    from app.services.browser_run import _do_action
                    recovery = await _do_action(sb, {"action":"click", "target":"Save"}, {}, {}, "alternate")
                    assert not recovery["success"] and not recovery["retryable"] and await js("actions") == []
                    await setup('<button>Save copy</button><button id=save>Save</button>')
                    await js("document.onclick=e=>actions.push(e.target.id);true")
                    recovery = await _do_action(sb, {"action":"click", "target":"Save"}, {}, {}, "alternate")
                    assert recovery["success"] and await js("actions") == ["save"]
                    print("PASS browser-run recovery resolves a unique exact target and rejects ties")
                finally:
                    bc.background.reset(token)
                    sb.release_tab_claim()
                return
            if "--scan-race" in sys.argv:
                page = await sb.find_or_open_site_tab(url + "/work", False)
                assert page["success"] and (await sb.claim_tab(page["tab_id"]))["success"]

                async def js(expr):
                    return (await sb.evaluate_js(expr))["result"]

                async def rescan(change):
                    await js(change + ";true")
                    return await sb.observe()

                token = bc.background.set("Edit the original form")
                try:
                    for label, change, action in [
                        ("reordered fields", "b.before(a);a.before(b)", "type"),
                        ("same field edited", "a.value='manual'", "type"),
                        ("field replaced", "a.replaceWith(a.cloneNode(true))", "type"),
                        ("batch reorder", "a.before(b)", "batch"),
                        ("button reorder", "save.before(removeBtn)", "click"),
                        ("changed action", "save.innerText='Delete'", "click"),
                        ("substitute button", "save.replaceWith(save.cloneNode(true))", "click"),
                    ]:
                        await js("""document.body.innerHTML='<input id=a><input id=b>'
                            +'<button id=save>Save</button><button id=removeBtn>Delete</button>';
                            window.actions=[];document.oninput=e=>actions.push(e.target.id);
                            document.onclick=e=>actions.push(e.target.id);true""")
                        original = await sb._page_read(sb.observe)
                        idx = original["elements"][2 if action == "click" else 0]["index"]
                        await asyncio.create_task(rescan(change))
                        state = "[a.value,b.value,actions]"
                        before = await js(state)
                        if action == "batch":
                            result = await sb.fill_form([dict(index=idx, value="stale")])
                        else:
                            result = await sb.interact_by_index(index=idx, action=action, text="stale")
                        after = await js(state)
                        assert after == before, (label, after)
                        assert not result["success"] and result.get("retryable") is False, label
                        print("PASS concurrent scan preserved", label)
                    original = await sb._page_read(sb.observe)
                    idx = original["elements"][0]["index"]
                    await asyncio.create_task(rescan("b.value='unrelated'"))
                    result = await sb.interact_by_index(index=idx, action="type", text="intended")
                    assert result["success"] and await js("[a.value,b.value]") == ["intended","unrelated"]
                    print("PASS unrelated rescan permits unchanged intended field")
                    from app.services import activity
                    async def tool(chat, name, **args):
                        owner = activity.origin.set("chat:" + chat)
                        try:
                            return await tools._execute_tool(name, args)
                        finally:
                            activity.origin.reset(owner)

                    await js("document.body.innerHTML='<input id=first><input id=second>';true")
                    first = await asyncio.create_task(tool("alpha", "browser_observe"))
                    idx = first["elements"][0]["index"]
                    await js("first.before(second);true")
                    await asyncio.create_task(tool("beta", "browser_observe"))
                    stale = await asyncio.create_task(tool("alpha", "browser_interact", index=idx,
                                                           action="type", text="wrong"))
                    assert await js("[first.value,second.value]") == ["",""]
                    assert not stale["success"] and stale.get("retryable") is False
                    unseen = await asyncio.create_task(tool("gamma", "browser_interact", index=idx,
                                                            action="type", text="unseen"))
                    assert not unseen["success"] and await js("second.value") == ""
                    print("PASS chat without a read cannot borrow another chat's field")
                    fresh = await asyncio.create_task(tool("beta", "browser_interact", index=idx,
                                                           action="type", text="right"))
                    assert fresh["success"] and await js("[first.value,second.value]") == ["","right"]
                    print("PASS separate tool tasks retain each chat's observation")
                    await sb.observe()
                    for _ in range(8):
                        await asyncio.create_task(sb.observe())
                    expired = await sb.interact_by_index(index=idx, action="type", text="expired")
                    assert not expired["success"] and expired.get("retryable") is False
                    assert await js("second.value") == "right"
                    print("PASS expired observation cannot borrow the latest index")
                finally:
                    bc.background.reset(token)
                    sb.release_tab_claim()
                return
            if "--batch-race" in sys.argv:
                opened = await sb.find_or_open_site_tab(url + "/work", False)
                assert opened["success"], opened

                async def js(expr):
                    return (await sb.evaluate_js(expr))["result"]

                async def setup(handler):
                    await js("""document.body.innerHTML = '<form id="contact"><input id="city" name="city">'
                        + '<input id="postal" value="start"><textarea id="note"></textarea>'
                        + '<button id="save">Save draft</button></form>';
                        window.writes = []; window.submits = 0;
                        contact.oninput = e => writes.push(e.target.id);
                        contact.onsubmit = e => {e.preventDefault(); submits++};
                        """ + handler + ";true")

                fields = [dict(name="city", value="Portland"), dict(selector="#postal", value="97205"),
                          dict(selector="#note", value="last")]
                for label, handler, expected in [
                    ("dependent value", "city.oninput=()=>postal.value='other'", "other"),
                    ("focus change", "postal.onfocus=()=>postal.value='other'", "other"),
                    ("replacement", "city.oninput=()=>postal.replaceWith(postal.cloneNode())", "start"),
                    ("redirected focus", "postal.onfocus=()=>note.focus()", "start"),
                    ("previous edit", "postal.onfocus=()=>city.value='mine'", "start"),
                    ("silent record switch", "contact.dataset.recordId='A';postal.onfocus=()=>contact.dataset.recordId='B'", "start"),
                    ("new record", "postal.onfocus=()=>contact.insertAdjacentHTML('afterbegin','<h2>Record B</h2>')", "start"),
                ]:
                    await setup(handler)
                    result = await sb.fill_form(fields, "#save")
                    state = await js("[postal.value,note.value,writes,submits]")
                    assert state == [expected, "", ["city"], 0], (label, state)
                    assert not result["success"] and not result["retryable"], label
                    assert result["filled_summary"]["filled_count"] == 1
                    print("PASS batch preserves", label)
                for bad in (dict(selector="#absent", value="x"), dict(selector="#city", value="twice")):
                    await setup("")
                    result = await sb.fill_form(fields+[bad], "#save")
                    assert not result["success"] and await js("[writes,submits]") == [[],0]
                print("PASS invalid or duplicate target blocks all batch writes")
                await setup("")
                idx = (await sb.observe())["elements"][1]["index"]
                await js("postal.value='mine';true")
                result = await sb.fill_form([fields[0], dict(index=idx, value="97205")], "#save")
                assert not result["success"] and await js("[postal.value,writes,submits]") == ["mine",[],0]
                print("PASS indexed batch checks prior observation before starting")
                await setup("city.oninput=()=>save.replaceWith(save.cloneNode(true))")
                result = await sb.fill_form(fields, "#save")
                assert not result["success"] and await js("submits") == 0
                print("PASS replacement submit button never clicked")
                await setup("note.oninput=()=>contact.action='/different'")
                result = await sb.fill_form(fields, "#save")
                assert not result["success"] and await js("submits") == 0
                print("PASS changed form destination blocks dispatch")
                await setup("""note.insertAdjacentHTML('beforebegin',
                    '<select id=office><option>East</option><option>East</option></select>')""")
                result = await sb.fill_form([fields[0],dict(selector="#office",value="East")], "#save")
                assert not result["success"] and await js("[writes,submits]") == [[],0]
                print("PASS ambiguous option prevents partial batch")
                await setup("""postal.setAttribute("role","combobox");postal.setAttribute("aria-controls","options");
                    postal.oninput=()=>{postal.value="mine";document.body.insertAdjacentHTML("beforeend",
                    '<div id=options><div role=option onclick="postal.value=97205">97205</div></div>')}""")
                result = await sb.fill_form(fields, "#save")
                assert not result["success"] and await js("[postal.value,note.value,submits]") == ["mine","",0]
                print("PASS combobox input changes survive option loading")
                await setup("")
                result = await sb.fill_form(fields, "#save")
                assert result["filled_summary"]["submitted"]
                assert await js("[city.value,postal.value,note.value,writes,submits]") == [
                    "Portland","97205","last",["city","postal","note"],1]
                print("PASS unchanged form fills three fields and submits exactly once")
                return
            if "--batch-post" in sys.argv:
                await sb.find_or_open_site_tab(url+"/work",False)
                async def js(expr):
                    return (await sb.evaluate_js(expr))["result"]
                failures=[]
                for event,change in (("click","record.value='B'"),("click","note.value='Wrong'"),
                                     ("submit","record.value='B'"),("submit","note.value='Wrong'"),
                                     ("submit","note.name='other'"),("click","note.name='other'"),
                                     ("submit","const copy=note.cloneNode(); copy.id='duplicate'; copy.setAttribute('form','edit'); document.body.append(copy)"),
                                     ("click","extra.checked=true"), ("focus","extra.checked=true"),
                                     ("submit","pick.options[1].selected=true"),
                                     ("stable","")):
                    await js("""document.body.innerHTML='<form id="edit" method="post" action="/save-record">'
                        + '<input id="note" name="note" value="Draft"><input type=checkbox name=extra id=extra>'
                        + '<select multiple id=pick name=pick><option>One</option><option>Two</option></select></form>'
                        + '<input id="record" type=hidden name="order" form="edit" value="A">'
                        + '<button id="store" form="edit">Save</button>';true""")
                    if change:
                        await js(("store.form" if event=="submit" else "store")+
                                 ".addEventListener("+json.dumps(event)+",()=>{"+change+"});true")
                    start=len(saved_forms)
                    result=await sb.fill_form([{"selector":"#note","value":"Updated"}],"#store")
                    await asyncio.sleep(.3)
                    posted=saved_forms[start:]
                    expected=[{"order":["A"],"note":["Updated"]}] if event=="stable" else []
                    ok=posted==expected and result["success"]==(event=="stable") and result.get("retryable") is False
                    if not ok:
                        failures.append((event,change))
                    print("PASS" if ok else "FAIL","batch POST",event,change,posted,result.get("detail"))
                assert not failures, failures
                return
            if "--direct-post" in sys.argv:
                await sb.find_or_open_site_tab(url+"/work",False)
                async def js(expr):
                    return (await sb.evaluate_js(expr))["result"]
                failures=[]
                for mode,event in (("index","observe"),("enter","observe"),("index","pointerdown"),("selector","mousemove"),
                                   ("selector","click"),("enter","keydown"),("space","click"),
                                   ("implicit","submit"),("type","submit"),("index","submit"),
                                   ("selector","stable"),("enter","stable"),("space","stable"),
                                   ("implicit","stable"),("type","stable"),("index","stable")):
                    await js("""document.body.innerHTML='<form id="edit" method="post" action="/save-record">'
                        + '<input id=note name=note value=Draft></form>'
                        + '<input type=checkbox id=extra name=extra form=edit>'
                        + '<button id=store form=edit>Save</button>';
                        window.swap=()=>extra.checked=true;store.focus();true""")
                    if mode=="implicit":
                        await js("store.remove();note.focus();true")
                    if event=="mousemove":
                        await js("store.style.marginLeft='150px';true")
                    if event not in ("stable","observe"):
                        await js(("document.getElementById('edit')" if event=="submit" else "store")+
                                 ".addEventListener("+json.dumps(event)+",swap);true")
                    await sb.observe()
                    if event=="observe":
                        await js("swap();true")
                    start=len(saved_forms)
                    if mode=="type":
                        result=await sb.type_text("#note","Updated",clear_first=True,press_enter=True)
                    elif mode=="index":
                        result=await sb.interact_by_index(index=await js("store.getAttribute('data-xod-idx')"),action="click")
                    elif mode=="selector":
                        result=await sb.click("#store")
                    else:
                        result=await sb.press_key("Space" if mode=="space" else "Enter",
                                                  observed=sb._scan_token() if event=="observe" else None)
                    await asyncio.sleep(.3)
                    if event=="mousemove":
                        assert await js("extra.checked"),("hover fixture did not fire",result.get("error"))
                    posted=saved_forms[start:]
                    expected=[{"note":["Updated" if mode=="type" else "Draft"]}] if event=="stable" else []
                    ok=posted==expected and bool(result.get("success"))==bool(expected)
                    print("PASS" if ok else "FAIL","direct POST",mode,event,posted,result.get("error"))
                    if not ok:
                        failures.append((mode,event))
                assert not failures,failures
                return
            if "--save-post" in sys.argv:
                await sb.find_or_open_site_tab(url+"/work",False)
                async def js(expr):
                    return (await sb.evaluate_js(expr))["result"]
                for mode,event in (("index","pointerdown"),("selector","click"),("enter","click"),
                                   ("selector","submit"),("index","observe"),("enter","keydown"),
                                   ("index","disable"),("index","stable"),("selector","stable"),("enter","stable")):
                    await js("""document.body.innerHTML='<form id="edit" method="post" action="/save-record">'
                        + '<input name="note" value="Draft"><input name="elements" type=hidden value="1"></form>'
                        + '<input id="record" type=hidden name="order" form="edit" value="A">'
                        + '<button id="store" form="edit">Save</button>';
                        window.switchOrder=()=>record.value='B';
                        store.focus();true""")
                    if event=="disable":
                        await js("store.onpointerdown=()=>record.disabled=true;true")
                    elif event not in ("observe","stable"):
                        await js(("store.form" if event=="submit" else "store")+
                                 ".addEventListener("+json.dumps(event)+",switchOrder);true")
                    await sb.observe()
                    if event=="observe":
                        await js("switchOrder();true")
                    start=len(saved_forms)
                    if mode=="enter":
                        result=await sb.press_key("Enter")
                    elif mode=="index":
                        result=await sb.interact_by_index(index=await js("store.getAttribute('data-xod-idx')"),action="click")
                    else:
                        result=await sb.click("#store")
                    await asyncio.sleep(.3)
                    posted=saved_forms[start:]
                    expected=[{"order":["A"],"note":["Draft"],"elements":["1"]}] if event=="stable" else []
                    assert posted==expected,(mode,event,posted,result.get("success"))
                    assert bool(result.get("success"))==bool(expected),(mode,event,result.get("error"))
                    print("PASS local POST",mode,event,len(posted))
                assert len(saved_forms)==3,saved_forms
                async def identity():
                    return await bc.form_stamp(sb,sb.active_port(),sb.active_tab_id,sb.current_url,
                                               bind_document=True,headings_only=True)
                for event in ("focus","observe","stable"):
                    await js("""store.focus();record.value='A';window.edits=[];
                        window.editor=document.querySelector('[name=note]');
                        editor.value='Draft';editor.oninput=()=>edits.push(record.value);
                        editor.onfocus=null;true""")
                    if event=="focus":
                        await js("editor.onfocus=switchOrder;true")
                    before=await identity()
                    await sb.observe()
                    if event=="observe":
                        await js("switchOrder();true")
                    result=await sb.interact_by_index(index=await js("editor.getAttribute('data-xod-idx')"),
                                                      action="type",text="Updated")
                    actual=await js("[editor.value,edits]")
                    expected=["Updated",["A"]] if event=="stable" else ["Draft",[]]
                    assert actual==expected,(event,actual,result.get("success"))
                    after=await identity()
                    assert before and after and (before==after)==(event=="stable"),event
                    print("PASS hidden order edit",event)
                return
            if "--save-selection" in sys.argv:
                await sb.find_or_open_site_tab(url+"/work",False)
                async def js(expr):
                    return (await sb.evaluate_js(expr))["result"]
                for mode,event in (("index","pointerdown"),("selector","mouseup"),("index","click"),
                                   ("enter","click"),("selector","record"),("selector","stable"),
                                   ("index","stable"),("enter","stable")):
                    await js("""document.body.innerHTML='<div role="grid"><div role="row" aria-selected=true>Alpha</div>'
                        + '<div role="row" aria-selected=false>Beta</div></div><form data-record-id=A>'
                        + '<input value="note"><button id=store>Save</button></form>';
                        window.writes=[];window.clicks=0;
                        window.swap=()=>{
                            const rows=document.querySelectorAll('[role=row]');
                            rows[0].ariaSelected='false';rows[1].ariaSelected='true';
                        };
                        store.form.onsubmit=e=>{
                            e.preventDefault();
                            writes.push([document.querySelector('[aria-selected=true]').innerText,store.form.dataset.recordId]);
                        };
                        store.onclick=()=>clicks++;
                        store.focus();true""")
                    if event=="record":
                        await js("store.onpointerdown=()=>store.form.dataset.recordId='B';true")
                    elif event!="stable":
                        await js("store.addEventListener("+json.dumps(event)+",swap);true")
                    await sb.observe()
                    if mode=="enter":
                        result=await sb.press_key("Enter")
                    elif mode=="index":
                        idx=await js("store.getAttribute('data-xod-idx')")
                        result=await sb.interact_by_index(index=idx,action="click")
                    else:
                        result=await sb.click("#store")
                    actual=await js("[clicks,writes]")
                    expected=[1,[["Alpha","A"]]] if event=="stable" else [int(event=="click"),[]]
                    assert actual==expected,(mode,event,actual,result.get("success"))
                    assert bool(result.get("success"))==(event=="stable"),(mode,event,result.get("error"))
                    print("PASS save selection",mode,event,actual)
                return
            if "--click-receipt" in sys.argv:
                await sb.find_or_open_site_tab(url+"/check",False)
                await sb.evaluate_js("window.presses=0;go.onclick=()=>{presses++;go.textContent='Done'}")
                send=sb._send_cdp
                async def dropped(ws,method,params=None,**kwargs):
                    if method=="Input.dispatchMouseEvent" and params.get("type") in ("mousePressed","mouseReleased"):
                        return {}
                    return await send(ws,method,params,**kwargs)
                with patch.object(sb,"_send_cdp",dropped):
                    idx=next(e["index"] for e in (await sb.observe())["elements"] if e["tag"]=="button")
                    for result in (await sb.click("#go"),await sb.interact_by_index(index=idx,action="click")):
                        assert not result["success"] and result.get("outcome")=="UNKNOWN",result.get("error")
                    assert (await sb.evaluate_js("presses"))["result"]==0
                    print("PASS dispatch acknowledgment without a delivered click is unconfirmed")
                assert (await sb.click("#go"))["success"]
                assert (await sb.evaluate_js("presses"))["result"]==1
                print("PASS trusted click confirmed when the control changes its label")
                for fragment,expected in (("this.received=this.receipt",1),("return this.received()",2)):
                    async def lost(ws,method,params=None,**kwargs):
                        if method=="Runtime.callFunctionOn" and fragment in params.get("functionDeclaration",""):
                            return {"exceptionDetails":{"text":"test"}}
                        return await send(ws,method,params,**kwargs)
                    with patch.object(sb,"_send_cdp",lost):
                        result=await sb.click("#go")
                        assert not result["success"],result
                        assert (await sb.evaluate_js("presses"))["result"]==expected
                    print("PASS missing click proof prevents success",fragment)
                bind=sb._bound_input
                for change in ("move","replace","rename","retarget","cover"):
                    await sb.evaluate_js("""document.body.innerHTML='<a id="moveLink" href="/target">Result</a>';
                        window.clicked=0; document.onclick=e=>{e.preventDefault();clicked++};true""")
                    idx=next(e["index"] for e in (await sb.observe())["elements"] if e["tag"]=="a")
                    async def shifted(ws,script):
                        data=await bind(ws,script)
                        move={"move":"","rename":"moveLink.innerText='Other'",
                              "replace":"moveLink.replaceWith(moveLink.cloneNode(true))",
                              "retarget":"moveLink.href='/other'",
                              "cover":"document.body.insertAdjacentHTML('beforeend','<div style=position:fixed;inset:0></div>')"}
                        await send(ws,"Runtime.evaluate",{"expression":"document.body.style.paddingTop='0px';"+
                            "moveLink.style.position='absolute';moveLink.style.left='250px';moveLink.style.top='220px';"+move[change]})
                        return data
                    with patch.object(sb,"_bound_input",shifted):
                        result=await sb.interact_by_index(index=idx,action="click")
                    assert result["success"]==(change=="move"),(change,result.get("error"))
                    assert (await sb.evaluate_js("clicked"))["result"]==int(change=="move"),change
                print("PASS moving link clicked once and replaced, renamed, retargeted or covered links untouched")
                await sb.evaluate_js("""document.body.innerHTML='<a id="moving" href="/test">Next</a>';
                    window.clicked=0; moving.onmousemove=()=>{moving.style.marginLeft='300px'};true""")
                idx=next(e["index"] for e in (await sb.observe())["elements"] if e["tag"]=="a")
                result=await sb.interact_by_index(index=idx,action="click")
                assert result["success"] and (await sb.evaluate_js("clicked"))["result"]==1,result.get("error")
                print("PASS link shifting on mouse movement receives exactly one click")
                for replace in (False, True):
                    await sb.evaluate_js("""document.body.innerHTML='<a id="late" href="/test">Next</a>';
                        window.clicked=0; window.stray=0;
                        document.addEventListener('mousedown',e=>{if(e.target!==late) stray++},{once:true});true""")
                    idx=next(e["index"] for e in (await sb.observe())["elements"] if e["tag"]=="a")
                    async def late_move(ws,method,params=None,**kwargs):
                        result=await send(ws,method,params,**kwargs)
                        if method=="Runtime.callFunctionOn" and "this.received=this.receipt" in params["functionDeclaration"]:
                            await send(ws,"Runtime.evaluate",{"expression":
                                "late.replaceWith(late.cloneNode(true))" if replace else "late.style.marginLeft='300px'"})
                        return result
                    with patch.object(sb,"_send_cdp",late_move):
                        result=await sb.interact_by_index(index=idx,action="click")
                    counts=(await sb.evaluate_js("[clicked,stray]"))["result"]
                    assert result["success"]== (not replace) and counts==[int(not replace),0],(replace,counts,result.get("error"))
                print("PASS movement after receipt setup cannot send a press to a stale point or substitute link")
                return
            if "--frame-result" in sys.argv:
                tab=await sb.find_or_open_site_tab(url+"/lookup",False)
                assert (await sb.claim_tab(tab["tab_id"]))["success"]
                local_panel = "--same-origin" in sys.argv
                src=url+"/status-panel" if local_panel else f"http://localhost:{server.server_port}/status-panel"
                async def js(expr):
                    return (await sb.evaluate_js(expr))["result"]
                async def show(value):
                    await js(f"window.ack=false;panel.contentWindow.postMessage({json.dumps(value)},new URL(panel.src).origin);true")
                    for _ in range(60):
                        if await js("window.ack"): return
                        await asyncio.sleep(.05)
                    raise AssertionError("panel unavailable")
                try:
                    await js(f"""window.loaded=false;window.onmessage=e=>{{
                        if(e.source===frames[0] && e.origin===new URL('{src}').origin){{
                            if(e.data==='ready') window.loaded=true;
                            if(e.data==='ack') window.ack=true;
                        }}
                    }};
                    document.body.innerHTML='<input value="PINE-47"><br><iframe id=panel width=560 title="Tracking results" src="{src}"></iframe>';true""")
                    for _ in range(60):
                        if await js("window.loaded"): break
                        await asyncio.sleep(.05)
                    assert await js("window.loaded") and await js("!!panel.contentDocument") == local_panel
                    elements=(await sb.observe())["elements"]
                    async def prepare():
                        return await bc.FramedLookup.prepare(sb,elements,"Track PINE-47 and get the receipt number.")
                    reader=await prepare()
                    assert reader and reader.baseline[1]==[],reader
                    await show("PINE-47 Receipt A321")
                    assert await reader.fresh()=="A321"
                    print("PASS fresh receipt bound to requested shipment")
                    reader=await prepare()
                    assert not await reader.fresh(timeout=1)
                    print("PASS stale receipt rejected")
                    for text in ("PINE-470 Receipt A322","PINE-47 Receipt A333 Receipt A444","PINE-47 previous receipt A777"):
                        await show(text)
                        assert not await reader.fresh(timeout=1)
                    print("PASS unrelated shipment and competing receipts rejected")
                    await show("PINE-47 Receipt A552")
                    snapshot=reader.snapshot
                    observations=[]
                    async def replace_first():
                        result=await snapshot()
                        observations.append(result[1])
                        if len(observations)==1:
                            await show("PINE-47 Receipt A553")
                        return result
                    with patch.object(reader,"snapshot",replace_first):
                        assert await reader.fresh(timeout=3)=="A553"
                    assert observations==[["A552"],["A553"],["A553"]],observations
                    print("PASS transient receipt replaced before confirmation")
                    await js("document.querySelector('input').value='MAPLE-12';true")
                    assert not await reader.fresh(timeout=1)
                    await js("document.querySelector('input').value='PINE-47';true")
                    print("PASS changed lookup field invalidates the prior request")
                    await show("Still waiting")
                    event=asyncio.Event()
                    ready=asyncio.Event()
                    async def notice():
                        result=await snapshot()
                        ready.set()
                        return result
                    with patch.object(sb,"_steer_event",event),patch.object(reader,"snapshot",notice):
                        wait=asyncio.create_task(reader.fresh())
                        await asyncio.wait_for(ready.wait(),3)
                        event.set()
                        assert not await asyncio.wait_for(wait,1)
                    assert reader.ws.close_code is not None
                    print("PASS steering interrupts a pending lookup and closes its connection")
                    await show("PINE-47 Receipt A555")
                    await js("panel.style.opacity='0';true")
                    assert not await reader.fresh(timeout=1)
                    await js("panel.style.opacity='1';panel.title='Sponsored';true")
                    assert not await prepare()
                    print("PASS invisible and unrelated panels ignored")
                    await js("panel.title='Tracking results';window.loaded=false;panel.src=panel.src;true")
                    for _ in range(60):
                        if await js("window.loaded"): break
                        await asyncio.sleep(.05)
                    await show("PINE-47 Receipt A666")
                    assert not await reader.fresh(timeout=1)
                    print("PASS replacement panel at the same address rejected")
                    await js("""const other=document.createElement('iframe');
                        other.id='duplicatePanel';other.title='Order results';
                        other.src=location.origin+'/status-panel';document.body.append(other);true""")
                    assert not await prepare()
                    await js("document.querySelector('#duplicatePanel').remove();true")
                    assert await prepare()
                    print("PASS competing result panels prevent ambiguous read-back")
                    await js("""document.body.innerHTML='<input value="PINE-47"><div role="status" id="liveResult">PINE-47 Receipt A111</div><p id="historyLine"></p>';true""")
                    fields=(await sb.observe())["elements"]
                    reader=await bc.InlineLookup.prepare(sb,fields,"Track PINE-47 and get the receipt number.")
                    assert reader and reader.baseline[1]==["A111"]
                    await js("historyLine.innerText='OAK-28 Receipt WRONG-93';true")
                    assert not await reader.fresh(timeout=.6)
                    for value in ("OAK-28 Receipt A222","PINE-47 failed confirmation A223",
                                  "PINE-47 Receipt A224 Receipt A225","PINE-47 OAK-28 Receipt A226"):
                        await js("liveResult.innerText="+json.dumps(value)+";true")
                        assert not await reader.fresh(timeout=.6),value
                    print("PASS inline history, stale receipts, failed results and other orders ignored")
                    await js("liveResult.innerText='PINE-47 Confirmation number is A227';true")
                    assert await reader.fresh(timeout=2)=="A227"
                    await js("liveResult.replaceWith(liveResult.cloneNode(true));true")
                    assert not await reader.fresh(timeout=1)
                    print("PASS inline receipt verified and replacement status node rejected")
                finally:
                    sb.release_tab_claim()
                return
            if "--frame-watch" in sys.argv:
                import websockets
                tab=await sb.find_or_open_site_tab(url+"/draft",False)
                assert (await sb.claim_tab(tab["tab_id"]))["success"]
                sibling=ThreadingHTTPServer(("127.0.0.1",0),Handler)
                threading.Thread(target=sibling.serve_forever,daemon=True).start()
                async def js(expr):
                    return (await sb.evaluate_js(expr))["result"]
                async def wait_for(expr):
                    for _ in range(60):
                        if await js(expr):
                            return
                        await asyncio.sleep(.1)
                    raise AssertionError(expr)
                missed=[]
                try:
                    for host in ("127.0.0.1","localhost"):
                        src=f"http://{host}:{sibling.server_port}/embedded-editor"
                        await js(f"""window.edits=0;window.loaded=false;
                            window.onmessage=e=>{{if(e.origin===new URL('{src}').origin && e.source===frames[0]){{
                                if(e.data==='ready') loaded=true;
                                if(e.data==='trusted') edits++;
                            }}}};
                            document.body.innerHTML='<input><iframe style="position:absolute;left:0;top:60px;border:0" src="{src}"></iframe>';true""")
                        await wait_for("loaded")
                        assert await js("document.querySelector('iframe').contentDocument===null")
                        async with bc.FormEditWatch(sb):
                            pass
                        print("PASS unchanged embedded editor",host)
                        async with websockets.connect(f"ws://127.0.0.1:{port}/devtools/page/{tab['tab_id']}") as ws:
                            tree=await sb._send_cdp(ws,"Page.getFrameTree")
                            print("child frames in main process",len(tree["frameTree"].get("childFrames",[])))
                            try:
                                async with bc.FormEditWatch(sb):
                                    for event in ("mousePressed","mouseReleased"):
                                        await sb._send_cdp(ws,"Input.dispatchMouseEvent",{"type":event,
                                            "x":40,"y":80,"button":"left","clickCount":1})
                                    await sb._send_cdp(ws,"Input.insertText",{"text":"test"})
                                    await wait_for("edits===1")
                            except bc.FormChanged:
                                assert await js("edits===1")
                                print("PASS trusted edit in embedded editor",host)
                            else:
                                missed.append(host)
                    assert not missed,missed
                    sb.release_tab_claim()
                    from app.services.llm import llm_service
                    await js("""document.querySelector('input').remove();window.clicks=0;
                        document.body.insertAdjacentHTML('afterbegin','<button onclick="clicks++">Preview</button>');
                        true""")
                    observed=await sb.observe()
                    assert observed["has_frames"] and all(e["tag"]!="input" for e in observed["elements"])
                    for edit in (True,False):
                        prompted=[]
                        async def decide(**kwargs):
                            if prompted:
                                return {"content":json.dumps({"action":"finish","answer":"Preview opened."})}
                            prompted.append(True)
                            button=next(e["index"] for e in sb.indexed_elements if e["tag"]=="button")
                            if edit:
                                async with websockets.connect(f"ws://127.0.0.1:{port}/devtools/page/{tab['tab_id']}") as ws:
                                    for event in ("mousePressed","mouseReleased"):
                                        await sb._send_cdp(ws,"Input.dispatchMouseEvent",{"type":event,
                                            "x":40,"y":80,"button":"left","clickCount":1})
                                    await sb._send_cdp(ws,"Input.insertText",{"text":"extra"})
                                    await wait_for("edits===2")
                            return {"content":json.dumps({"action":"click","index":button})}
                        with patch.object(sb,"browser_mode","user_chrome"),patch.object(llm_service,"chat_completion",decide):
                            result=await sb.run_browser_mission("Click Preview.",start_url="current",max_steps=3)
                        assert prompted and await js("edits===2"),(prompted,result.get("status"),result.get("final_answer"),await js("[edits,clicks]"))
                        if edit:
                            assert result["verdict"]["reason"]=="form_changed" and await js("clicks===0"),result.get("status")
                            print("PASS embedded-only editor blocks stale mission click")
                        else:
                            assert await js("clicks===1"),result.get("status")
                            print("PASS embedded-only editor allows fresh mission click")
                finally:
                    sb.release_tab_claim()
                    sibling.shutdown()
                    sibling.server_close()
                return
            if "--silent-failure" in sys.argv or "--silent-control" in sys.argv:
                from app.services.llm import llm_service
                await sb.find_or_open_site_tab(url+"/draft",False)
                failures=[]
                cases=("conflict","rejected","offline") if "--silent-failure" in sys.argv else ("silent","confirmed")
                for case in cases:
                    await sb.evaluate_js("""document.body.innerHTML='<h2>Draft</h2><button>Save draft</button><output></output>';
                        document.querySelector('button').onclick=async()=>{
                            const r=await fetch('/silent-save/"""+case+"""',{method:'POST',body:'Harbor'});
                            if (r.status===200 && (await r.json()).ok===true)
                                document.querySelector('output').textContent='Draft saved';
                        };true""")
                    plans=iter(("save","finish"))
                    async def choose(**kwargs):
                        if next(plans,"finish")=="finish":
                            return {"content":json.dumps({"action":"finish","answer":"Draft saved."})}
                        idx=next(e["index"] for e in sb.indexed_elements if e["tag"]=="button")
                        return {"content":json.dumps({"action":"click","index":idx})}
                    start=len(saved_forms)
                    with patch.object(llm_service,"chat_completion",choose):
                        result=await sb.run_browser_mission("Save my draft.",start_url="current",max_steps=3)
                    answer=result.get("final_answer","")
                    detail={"conflict":"HTTP 409","rejected":"server-reported write failure","offline":"HTTP 503",
                            "silent":"could not verify","confirmed":"saved"}[case]
                    writes=saved_forms[start:]
                    issue={"conflict":"conflict","offline":"http_error","rejected":"write_rejected","silent":"uncertain"}.get(case)
                    import time
                    latency=time.monotonic()-writes[0][2] if writes else -1
                    ok=(len(writes)==1 and writes[0][:2]==(case,b"Harbor") and detail.lower() in answer.lower() and result.get("write_issue")==issue
                        and (case not in ("conflict","rejected","offline") or latency<10)
                        and "private-test-detail" not in str(result) and "page showed confirmation" not in answer.lower()
                        and result["status"]==("completed" if case=="confirmed" else "needs_input"))
                    print("PASS" if ok else "FAIL","silent save",case,len(writes),"response-to-finish",round(latency,2),result["status"],result.get("write_issue"),answer[:220])
                    if not ok:
                        failures.append(case)
                assert not failures, failures
                return
            if "--choice-post" in sys.argv:
                from app.services.llm import llm_service
                await sb.find_or_open_site_tab(url+"/draft",False)
                failures=[]
                with patch.object(sb,"browser_mode","user_chrome"):
                    for case in ("option","value","check","stable"):
                        change={"option":"route.selectedIndex=0","value":"route.selectedOptions[0].value='east'",
                                "check":"rush.checked=false","stable":""}[case]
                        await sb.evaluate_js("""document.body.innerHTML='<form method="post" action="/save-record">'
                            +'<label>Route<select id=route name=route><option value=east>East</option><option value=west>West</option></select></label>'
                            +'<label>Rush<input type=checkbox id=rush name=rush></label>'
                            +'<label>Project<input id=project name=project></label><button>Save draft</button></form>';
                            project.oninput=()=>{"""+change+"};true")
                        calls=[]
                        async def choose(**kwargs):
                            calls.append(1)
                            if len(calls)>1:
                                return {"content":json.dumps({"action":"finish","answer":"Check the draft."})}
                            ids={("route" if e["tag"]=="select" else "save" if e["tag"]=="button" else
                                  "rush" if e.get("type")=="checkbox" else "project"):e["index"]
                                 for e in sb.indexed_elements if e.get("tag") in ("button","select","input")}
                            return {"content":json.dumps({"action":"select","index":ids["route"],"text":"West",
                                  "then":[{"action":"check","index":ids["rush"]},
                                          {"action":"type","index":ids["project"],"text":"Harbor"},
                                          {"action":"click","index":ids["save"]}]})}
                        start=len(saved_forms)
                        with patch.object(llm_service,"chat_completion",choose):
                            result=await sb.run_browser_mission("Choose West for Route, check Rush, set Project to Harbor and save the draft.",
                                start_url="current",max_steps=6,allow_submit=True)
                        await asyncio.sleep(.3)
                        posted=saved_forms[start:]
                        state=(await sb.evaluate_js("[project.value,route.value,rush.checked]"))["result"]
                        ok=state==["Harbor","east" if case in ("option","value") else "west",case!="check"] and posted==(
                            [{"project":["Harbor"],"route":["west"],"rush":["on"]}] if case=="stable" else [])
                        print("PASS" if ok else "FAIL","choice POST",case,state,posted,result.get("status"),result.get("chained_steps"),str(result.get("final_answer"))[:100])
                        if not ok:
                            failures.append(case)
                assert not failures, failures
                return
            if "--chain-post" in sys.argv:
                from app.services.llm import llm_service
                await sb.find_or_open_site_tab(url+"/draft",False)
                failures=[]
                mode="sandbox" if "--sandbox-chain" in sys.argv else "user_chrome"
                with patch.object(sb,"browser_mode",mode):
                    for case in ("middle","spacing","stable"):
                        text="Project " + "a"*115 + " one  two " + "b"*80
                        change={"middle":"notes.value=notes.value.replace('one','six')",
                                "spacing":"notes.value=notes.value.replace('  ',' ')",
                                "stable":""}[case]
                        await sb.evaluate_js("""document.body.innerHTML='<form method="post" action="/save-record">'
                            +'<label>Notes<textarea name=notes id=notes></textarea></label>'
                            +'<label>Project<input id=project name=project></label><button>Save draft</button></form>';
                            project.oninput=()=>{"""+change+"};true")
                        calls=[]
                        async def choose(**kwargs):
                            calls.append(1)
                            if len(calls)>1:
                                return {"content":json.dumps({"action":"finish","answer":"Check the draft."})}
                            ids={e["tag"]:e["index"] for e in sb.indexed_elements}
                            return {"content":json.dumps({"action":"type","index":ids["textarea"],"text":text,
                                  "then":[{"action":"type","index":ids["input"],"text":"Harbor"},
                                          {"action":"click","index":ids["button"]}]})}
                        start=len(saved_forms)
                        with patch.object(llm_service,"chat_completion",choose):
                            result=await sb.run_browser_mission(f'Set Notes to "{text}", set the project to Harbor and save the draft.',
                                start_url="current",max_steps=4,allow_submit=True)
                        await asyncio.sleep(.3)
                        posted=saved_forms[start:]
                        state=(await sb.evaluate_js("[project.value,notes.value]"))["result"]
                        ok=state[0]=="Harbor" and (state[1]==text)==(case=="stable") and posted==(
                            [{"project":["Harbor"],"notes":[text]}] if case=="stable" else [])
                        print("PASS" if ok else "FAIL","chain POST",mode,case,"writes",len(posted),"steps",
                              result.get("chained_steps"),"status",result.get("status"),"calls",len(calls))
                        if not ok:
                            failures.append((case,state[0],len(state[1]),str(result.get("final_answer"))[:120]))
                assert not failures, failures
                return
            framed = "--frame-chain" in sys.argv
            if framed or "--chain-watch" in sys.argv:
                import websockets
                from app.services.llm import llm_service
                await sb.find_or_open_site_tab(url+"/draft",False)
                landing=sb._mission_step_landing
                async def js(expr):
                    return (await sb.evaluate_js(expr))["result"]
                with patch.object(sb,"browser_mode","user_chrome"):
                    for manual in (("cancel",True,False) if framed else (True,False)):
                        await js("""document.body.innerHTML='<label>Project<input id=project></label>'
                            +'<label>Notes<input id=notes></label><button id=preview>Preview</button><output></output>';
                            window.previews=0;window.edits=0;notes.oninput=e=>edits+=Number(e.isTrusted);
                            preview.onclick=()=>{previews++;document.querySelector('output').textContent='Preview ready'};true""")
                        if framed:
                            editor=f"http://localhost:{server.server_port}/embedded-editor"
                            await js(f"""window.ready=false;
                                window.onmessage=e=>{{
                                    if(e.origin!==new URL('{editor}').origin || e.source!==frames[0]) return;
                                    if(e.data==='ready') window.ready=true;
                                    if(e.data==='trusted') edits++;
                                }};
                                document.body.insertAdjacentHTML('beforeend',
                                    '<iframe style="position:absolute;left:0;top:60px;border:0" src="{editor}"></iframe>');
                                true""")
                            for _ in range(60):
                                if await js("window.ready"): break
                                await asyncio.sleep(.1)
                            assert await js("window.ready && document.querySelector('iframe').contentDocument===null")
                        planned=[]
                        watches=[]
                        original_start=bc.FormEditWatch.start
                        async def track(watch):
                            started=await original_start(watch)
                            if started:
                                watches.append(watch)
                            return started
                        async def choose(**kwargs):
                            if planned:
                                return {"content":json.dumps({"action":"finish","answer":"Preview ready."})}
                            planned.append(True)
                            field=next(e["index"] for e in sb.indexed_elements if e.get("tag")=="input")
                            button=next(e["index"] for e in sb.indexed_elements if e.get("tag")=="button")
                            return {"content":json.dumps({"action":"type","index":field,"text":"Harbor",
                                                          "then":[{"action":"click","index":button}]})}
                        async def between(action,*args,**kwargs):
                            if action=="type" and manual=="cancel":
                                assert len(watches)==2 and watches[-1].ws.close_code is None
                                asyncio.current_task().cancel()
                                await asyncio.sleep(0)
                            result=await landing(action,*args,**kwargs)
                            if action=="type" and manual:
                                async with websockets.connect(f"ws://127.0.0.1:{port}/devtools/page/{sb.active_tab_id}") as ws:
                                    if framed:
                                        for event in ("mousePressed","mouseReleased"):
                                            await sb._send_cdp(ws,"Input.dispatchMouseEvent",{"type":event,
                                                "x":40,"y":80,"button":"left","clickCount":1})
                                    else:
                                        await sb._send_cdp(ws,"Runtime.evaluate",{"expression":"notes.focus()"})
                                    await sb._send_cdp(ws,"Input.insertText",{"text":"manual note"})
                                for _ in range(40):
                                    if await js("edits===1"): break
                                    await asyncio.sleep(.05)
                                assert await js("edits===1")
                            return result
                        with (patch.object(llm_service,"chat_completion",choose),
                              patch.object(sb,"_mission_step_landing",between),
                              patch.object(bc.FormEditWatch,"start",track)):
                            task=asyncio.create_task(sb.run_browser_mission(
                                "Name the project Harbor and click Preview.",start_url="current",max_steps=4))
                            try:
                                result=await task
                            except asyncio.CancelledError:
                                if manual!="cancel":
                                    raise
                                assert task.cancelled() and len(watches)==2
                                assert all(w.ws.close_code is not None for w in watches)
                                assert not sb.claimed_tab_id and await js("previews===0")
                                print("PASS cancellation closed both observers and released the tab without a click")
                                continue
                            assert manual!="cancel" and all(w.ws.close_code is not None for w in watches)
                        state=await js("[project.value,notes.value,edits,previews]")
                        verdict=result.get("verdict",{}).get("reason")
                        print("chain",manual,state,verdict,result.get("chained_steps"),result.get("final_answer","")[:130])
                        if manual:
                            assert state==["Harbor","" if framed else "manual note",1,0] and verdict=="form_changed"
                            assert result["status"]=="incomplete" and result.get("chained_steps",0)==0
                        else:
                            assert state==["Harbor","",0,1] and result.get("chained_steps")==1
                        print("PASS queued preview", "blocked after edit" if manual else "ran once without edit")
                return
            if "--form-watch" in sys.argv:
                import websockets
                other=await sb.find_or_open_site_tab(url+"/notes",False)
                form=await sb.find_or_open_site_tab(url+"/draft",False)
                assert form["tab_id"]!=other["tab_id"]
                assert (await sb.claim_tab(form["tab_id"]))["success"]
                async def change(tab,focus):
                    async with websockets.connect(f"ws://127.0.0.1:{port}/devtools/page/{tab}") as ws:
                        await sb._send_cdp(ws,"Runtime.evaluate",{"expression":focus})
                        await sb._send_cdp(ws,"Input.insertText",{"text":"user edit"})
                        result=await sb._send_cdp(ws,"Runtime.evaluate",{"expression":
                            "document.activeElement.value || document.activeElement.innerText || document.activeElement.contentDocument?.activeElement.value"})
                        assert "user edit" in str(result),result
                try:
                    async with bc.FormEditWatch(sb):
                        await change(other["tab_id"],"item.focus()")
                        await sb.evaluate_js("item.dispatchEvent(new Event('input',{bubbles:true}))")
                    print("PASS typing in another tab and synthetic events do not interrupt this form")
                    for label,focus in (("input","item.focus()"),
                                        ("rich text","document.body.innerHTML='<div contenteditable=true id=rich></div>';rich.focus()"),
                                        ("frame","document.body.innerHTML='<iframe></iframe>';const doc=frames[0].document;doc.body.innerHTML='<input>';doc.querySelector('input').focus()")):
                        if label=="frame":
                            await sb.evaluate_js(focus)
                            focus="frames[0].document.querySelector('input').focus()"
                        try:
                            async with bc.FormEditWatch(sb):
                                await change(form["tab_id"],focus)
                        except bc.FormChanged:
                            print("PASS trusted edit detected in",label)
                        else:
                            raise AssertionError(label)
                    async with bc.FormEditWatch(sb):
                        pass
                    print("PASS previous form edits do not affect the next observation")
                    await sb.evaluate_js("""document.body.innerHTML='<div id=host></div>';
                        document.getElementById('host').attachShadow({mode:'open'}).innerHTML='<iframe></iframe>';
                        document.getElementById('host').shadowRoot.firstElementChild.contentDocument.body.innerHTML='<input>'""")
                    for action in ("edit","replace"):
                        try:
                            async with bc.FormEditWatch(sb):
                                if action=="replace":
                                    await sb.evaluate_js("document.getElementById('host').shadowRoot.innerHTML='<iframe></iframe>'")
                                else:
                                    async with websockets.connect(f"ws://127.0.0.1:{port}/devtools/page/{form['tab_id']}") as ws:
                                        await sb._send_cdp(ws,"Runtime.evaluate",{"expression":"document.getElementById('host').shadowRoot.firstElementChild.contentDocument.querySelector('input').focus()"})
                                        await sb._send_cdp(ws,"Input.insertText",{"text":"nested"})
                                        value=await sb._send_cdp(ws,"Runtime.evaluate",{"expression":"document.getElementById('host').shadowRoot.firstElementChild.contentDocument.querySelector('input').value"})
                                        assert value["result"].get("value")=="nested",value
                        except bc.FormChanged:
                            print("PASS shadow frame",action)
                        else:
                            raise AssertionError(action)
                finally:
                    sb.release_tab_claim()
                return
            if "--quill" in sys.argv:
                # Set XOD_TEST_QUILL_JS to quill@2.0.3/dist/quill.js from npm.
                import hashlib
                source=Path(os.environ["XOD_TEST_QUILL_JS"]).read_bytes()
                assert hashlib.sha256(source).hexdigest()=="f6157c72ac9b3f51cdead426335688a027b12405d9d6a4daadd38a676b2d7ff2"
                task=await sb.find_or_open_site_tab(url+"/work",False)
                await sb.find_or_open_site_tab(url+"/typing",False)
                token=bc.background.set("Edit formatted note")
                assert (await sb.claim_tab(task["tab_id"]))["success"]
                async def js(expr):
                    return (await sb.evaluate_js(expr))["result"]
                try:
                    assert await js(source.decode()+"\n;Quill.version")=="2.0.3"
                    for mode in ("index","selector"):
                        for clear in (False,True):
                            assert await js("""document.body.innerHTML='<div id=compose></div>';
                                window.editor=new Quill('#compose',{modules:{toolbar:false}});
                                editor.setContents([{insert:'See ',attributes:{bold:true}},
                                    {insert:'schedule',attributes:{link:'https://example.org/'}},
                                    {insert:' today\\n'}]);
                                window.events=[];
                                for (const kind of ["beforeinput","input"])
                                    editor.root.addEventListener(kind,e=>events.push([kind,e.isTrusted,e.defaultPrevented]));
                                window.updates=[];
                                editor.on('text-change',(delta,prior,source)=>updates.push(source));
                                document.visibilityState==='hidden'""")
                            before=await js("editor.getContents().ops")
                            addition="Approved" if clear else " at noon"
                            if mode=="index":
                                await sb.observe()
                                index=await js("editor.root.getAttribute('data-xod-idx')")
                                assert index
                                result=await sb.interact_by_index(index=index,action="type",text=addition,clear_first=clear)
                            else:
                                result=await sb.type_text(".ql-editor",addition,clear_first=clear)
                            await asyncio.sleep(.25)
                            after,updates=await js("[editor.getContents().ops,updates]")
                            # Quill replaces a selection with a delete and an insert,
                            # inheriting the first character's style from the original.
                            expected=([{"attributes":{"bold":True},"insert":"Approved"},{"insert":"\n"}]
                                      if clear else before[:-1]+[{"insert":" today at noon\n"}])
                            assert after==expected,(mode,clear,after,result.get("error"))
                            events=await js("events")
                            assert sum(e[:2]==["beforeinput",True] for e in events)==1,events
                            assert result["success"] and updates==["user"]*(2 if clear else 1),(mode,clear,updates,result.get("error"))
                            print("PASS Quill",mode,"replace" if clear else "append preserves bold and link",updates)
                            if not clear and mode=="index":
                                await sb.observe()
                                index=await js("editor.root.getAttribute('data-xod-idx')")
                                await js("editor.formatText(4,8,'link','https://example.org/changed');true")
                                changed=await js("editor.getContents().ops")
                                assert changed!=after
                                result=await sb.interact_by_index(index=index,action="type",text="Other")
                                assert not result["success"] and result.get("retryable") is False
                                assert await js("editor.getContents().ops")==changed
                                print("PASS changed link with identical visible text blocks stale edit")
                    failures=[]
                    for mode in ("index","selector"):
                        for case in ("paragraphs","empty","link","styled-link","trailing","windows","lost-line"):
                            text="Hi Zo\u00eb,\n\nSent from Tokyo \u6771\u4eac \U0001f4e6\nThanks"
                            if case=="windows":
                                text=text.replace("\n","\r\n")
                            if case=="trailing":
                                text+="\n"
                            clear=case not in ("link","styled-link")
                            if not clear:
                                text=" tomorrow\nThanks"
                            setup={"empty":"editor.setText('')","link":"editor.setContents([{insert:'Open '},{insert:'report',attributes:{link:'https://example.org/'}}])"}.get(case if clear else "link","editor.setText('Old draft')")
                            await js("document.body.innerHTML='<div id=compose></div>';window.editor=new Quill('#compose',{modules:{toolbar:false}});"+setup+
                                     ";window.keys=[];editor.root.onkeydown=e=>keys.push(e.key);true")
                            if case=="styled-link":
                                await js("editor.root.style.whiteSpace='pre-wrap';true")
                            if case=="lost-line":
                                # Inject a page edit after readback without relying on throttled background timers.
                                check_input=sb._check_input
                                async def drop_line(ws,ref,action,*args,**kwargs):
                                    value=await check_input(ws,ref,action,*args,**kwargs)
                                    if action=="read":
                                        await sb._send_cdp(ws,"Runtime.evaluate",{"expression":
                                            r"editor.setText(editor.getText().replace('\n\n','\n'));true"})
                                    return value
                            from contextlib import nullcontext
                            with patch.object(sb,"_check_input",drop_line) if case=="lost-line" else nullcontext():
                                if mode=="index":
                                    await sb.observe()
                                    index=await js("editor.root.getAttribute('data-xod-idx')")
                                    result=await sb.interact_by_index(index=index,action="type",text=text,clear_first=clear)
                                else:
                                    result=await sb.type_text(".ql-editor",text,clear_first=clear)
                            await asyncio.sleep(.25)
                            actual,ops,keys,visible=await js("[editor.getText(),editor.getContents().ops,keys,editor.root.innerText]")
                            expected=("" if clear else "Open report")+text.replace("\r\n","\n")+"\n"
                            linked=[op["insert"] for op in ops if op.get("attributes",{}).get("link")]
                            assert await js("editor.root.getAnimations().length===0 && getComputedStyle(editor.root).whiteSpace")==("pre-wrap" if case=="styled-link" else "normal")
                            if case=="lost-line":
                                assert actual==expected.replace("\n\n","\n") and not keys, (case,ascii(actual))
                                assert not result["success"] and result.get("retryable") is False, result
                                print("PASS draft",mode,"dropped blank line rejected")
                                continue
                            if actual!=expected or keys or not result["success"] or linked!=([] if clear else ["report"]):
                                failures.append((mode,case))
                                print("FAIL draft",mode,case,ascii(actual),ascii(visible),keys,linked,result.get("error"))
                            else:
                                print("PASS draft",mode,case)
                    from app.services import browser_run as br
                    for method in ("step","batch"):
                        await js("""document.body.innerHTML='<input id=title><div id=compose></div>';
                            window.editor=new Quill('#compose',{modules:{toolbar:false}});
                            editor.setText("Old draft");true""")
                        await sb.observe()
                        idx=await js("editor.root.getAttribute('data-xod-idx')")
                        body="First paragraph\r\n\r\nFinal paragraph"
                        expected=body.replace("\r\n","\n")
                        field={"selector":".ql-editor","value":body}
                        if method=="batch":
                            result=await sb.fill_form([field,{"selector":"#title","value":"Weekly report"}])
                        else:
                            result=await sb.interact_by_index(index=idx,action="type",text=body,clear_first=True)
                        await sb.observe()
                        idx=await js("editor.root.getAttribute('data-xod-idx')")
                        async def verify_body():
                            expect={"value_equals":field}
                            return [bool(await sb._field_state(idx,expected=body)),
                                    (await br.check_expect(sb,expect,{}))[0],
                                    await js(br._receipt_expression(expect))]
                        checks=await verify_body()
                        stored=await js("editor.getText()")
                        if not result["success"] or stored!=expected+"\n" or not all(checks):
                            print("FAIL workflow",method,result["success"],ascii(stored),checks,result.get("error"))
                            failures.append(method)
                        else:
                            print("PASS workflow",method,"field, expectation and receipt")
                        await js("editor.deleteText(15,1);true")
                        assert not any(await verify_body())
                        print("PASS workflow",method,"rejects missing blank line")
                    assert not failures, failures
                    for method in ("index","selector"):
                        await js("document.body.innerHTML='<textarea id=memo></textarea><input id=single>';true")
                        for selector in ("#memo","#single"):
                            await sb.observe()
                            idx=await js(f"document.querySelector('{selector}').getAttribute('data-xod-idx')")
                            if method=="index":
                                result=await sb.interact_by_index(index=idx,action="type",text=body,clear_first=True)
                            else:
                                result=await sb.type_text(selector,body,clear_first=True)
                            assert result["success"]==(selector=="#memo"),(method,selector,result)
                            if selector=="#memo":
                                assert await js("document.querySelector('#memo').value")==expected
                                assert await sb._field_state(idx,expected=body)
                        print("PASS Windows newlines",method,"textarea retained, single-line truncation rejected")
                    for case in ("save","premature","reset"):
                        await js("""document.body.innerHTML='<form><input id=title><div id=compose></div><button id=save type=button>Save</button></form><textarea id=copy></textarea>';
                            window.editor=new Quill('#compose',{modules:{toolbar:false}});
                            editor.setText('Old draft');window.writes=[];
                            document.querySelector('#save').onclick=()=>{
                                const saved=editor.getText().slice(0,-1);
                                writes.push([document.querySelector('#title').value,saved]);
                                document.querySelector('#copy').value=saved;
                            };true""")
                        if case=="reset":
                            await js("document.querySelector('#title').oninput=()=>editor.deleteText(15,1);true")
                        await sb.observe()
                        record=await br._run_step(sb,{"action":"fill","fields":[field,{"selector":"#title","value":"Weekly report"}],
                            "submit_index":"#save","expect":{"value_equals":{
                                "selector":".ql-editor" if case=="premature" else "#copy","value":body}}},{},2)
                        writes=await js("writes")
                        assert writes==([["Weekly report",expected]] if case=="save" else []),(case,writes,record)
                        assert (record["status"]=="landed")==(case=="save"),(case,record)
                        print("PASS rich form",case,"writes",len(writes),record["status"])
                finally:
                    sb.release_tab_claim()
                    bc.background.reset(token)
                return
            if "--rich-race" in sys.argv:
                await sb.find_or_open_site_tab(url+"/work",False)
                await sb.find_or_open_site_tab(url+"/typing",False)
                pages=(await sb.manage_tabs("list"))["tabs"]
                task=next(p for p in pages if p["url"]==url+"/work")
                token=bc.background.set("Edit background draft")
                assert (await sb.claim_tab(task["id"]))["success"]
                async def js(expr):
                    return (await sb.evaluate_js(expr))["result"]
                send=sb._send_cdp
                try:
                    for case,change in (
                        ("redirect","trap.focus()"),
                        ("iframe","frame.contentDocument.querySelector('input').focus()"),
                        ("nested handler","editor.onbeforeinput=e=>{trap.focus();e.stopPropagation()}"),
                        ("cancel","editor.onbeforeinput=e=>e.preventDefault()"),
                        ("partial","editor.onbeforeinput=e=>{e.preventDefault();editor.innerText='New but wrong'}"),
                        ("selection","getSelection().collapse(editor.firstChild,2)"),
                        ("record","document.querySelector('h2').innerText='Other'"),
                        ("user","editor.firstChild.data='My work'"),
                        ("handler","editor.onbeforeinput=()=>trap.focus()"),
                        ("replace",""),("append","")):
                        assert await js("""document.body.innerHTML='<h2>Draft A</h2><div contenteditable id=editor>Original</div><input id=trap><iframe id=frame></iframe>';
                            frame.contentDocument.body.innerHTML='<input>';
                            window.inputs=[];window.keys=[];
                            document.oninput=e=>inputs.push(e.target.id);
                            document.onkeydown=e=>keys.push(e.target.id);
                            document.visibilityState==='hidden'""")
                        async def intercept(ws,method,params=None,**kwargs):
                            if method=="Input.insertText" and change:
                                await send(ws,"Runtime.evaluate",{"expression":change+";true"})
                            return await send(ws,method,params,**kwargs)
                        stable=case in ("replace","append")
                        with patch.object(sb,"_send_cdp",intercept):
                            result=await sb.type_text("#editor","New",clear_first=case!="append",press_enter=not stable)
                        state=await js("[editor.innerText,trap.value,inputs,keys]")
                        assert await js("frame.contentDocument.querySelector('input').value")=="" ,case
                        expected={"replace":"New","append":"OriginalNew","user":"My work","partial":"New but wrong"}.get(case,"Original")
                        assert state==[expected,"",["editor"] if stable else [],[]],(case,state)
                        assert result["success"]==stable and (stable or result.get("retryable") is False),(case,result.get("error"))
                        print("PASS background rich text",case)
                finally:
                    sb.release_tab_claim()
                    bc.background.reset(token)
                return
            if "--concurrent-editor" in sys.argv:
                import websockets
                import win32gui, win32con
                sb.headless=True
                task=await sb.find_or_open_site_tab(url+"/work",False)
                front=await sb.find_or_open_site_tab(url+"/typing",False)
                assert task["tab_id"]!=front["tab_id"]
                async def js(expr):
                    return (await sb.evaluate_js(expr))["result"]
                await js("""item.focus();item.value='';window.losses=0;
                    window.addEventListener('blur',()=>losses++);
                    document.addEventListener('visibilitychange',()=>losses++);true""")
                front_ws=await sb._get_active_tab_ws_url()
                assert (await sb.claim_tab(task["tab_id"]))["success"]
                assert await js("document.visibilityState")=="hidden"
                token=bc.background.set("Work without taking focus")
                original=win32gui.GetForegroundWindow()
                editor=win32gui.CreateWindowEx(0x08000080,"EDIT","",win32con.WS_POPUP,
                                                0,0,120,30,0,0,0,None)
                done=asyncio.Event()
                typed=[]
                async def concurrent():
                    async with websockets.connect(front_ws) as ws:
                        while not done.is_set():
                            assert win32gui.GetForegroundWindow()==original,"Windows foreground changed"
                            char=str(len(typed)%10)
                            await sb._send_cdp(ws,"Input.insertText",{"text":char})
                            typed.append(char)
                            win32gui.SetWindowText(editor,"".join(typed))
                            await asyncio.sleep(.04)
                writer=asyncio.create_task(concurrent())
                try:
                    for method in ("selector","index"):
                        cases=("focus","input","change","stable")
                        if method=="selector":
                            cases+=("microtask","stable_enter")
                        for event in cases:
                            await js("""document.body.innerHTML='<h2>Order A</h2><input id=item>';
                                window.seen=[];
                                for(const name of ['focus','input','change','keydown']){
                                    item.addEventListener(name,()=>{
                                        seen.push([name,document.querySelector('h2').innerText]);
                                        if(name==="""+json.dumps(event)+""")document.querySelector('h2').innerText='Order B';
                                    });
                                }
                                true""")
                            if event=="microtask":
                                assert await js("item.oninput=()=>queueMicrotask(()=>document.querySelector('h2').innerText='Order B');true")
                            if method=="selector":
                                result=await sb.type_text("#item","Draft",press_enter=event!="stable")
                            else:
                                idx=(await sb.observe())["elements"][0]["index"]
                                result=await sb.interact_by_index(index=idx,action="type",text="Draft")
                            actual=await js("[item.value,seen]")
                            expected=["focus","input","change"]
                            if event in expected:
                                expected=expected[:expected.index(event)+1]
                            elif event=="stable_enter":
                                expected.append("keydown")
                            assert actual==["" if event=="focus" else "Draft",[[e,"Order A"] for e in expected]],(method,event,actual)
                            assert result["success"]==event.startswith("stable"),(method,event,result.get("error"))
                            if not event.startswith("stable"):
                                assert result.get("retryable") is False
                            print("PASS concurrent editing",method,event)
                finally:
                    done.set()
                    try:
                        await writer
                        assert typed and win32gui.GetWindowText(editor)=="".join(typed)
                    finally:
                        win32gui.DestroyWindow(editor)
                        sb.release_tab_claim()
                        bc.background.reset(token)
                async with websockets.connect(front_ws) as ws:
                    check=await sb._send_cdp(ws,"Runtime.evaluate",{"expression":
                        "[document.visibilityState,document.activeElement.id,item.value,losses]","returnByValue":True})
                assert check["result"]["value"]==["visible","item","".join(typed),0]
                print("PASS Chrome and Win32 drafts identical",len(typed),"characters, zero focus losses")
                return
            if "--background-confirmation" in sys.argv:
                import websockets
                async def js(expr):
                    return (await sb.evaluate_js(expr))["result"]
                original=await sb.find_or_open_site_tab(url+"/article",False)
                tab=original["tab_id"]
                assert (await sb.claim_tab(tab))["success"]
                assert await js("""document.body.innerHTML='<h2>Order 57</h2><input value=Draft>'
                    +'<output id=out>Processing</output>';true""")
                stamp=await bc.form_stamp(sb,sb.active_port(),tab,sb.current_url,bind_document=True,record=True)
                probe=bc.LateSave(sb,stamp)
                assert await probe.sample(start=True)
                sb.release_tab_claim()
                front=await sb.find_or_open_site_tab(url+"/notes",False)
                assert front["tab_id"]!=tab
                assert (await sb.manage_tabs("switch",target_id=front["tab_id"]))["success"]
                assert await js("""document.body.innerHTML='<textarea id=note>Personal draft</textarea>'
                    +'<output>Save failed</output>';note.focus();note.setSelectionRange(2,7);true""")
                state="[document.visibilityState,document.activeElement.id,note.value,note.selectionStart,note.selectionEnd]"
                expected=["visible","note","Personal draft",2,7]
                assert await js(state)==expected
                async with websockets.connect(f"ws://127.0.0.1:{sb.active_port()}/devtools/page/{tab}") as ws:
                    async def original_js(expr):
                        return (await sb._send_cdp(ws,"Runtime.evaluate",{"expression":expr,"returnByValue":True}))["result"]["value"]
                    assert await original_js("out.innerText='Changes saved';document.visibilityState")=="hidden"
                    before=sb._page_binding(),sb.current_url
                    result=await probe.sample()
                    assert result=="saved",(result,before,sb._page_binding())
                    assert before==(sb._page_binding(),sb.current_url)
                    assert await js(state)==expected
                    assert await original_js("document.visibilityState")=="hidden"
                    print("PASS background confirmation preserves foreground tab, draft, focus and selection")
                    assert await original_js("history.replaceState(null,'','/other');true")
                    assert not await probe.sample()
                    print("PASS changed background URL cannot confirm the original save")
                return
            if "--save-watch" in sys.argv:
                from app.services.browser_choice import SaveResultWatch
                page=await sb.find_or_open_site_tab(url+"/article",False)
                assert (await sb.claim_tab(page["tab_id"]))["success"]
                try:
                    for replace in (False,True):
                        await sb.evaluate_js("document.body.innerHTML='<output>Receipt OLD-77</output><div hidden role=status></div>';true")
                        watcher=SaveResultWatch(sb)
                        assert await watcher.check(start=True)
                        await sb.evaluate_js("document.querySelector('output').innerText='Receipt NEW-33';true")
                        await sb.evaluate_js("document.querySelector('div').innerText='Receipt HIDDEN-2';true")
                        if replace:
                            await sb.evaluate_js("document.querySelector('output').innerText='Receipt NEW-44';true")
                        assert await watcher.check() == (not replace)
                        assert not await watcher.check()
                    print("PASS receipt watcher distinguishes replacements from past and hidden status and removes itself")
                    watcher=SaveResultWatch(sb)
                    assert await watcher.check(start=True)
                    await sb.evaluate_js("location.reload();true")
                    await asyncio.sleep(.4)
                    assert not await watcher.check()
                    print("PASS document replacement invalidates save watcher")
                    for case,change,expected in (
                        ("confirmed","", "saved"),
                        ("failed","out.innerText='Save failed'", "failed"),
                        ("input","note.dispatchEvent(new Event('input',{bubbles:true}))",None),
                        ("reused","labelNode.innerText='Other';labelNode.innerText='Original'",None),
                        ("changed field","note.value='Other'",None),
                        ("replacement","out.replaceWith(out.cloneNode(true))",None),
                        ("conflict","document.body.insertAdjacentHTML('beforeend','<p role=alert>Sync failed</p>')",None),
                        ("reload","location.reload()",None)):
                        await sb.evaluate_js("""document.body.innerHTML='<h2 id=labelNode>Original</h2>'
                            +'<input id=note value=Draft><output id=out>Processing</output>';true""")
                        stamp=await bc.form_stamp(sb,sb.active_port(),sb.active_tab_id,sb.current_url,
                                                  bind_document=True,record=True)
                        probe=bc.LateSave(sb,stamp)
                        assert await probe.sample(start=True),case
                        await sb.evaluate_js("out.innerText='Changes saved';"+change+";true")
                        if case=="reload":
                            await asyncio.sleep(.5)
                        actual=await probe.sample()
                        assert actual==expected,(case,actual)
                        print("PASS delayed result",case)
                finally:
                    sb.release_tab_claim()
                return

            if "--passages" in sys.argv:
                from app.services.browser_labels import passage
                from app.services.llm import llm_service
                page=await sb.find_or_open_site_tab(url+"/article",False)
                assert (await sb.claim_tab(page["tab_id"]))["success"]
                try:
                    markup="""<main><p>Returns are accepted for <strong>30 days</strong>.</p>
                        <p>Returns are accepted for 30 days, except on clearance items.</p>
                        <p aria-hidden="true">private notice</p><div style="opacity:0">private offer</div>
                        <textarea>private note</textarea><input value="private value">
                        <p contenteditable>private message</p><p hidden>private copy</p><p inert>private draft</p></main>"""
                    await sb.evaluate_js("document.body.innerHTML="+json.dumps(markup))
                    question = "What does that page say about returns?"
                    async def select(**kwargs):
                        text=kwargs["messages"][-1]["content"]
                        assert "private" not in text and kwargs["task"]=="browser_extract"
                        assert "1. Returns are accepted for 30 days." in text
                        return {"content":"1"}
                    with patch.object(llm_service,"chat_completion",side_effect=select):
                        assert await passage(sb,question)=="> Returns are accepted for 30 days, except on clearance items."
                    print("PASS exact quote retains a visible qualification and excludes hidden and editable text")
                    for answer in ("0","-1","999","1. invented answer","Click the button"):
                        with patch.object(llm_service,"chat_completion",return_value={"content":answer}):
                            assert not await passage(sb,question)
                    async def change(**kwargs):
                        await sb.evaluate_js("document.querySelector('p').textContent='Terms changed.'")
                        return {"content":"1"}
                    with patch.object(llm_service,"chat_completion",side_effect=change):
                        assert not await passage(sb,question)
                    print("PASS reject missing evidence, invented model text and page changes during inference")
                    sentence="Weekend collection requires a blue voucher."
                    question="What does that page say about weekend collection?"
                    calls=[]
                    async def pick(**kwargs):
                        calls.append(kwargs["messages"][-1]["content"])
                        return {"content":"1"}
                    async def check_quote():
                        calls.clear()
                        with patch.object(llm_service,"chat_completion",side_effect=pick):
                            assert await passage(sb,question)=="> "+sentence
                        assert len(calls)==1 and "1. "+sentence in calls[0] and "private" not in calls[0]

                    await sb.evaluate_js("""document.body.textContent=Array.from({length:6000},
                        (_,i)=>'Earlier delivery instructions for item '+i+'. ').join('')+"""
                        +json.dumps(sentence)+";true")
                    await check_quote()
                    literal=question+" Quote the sentence."
                    with patch.object(llm_service,"chat_completion",return_value={"content":"0"}) as model:
                        assert await passage(sb,literal)=="> "+sentence
                        model.assert_not_called()
                    await sb.evaluate_js("document.body.append(document.createElement('p'));document.body.lastChild.textContent='Weekend collection might be closed.';true")
                    with patch.object(llm_service,"chat_completion",return_value={"content":"0"}) as model:
                        assert not await passage(sb,literal)
                        model.assert_called_once()
                    print("PASS exact subject skips inference only with a unique matching sentence")
                    print("PASS quote ranked beyond 180k characters in one text node")
                    from app.services.browser_sandbox import _lookup_receipt
                    await sb.evaluate_js("document.body.innerText+='\\nReceipt OLD-123';true")
                    before=await sb._lookup_status_text(await sb._page_text_snapshot())
                    assert "OLD-123" in before
                    await sb.evaluate_js("document.body.innerText+='\\nSuccess. Receipt NEW-429';true")
                    after=await sb._lookup_status_text(await sb._page_text_snapshot())
                    goal="Look up PINE-47 and tell me its tracking receipt."
                    assert _lookup_receipt(goal,"Look up",before,after,query="PINE-47")=="NEW-429"
                    assert not _lookup_receipt(goal,"Look up",before,before,query="PINE-47")
                    await sb.evaluate_js("document.body.textContent='x'.repeat(1500001);true")
                    assert not await sb._lookup_status_text(await sb._page_text_snapshot())
                    print("PASS distinguish fresh and stale receipts below the cutoff and reject oversized pages")

                    await sb.evaluate_js("""document.body.innerHTML='<div id="host"><p>private note</p><p slot="show"></p></div>';
                        host.lastChild.textContent="""+json.dumps(sentence)+""";
                        host.attachShadow({mode:'open'}).innerHTML='<slot name="show"></slot><p hidden>private</p>';true""")
                    await check_quote()
                    print("PASS only rendered slotted content reaches excerpt selection")
                    setup="""const frame=document.createElement('iframe');
                        frame.id='guide';
                        document.querySelector('#guide').replaceWith(frame);
                        frame.contentDocument.body.textContent="""+json.dumps(sentence)+";true"
                    await sb.evaluate_js("""document.body.innerHTML='<div id="guide"></div><iframe id="secret"></iframe><iframe style="opacity:0" id="hiddenFrame"></iframe>';
                        secret.contentDocument.body.innerHTML='<input type=password><p>private password notice</p>';
                        hiddenFrame.contentDocument.body.textContent='private hidden notice';
                        """+setup)
                    await check_quote()
                    async def replace_frame(**kwargs):
                        await asyncio.sleep(.03)
                        await sb.evaluate_js("(()=>{"+setup+"})()")
                        return await pick(**kwargs)
                    calls.clear()
                    with patch.object(llm_service,"chat_completion",side_effect=replace_frame):
                        assert not await passage(sb,question)
                    assert len(calls)==1
                    await check_quote()
                    print("PASS skip hidden and password frames and reject same-text frame replacement")

                finally:
                    sb.release_tab_claim()
                return

            if "--cart-state" in sys.argv:
                from app.services.browser_catalog import cart_state
                from app.services.browser_sandbox import evaluate_mission_verdict
                page=await sb.find_or_open_site_tab(url+"/cart",False)
                assert (await sb.claim_tab(page["tab_id"]))["success"]
                try:
                    from app.services.browser_catalog import cart_rows, removal
                    def product(name,price,index):
                        return (f'<div class="cart-item"><span class="product-name">{name}</span>'
                                f'<span class="item-price">{price}</span><span class="quantity">1</span>'
                                f'<button data-xod-idx="{index}">Remove</button></div>')
                    pair=product("Jacket","$20",5)+product("Socks","$5",8)
                    await sb.evaluate_js("document.body.innerHTML="+json.dumps(pair))
                    items=await cart_rows(sb)
                    assert removal(items,"high")[0]==5 and removal(items,"low")[0]==8
                    for change in (pair.replace("$5","$20"),pair.replace("$5","£5"),
                                   pair.replace(">1<",">2<"),pair.replace("Remove","Checkout"),
                                   pair.replace("Socks","Jacket"),pair+product("Hat","$7",10),
                                   pair.replace("<button ", '<button aria-label="Pay" ')):
                        await sb.evaluate_js("document.body.innerHTML="+json.dumps(change))
                        assert not removal(await cart_rows(sb),"high")
                    print("PASS cart price ordering, ties, currencies, quantities, controls, duplicates and extra rows")
                    markup="""<div class="cart-item"><a href="/item">Lunch</a>
                        <input id="qty" type="number" value="1"><span id="cost">$10</span></div>
                        <div class="total">$10</div>"""
                    for name,expr in (("quantity","qty.value=2"),("price","cost.textContent='$15'"),
                            ("destination","document.links[0].href='/other'"),
                            ("removal","document.querySelector('.cart-item').remove()"),
                            ("subtotal","document.querySelector('.total').textContent='$20'")):
                        await sb.evaluate_js("document.body.innerHTML="+json.dumps(markup))
                        saved=await cart_state(sb)
                        assert saved and saved==await cart_state(sb)
                        await sb.evaluate_js(expr)
                        changed=await cart_state(sb)
                        assert changed and saved!=changed,name
                        print("PASS cart change",name)
                    verdict=evaluate_mission_verdict({"cart_changed":True,"steps":[{"action":"click","status":"success"}]})
                    assert not verdict["passed"] and verdict["reason"]=="cart_changed"
                    print("PASS earlier successful clicks cannot override a cart change")
                finally:
                    sb.release_tab_claim()
                assert await cart_state(sb) is None
                return
            if "--select-rebuild" in sys.argv:
                await sb.find_or_open_site_tab(url + "/work", False)
                async def js(expr):
                    return (await sb.evaluate_js(expr))["result"]
                for name,mutation,want,expected,count in (
                    ("exact beats partial","","East",True,1),
                    ("stable replacement","el.replaceWith(copy)","east",True,1),
                    ("ambiguous replacement","el.replaceWith(copy,copy.cloneNode(true))","east",False,1),
                    ("different id","copy.id='new';el.replaceWith(copy)","east",False,1),
                    ("different options","copy.options[0].text='Changed';el.replaceWith(copy)","east",False,1),
                    ("reverted","el.selectedIndex=0","east",False,1),
                    ("ambiguous fragment","","ast",False,0),
                    ("missing","","West",False,0),
                    ("disabled","","South",False,0),
                ):
                    await js("""document.body.innerHTML='<select id=region><option value=ne>Northeast</option>'+
                        '<option value=e>East</option><option disabled>South</option></select>';
                        window.changes=0;
                        region.onchange=()=>{changes++;const el=region,copy=el.cloneNode(true);
                            copy.selectedIndex=el.selectedIndex;copy.removeAttribute('data-xod-idx');"""
                        +mutation+"};true")
                    idx=(await sb.observe())["elements"][0]["index"]
                    result=await sb.interact_by_index(index=idx, action="select",text=want)
                    assert result["success"] is expected and await js("changes")==count,(name,result.get("error"))
                    if expected:
                        landed,_,kind=await sb._mission_step_landing("select",{"text":want},idx,result,sb.current_url,1)
                        assert landed and kind=="read-back" and await js("region.value==='e'")
                    else:
                        assert result.get("retryable") is False
                    print("PASS select",name)
                return
            if "--selected-editor" in sys.argv:
                await sb.find_or_open_site_tab(url+"/work", False)
                async def js(expr):
                    return (await sb.evaluate_js(expr))["result"]
                async def identity():
                    return await bc.form_stamp(sb,sb.active_port(),sb.active_tab_id,sb.current_url,
                                               bind_document=True,headings_only=True)
                cases = [(layout, event) for layout in ("shadow","frame","nested-editor")
                         for event in ("focus","observe","stable")]
                cases.extend(("plain",event) for event in ("focus","observe","duplicate","recycle","input","stable","other"))
                for layout,event in cases:
                    await js("""document.body.innerHTML='<div role="grid"><div role="row" aria-selected="true">Juniper</div>'
                        + '<div role="row" aria-selected="false">Maple</div></div><h2>Edit note</h2>'
                        + '<textarea id=q></textarea><div role=listbox><span role=option aria-selected=false>Blue</span></div>';
                        window.writes=[];
                        window.rowsNow=document.querySelectorAll('[role=row]');
                        window.swap=()=>{
                            rowsNow[0].ariaSelected='false';
                            rowsNow[1].ariaSelected='true';
                        };
                        q.oninput=()=>writes.push(Array.from(rowsNow).findIndex(row=>row.ariaSelected==='true'));
                        true""")
                    if layout=="frame":
                        await js("""const panel=document.createElement('iframe');
                            document.body.append(panel);
                            panel.contentDocument.body.append(rowsNow[0].parentElement);true""")
                    elif layout in ("shadow","nested-editor"):
                        await js("""const host=document.createElement('div');
                            document.body.append(host);
                            const panel=host.attachShadow({mode:'open'});
                            window.q=document.querySelector('textarea');
                            panel.append("""+("q" if layout=="nested-editor" else "rowsNow[0].parentElement")+");true")
                    if event in ("focus","input"):
                        await js("q.addEventListener("+json.dumps(event)+",swap);true")
                    if event=="duplicate":
                        await js("rowsNow[1].innerText='Juniper';true")
                    before=await identity()
                    await sb.observe()
                    idx=await js("q.getAttribute('data-xod-idx')")
                    assert idx and before
                    if event in ("observe","duplicate"):
                        await js("swap();true")
                    elif event=="recycle":
                        await js("rowsNow[0].innerText='Ash';true")
                    elif event=="other":
                        await js("document.querySelector('[role=option]').ariaSelected='true';true")
                    result=await sb.interact_by_index(index=idx,action="type",text="Draft")
                    actual=await js("[q.value,writes]")
                    stable=event in ("stable","other")
                    expected=["Draft",[0]] if stable or event=="input" else ["",[]]
                    assert actual==expected, (layout,event,actual,result.get("success"))
                    assert bool(result.get("success"))==stable and (stable or result.get("retryable") is False),event
                    after=await identity()
                    assert after and (before==after)==stable,event
                    print("PASS selected editor",layout,event)
                    await js("delete window.q;true")
                await js("""document.body.innerHTML='<textarea id=q></textarea>';
                    window.twins=[];
                    for (const selected of ['true','false']) {
                        const host=document.body.appendChild(document.createElement('div'));
                        const root=host.attachShadow({mode:'open'});
                        root.innerHTML='<div role=treeitem>Juniper</div>';
                        root.firstChild.ariaSelected=selected;
                        twins.push(root.firstChild);
                    }
                    true""")
                before=await identity()
                await js("twins[0].ariaSelected='false';twins[1].ariaSelected='true';true")
                after=await identity()
                assert before and after and before!=after,"selection moved between identical components"
                print("PASS identical tree labels in separate components remain distinct across turns")
                return
            if "--edit-race" in sys.argv:
                await sb.find_or_open_site_tab(url + "/work", False)

                async def js(expr):
                    return (await sb.evaluate_js(expr))["result"]

                await js("""document.body.innerHTML='<span id="verb" hidden>Review</span>'
                    + '<span id="item" hidden>shipment</span>'
                    + '<button aria-label="More" aria-labelledby="verb item" style="width:90px;height:40px"></button>'
                    + '<button><img alt="Print manifest" width="90" height="40"></button>';
                    window.presses=0; document.body.onclick=()=>presses++; true""")
                ax = await sb.extract_accessibility_tree()
                names = [n["name"] for n in ax["nodes"] if n["role"] == "button"]
                assert names == ["Review shipment", "Print manifest"], names
                buttons = [e for e in (await sb.observe())["elements"] if e["tag"] == "button"]
                labels = [e["label"] for e in buttons]
                await js("item.textContent='refund';document.querySelector('img').alt='Cancel shipment';true")
                for button in buttons:
                    result = await sb.interact_by_index(index=button["index"], action="click")
                    assert not result["success"] and await js("presses") == 0, (names, labels, result.get("error"))
                assert labels == names, labels
                for target in ("Review refund", "Cancel shipment"):
                    result = await sb.interact_by_index(text_target=target, action="click")
                    assert result["success"], result.get("error")
                assert await js("presses") == 2
                await js("document.body.insertAdjacentHTML('beforeend','<button>Review refund</button>');true")
                result = await sb.interact_by_index(text_target="Review refund", action="click")
                assert not result["success"] and await js("presses") == 2
                print("PASS indexed icon labels match Chrome AX and changed labels block dispatch")
                await js("document.body.onclick=null;true")
                for markup in (
                    "<article><h3>Order A</h3><button>Open</button></article>",
                    "<ul><li><strong>Order A</strong><button>Open</button></li></ul>",
                    "<article><h4 hidden>Unrelated</h4><article><h5>Nested</h5></article>"
                    "<h3>Order A</h3><button>Open</button></article>",
                    "<div role=listitem><div role=heading>Order A</div><button>Open</button></div>",
                    "<section><h3>Order A</h3><button>Open</button></section><section><h3>Order C</h3></section>",
                    "<table><tr><th scope=row>Order A</th><td><button>Open</button></td></tr></table>",
                    "<table><tr><td>Order A</td><td><button>Open</button></td></tr></table>",
                    "<table><tr><td>Order A</td><td><ul><li><button>Open</button></li></ul></td></tr></table>",
                    "<div role=row><span role=rowheader>Order A</span><button>Open</button></div>",
                ):
                    await js("document.body.innerHTML="+json.dumps(markup)+""";
                        window.presses=0;document.querySelector('button').onclick=()=>presses++;true""")
                    button = next(e for e in (await sb.observe())["elements"] if e["tag"] == "button")
                    await js("document.querySelector('th,td,[role=rowheader],h3,strong,[role=heading]').textContent='Order B';true")
                    result = await sb.interact_by_index(index=button["index"], action="click")
                    assert not result["success"] and await js("presses") == 0, (markup, button)
                    assert button["row_context"] == "Order A"
                    fresh = next(e for e in (await sb.observe())["elements"] if e["tag"] == "button")
                    assert fresh["row_context"] == "Order B"
                    assert (await sb.interact_by_index(index=fresh["index"], action="click"))["success"]
                    assert await js("presses") == 1
                from app.services.browser_sandbox import _compact_element_map
                await js("""document.body.innerHTML='<table><tr><td>Pending</td><td>Order Z</td>'
                    + '<td><button>Open</button></td></tr></table>';
                    window.presses=0;
                    const btn=document.querySelector('button');
                    btn.onmousemove=()=>document.querySelectorAll('td')[1].textContent='Order Y';
                    btn.onclick=()=>presses++;true""")
                button = next(e for e in (await sb.observe())["elements"] if e["tag"] == "button")
                assert 'row="Pending | Order Z"' in _compact_element_map([button])
                result = await sb.interact_by_index(index=button["index"], action="click")
                assert not result["success"] and await js("presses") == 0
                assert await js("document.querySelectorAll('td')[1].textContent") == "Order Y"
                print("PASS reused card, list, table and ARIA row buttons require a fresh observation")
                for html, expected in [
                    ('<article aria-label="Details"><h2>Order A</h2><button>Open</button></article>',
                     'Order A | Details'),
                    ('<ul><li>Order A<button>Open</button></li></ul>', 'Order A'),
                ]:
                    await js("document.body.innerHTML="+json.dumps(html)+""";window.presses=0;
                        document.querySelector('button').onclick=()=>presses++;true""")
                    button = next(e for e in (await sb.observe())["elements"] if e["tag"] == "button")
                    assert button["row_context"] == expected, button
                    await js("document.querySelector('h2,li').firstChild.data='Order B';true")
                    result = await sb.interact_by_index(index=button["index"], action="click")
                    assert not result["success"] and await js("presses") == 0
                print("PASS shared card name and direct list text still distinguish records")
                await js("""window.changes=0;
                    document.addEventListener("input",()=>changes++);
                    document.addEventListener("change",()=>changes++);true""")
                for label, html, change, action in [
                    ("long edit", "<textarea id=q></textarea>", "q.value=q.value.replace('A','B')", "type"),
                    ("replaced", "<input id=q>", "q.replaceWith(q.cloneNode(true))", "type"),
                    ("focus", "<input id=q>", "q.onfocus=()=>q.value='hand edited'", "type"),
                    ("rich", "<div id=q contenteditable=true>original</div>", "q.innerText='mine'", "type"),
                    ("option", "<select id=q><option>A<option>B<option>C</select>", "q.selectedIndex=1", "select"),
                    ("toggle", "<input id=q type=checkbox checked>", "q.checked=false", "check"),
                ]:
                    await js("document.body.innerHTML="+json.dumps(html)+";changes=0;true")
                    if label == "long edit":
                        await js("q.value='x'.repeat(180)+'A'+'y'.repeat(180);true")
                    idx = (await sb.observe())["elements"][0]["index"]
                    await js(change+";true")
                    state = "[q.value,q.innerHTML,q.checked,changes]"
                    before = await js(state)
                    result = await sb.interact_by_index(index=idx, action=action, text="C")
                    after = await js(state)
                    assert not result["success"] and result.get("retryable") is False, label
                    if label == "focus":
                        assert after[0] == "hand edited" and after[-1] == 0
                    else:
                        assert before == after, label
                    print("PASS preserved", label)
                    await js("q.onfocus=null;true")
                    idx = (await sb.observe())["elements"][0]["index"]
                    assert (await sb.interact_by_index(index=idx, action=action, text="C"))["success"], label
                    assert await js("q.type==='checkbox'?q.checked:(q.value||q.innerText)==='C'"), label
                print("PASS fresh observations accept each action")
                for event in ("focus", "input", "change"):
                    await js("""document.body.innerHTML='<h2>Record A</h2><input id=q>';
                        window.eventsSeen=[];
                        for (const name of ['focus','input','change']) {
                            q.addEventListener(name, () => {
                                eventsSeen.push(name);
                                if (name === """ + json.dumps(event) + """)
                                    document.querySelector('h2').textContent='Record B';
                            });
                        }
                        true""")
                    idx = (await sb.observe())["elements"][0]["index"]
                    result = await sb.interact_by_index(index=idx, action="type", text="C")
                    assert result.get("record_changed") and result.get("retryable") is False, result
                    expected = ["focus","input","change"]
                    assert await js("eventsSeen") == expected[:expected.index(event)+1]
                    assert await js("q.value") == ("" if event == "focus" else "C")
                    print("PASS stopped on record switch at", event)
                for event in ("focus","observe","input","change","stable"):
                    await js("""document.body.innerHTML='<h2>Editor</h2><section data-record-id=A><input id=q></section>';
                        window.writes=[];
                        window.swapRecord=()=>q.parentElement.dataset.recordId='B';
                        q.oninput=()=>writes.push(q.parentElement.dataset.recordId);
                        true""")
                    if event not in ("observe","stable"):
                        await js("q.addEventListener("+json.dumps(event)+",swapRecord);true")
                    idx = (await sb.observe())["elements"][0]["index"]
                    if event=="observe":
                        await js("swapRecord();true")
                    result = await sb.interact_by_index(index=idx, action="type", text="C")
                    actual = await js("[q.value,writes]")
                    expected = ["",[]] if event in ("focus","observe") else ["C",["A"]]
                    assert actual==expected, (event,actual,result)
                    assert bool(result.get("success")) == (event=="stable"), (event,result)
                    assert event=="stable" or result.get("retryable") is False, result
                    print("PASS unchanged editor heading with record key",event)
                async def identity():
                    return await bc.form_stamp(sb,sb.active_port(),sb.active_tab_id,sb.current_url,
                                               bind_document=True,headings_only=True)
                before=await identity()
                await js("q.value='draft';true")
                assert before and before==await identity()
                await js("swapRecord();true")
                after=await identity()
                assert after and before!=after
                print("PASS cross-turn identity ignores edits and detects a silent record switch")
                await js("document.body.innerHTML='<input id=q type=checkbox>';q.onmousemove=()=>q.checked=true;true")
                idx = (await sb.observe())["elements"][0]["index"]
                result = await sb.interact_by_index(index=idx, action="check")
                assert not result["success"] and result.get("retryable") is False and await js("q.checked")
                print("PASS hover change stops stale checkbox click")
                await js("document.body.innerHTML='<input id=q>';true")
                await sb.take_screenshot(overlay_som=True)
                idx = await js("q.getAttribute('data-xod-idx')")
                assert idx and (await sb.interact_by_index(index=idx, action="type", text="fresh"))["success"]
                assert await js("q.value") == "fresh"
                print("PASS screenshot-generated indices still allow fresh edits")
                await js("document.body.innerHTML='<form><label>Project <input id=q></label></form>';true")
                assert (await sb.claim_tab(sb.active_tab_id))["success"]
                try:
                    guard = {}
                    idx = (await sb.observe(draft_guard=guard))["elements"][0]["index"]
                    result = await sb.interact_by_index(index=idx, action="type", text="Harbor", draft_guard=guard)
                    assert result["success"] and await js("q.value") == "Harbor", result.get("error")
                    print("PASS draft and observed field checks compose")
                finally:
                    sb.release_tab_claim()
                return
            if "--parallel-read" in sys.argv:
                async def js(expr):
                    return (await sb.evaluate_js(expr))["result"]
                source = await sb.find_or_open_site_tab(url+"/orders",False)
                await js("""document.title='Order summary'
                    document.body.innerHTML='<p>Delivery date: May 8</p><p hidden>Address: secret</p>'+
                        '<dl><dt>Carrier</dt><dd>Oak Freight</dd><dt>Alternate</dt><dd>A</dd><dd>B</dd>'+
                        '<dt>Owner</dt><dd hidden>Private</dd></dl>'+
                        '<p>Ref: 17</p><p>Ref: 25</p><table><tr><th>Status</th><td>In transit</td></tr></table>'
                    true""")
                target=source["tab_id"]
                async def choose(browser,key,instances):
                    instances[port]="test"
                    return port
                question="What's the delivery date on the Order summary tab?"
                with patch.object(bc,"choose_chrome",choose):
                    assert not await bc.read_labelled_tab(sb,question)
                    assert (await bc.read_labelled_tab(sb,question,allow_active=True))["tab_id"]==target
                    assert (await sb.claim_tab(target))["success"]
                    try:
                        assert not await bc.read_labelled_tab(sb,question,allow_active=True)
                    finally:
                        sb.release_tab_claim()
                    print("PASS idle active tab is readable only while unclaimed")
                front=await sb.find_or_open_site_tab(url+"/editing",False)
                await js("""item.focus(); item.value='unsaved';window.changes=0;
                            document.addEventListener('visibilitychange',()=>changes++);true""")
                assert (await sb.claim_tab(front["tab_id"]))["success"]
                try:
                    with patch.object(bc,"choose_chrome",choose):
                        answer=await bc.read_labelled_tab(sb,question)
                        assert answer and answer["tab_id"]==target and answer["final_answer"].endswith("May 8"),answer
                        answer=await bc.read_labelled_tab(sb,"In Chrome use the Order summary tab. What is the status?")
                        assert answer and answer["final_answer"].endswith("In transit"),answer
                        print("PASS labelled text and table values from another tab")
                        multiple="In Chrome use the Order summary tab. What are the status, carrier, and delivery date?"
                        answer=await bc.read_labelled_tab(sb,multiple)
                        assert answer and [v.strip() for v in answer["final_answer"].splitlines()]==[
                            "Status — In transit","Carrier — Oak Freight","Delivery date — May 8"],answer
                        for label in ("owner","alternate","absent","ref","status"):
                            assert not await bc.read_labelled_tab(sb,
                                f"What are the status and {label} on the Order summary tab?"),label
                        print("PASS multi-field reads require all requested values to be visible and unique")
                        async def changing(browser,key,instances):
                            changing.count+=1
                            if changing.count==2:
                                import websockets
                                async with websockets.connect(f"ws://127.0.0.1:{port}/devtools/page/{target}") as ws:
                                    await sb._send_cdp(ws,"Runtime.evaluate",{
                                        "expression":"document.querySelector('dd').textContent='New Freight'"})
                            instances[port]="test"
                            return port
                        changing.count=0
                        with patch.object(bc,"choose_chrome",changing):
                            assert not await bc.read_labelled_tab(sb,multiple) and changing.count==2
                        print("PASS one changed field discards the entire read")
                        for text in ("What is the ref on the Order summary tab?",
                                     "Read the address on the Order summary tab",
                                     "Read the delivery date on the Order summary tab and submit",
                                     "What is the password on the Order summary tab?",
                                     "What is the delivery date on the Test tab?"):
                            assert not await bc.read_labelled_tab(sb,text),text
                        assert sb.claimed_tab_id==sb.active_tab_id==front["tab_id"]
                        assert await js("item.value==='unsaved' && document.activeElement===item && changes===0")
                        print("PASS hidden, ambiguous, active and compound reads skipped with draft and focus intact")
                        async def replaced(browser,key,instances):
                            replaced.count+=1
                            instances[port]=str(replaced.count)
                            return port
                        replaced.count=0
                        with patch.object(bc,"choose_chrome",replaced):
                            assert not await bc.read_labelled_tab(sb,question) and replaced.count==2
                        print("PASS Chrome replacement during a read discards the result")
                finally:
                    sb.release_tab_claim()
                return
            if "--script-popup" in sys.argv or "--delayed-popup" in sys.argv:
                async def js(expr):
                    return (await sb.evaluate_js(expr))["result"]
                source = await sb.find_or_open_site_tab(url + "/work", False)
                await js("""document.body.innerHTML='<a href="/start" id="review">Review</a>';
                    window.clicks=0;
                    review.onclick=e=>{
                        e.preventDefault();++clicks;
                        const w=window.open('about:blank','_blank');
                        setTimeout(()=>w.location='/review',1400);
                    };true""")
                if "--delayed-popup" in sys.argv:
                    await js("""review.onclick=e=>{
                        e.preventDefault();++clicks;
                        setTimeout(()=>window.open('/review','_blank'),2400);
                    };true""")
                front = await sb.find_or_open_site_tab(url + "/typing",False)
                await js("""item.focus();item.value='draft';window.losses=0;
                    document.addEventListener('visibilitychange',()=>losses++);true""")
                token = bc.background.set("Review in background")
                try:
                    origin = source["tab_id"]
                    assert (await sb.claim_tab(origin))["success"]
                    if "--delayed-popup" in sys.argv:
                        await js("""window.originalHandler=review.onclick;
                            window.originalTimer=window.setTimeout; window.originalOpen=window.open;
                            review.onclick=e=>{
                                e.preventDefault();
                                const timer=setTimeout(()=>window.open('/review','_blank'),350);
                                clearTimeout(timer);
                            };window.cancelHandler=review.onclick;true""")
                        async def ids():
                            return {t["id"] for t in (await sb.manage_tabs("list"))["tabs"] if t["type"]=="page"}
                        initial = await ids()
                        assert (await sb.click("#review"))["success"]
                        # Chrome throttles timers in hidden pages to one-second ticks.
                        for _ in range(20):
                            if await ids()==initial:
                                break
                            await asyncio.sleep(.1)
                        assert await ids()==initial, "canceled timer left a tab"
                        assert await js("review.onclick===cancelHandler && setTimeout===originalTimer && open===originalOpen")
                        print("PASS canceled delayed popup leaves no tab or handler changes")
                        await js("review.onclick=originalHandler;true")
                        assert (await sb.click("#review"))["success"]
                        reserved, = (await ids()) - initial
                        import websockets
                        async with websockets.connect(f"ws://127.0.0.1:{port}/devtools/page/{reserved}") as connection:
                            async def on_child(expr):
                                res = await sb._send_cdp(connection,"Runtime.evaluate",{"expression":expr,"returnByValue":True})
                                return res["result"]["value"]
                            assert await on_child("location.href")== "about:blank"
                            await on_child("document.body.textContent='my draft'")
                            await asyncio.sleep(1.4)
                            assert await on_child("document.body.textContent")=="my draft"
                        assert await js("clicks===1 && review.onclick===originalHandler && setTimeout===originalTimer && open===originalOpen")
                        print("PASS reserved tab with new content is never overwritten")
                        # Navigate to the same URL from outside the launcher's timer.
                        # A matching opener and destination must not authorize input.
                        sb.release_tab_claim()
                        assert (await sb.claim_tab(origin,owner="mission:popup-test"))["success"]
                        press = sb._press_bound_control
                        snapshot = await ids()
                        navigated = []
                        async def take_over(ws,*args):
                            result = await press(ws,*args)
                            pages = (await sb._send_cdp(ws,"Target.getTargets"))["targetInfos"]
                            child, = [t["targetId"] for t in pages if t["type"]=="page"
                                      and t.get("openerId")==origin and t["targetId"] not in snapshot]
                            async with websockets.connect(f"ws://127.0.0.1:{port}/devtools/page/{child}") as conn:
                                nav = await sb._send_cdp(conn,"Page.navigate",{"url":url+"/review"})
                                assert nav.get("loaderId") and not nav.get("errorText")
                                navigated.append(child)
                            return result
                        with patch.object(sb,"_press_bound_control",take_over):
                            rejected = await sb.click("#review")
                        assert len(navigated)==1 and rejected.get("retryable") is False and not rejected["success"], rejected
                        assert "new tab" in rejected["error"]
                        print("PASS identical URL and opener cannot substitute for the delayed site navigation")
                        await js("clicks=0;true")
                    before = [t["id"] for t in (await sb.manage_tabs("list"))["tabs"]]
                    assert (await sb.click("#review"))["success"]
                    assert await js("clicks") == 1
                    sb.release_tab_claim()
                    unrelated = await sb.manage_tabs("new",url=url+"/start")
                    assert unrelated["success"], unrelated
                    if "--delayed-popup" in sys.argv:
                        await asyncio.sleep(1.6)
                    matches = await sb._popup_candidates(before, origin, url+"/start")
                    assert matches and len(matches)==1 and matches[0]["url"]==url+"/review", matches
                    popup = matches[0]["id"]
                    assert matches[0].get("openerId") == origin
                    assert (await sb.claim_tab(popup))["success"]
                    await sb._wait_for_page_ready()
                    current = await sb._popup_candidates(before, origin, url+"/start")
                    assert current and [t["id"] for t in current] == [popup]
                    if "--delayed-popup" in sys.argv:
                        async def stamp():
                            return await bc.form_stamp(sb,port,popup,url+"/review",bind_document=True)
                        old = await stamp()
                        assert old and await stamp()==old
                        async with websockets.connect(f"ws://127.0.0.1:{port}/devtools/page/{popup}") as conn:
                            await sb._send_cdp(conn,"Page.reload")
                        for _ in range(40):
                            await asyncio.sleep(.1)
                            new = await stamp()
                            if new and new[0]!=old[0]:
                                break
                        assert new and new[1]==old[1] and new[0]!=old[0]
                        print("PASS same URL and form after reload cannot inherit a paused tab")
                    assert (await sb.type_text("#item","reviewed"))["success"]
                    assert (await sb.click("#go"))["success"]
                    assert await js("document.querySelector('output').textContent") == "reviewed"
                    sb.release_tab_claim()
                    assert (await sb.manage_tabs("switch",target_id=unrelated["tab"]["id"]))["success"]
                    assert await js("[item.value, document.querySelector('output').textContent]") == ["","Waiting"]
                    assert (await sb.manage_tabs("switch",target_id=front["tab_id"]))["success"]
                    actual = await js("[document.visibilityState,document.activeElement.id,item.value,losses]")
                    assert actual == ["visible","item","draft",0], actual
                    print("PASS scripted popup with competing new tab")
                finally:
                    sb.release_tab_claim()
                    bc.background.reset(token)
                return
            if "--mission-form-popup" in sys.argv or "--form-redirect" in sys.argv:
                from app.services.llm import llm_service
                sb.headless = True
                source = await sb.find_or_open_site_tab(url + "/work", False)
                assert source["success"], source

                async def js(expr):
                    return (await sb.evaluate_js(expr))["result"]

                token = bc.background.set("Search in background")
                failures = []
                try:
                    modes = (("redirect", "post", "cross") if "--form-redirect" in sys.argv else
                             ("type", "button", "cancel", "click", "cleared", "unrelated"))
                    initial = {t["id"] for t in (await sb.manage_tabs("list"))["tabs"]}
                    destinations = {}
                    for mode in modes:
                        assert (await sb.claim_tab(source["tab_id"]))["success"]
                        assert await js("""document.body.innerHTML='<form action="/review" target="_blank">'+
                            '<input type="search" name="q" placeholder="Search projects" value="demo">'+
                            '<button id="go">Search</button></form>';
                            window.submits=0;
                            document.forms[0].onsubmit=e=>{
                                if(e.isTrusted) submits++;
                                if(window.cancelSearch)e.preventDefault();
                                setTimeout(()=>document.querySelector("input").value="",20);
                            };go.focus();document.activeElement===go""")
                        await js("window.cancelSearch="+json.dumps(mode in ("cancel", "cleared")))
                        if mode=="redirect":
                            await js("document.forms[0].action='/find'")
                        if mode=="post":
                            await js("document.forms[0].action='/submit-search';document.forms[0].method='post'")
                        if mode=="cross":
                            await js("document.forms[0].action='/leave'")
                        if mode=="cleared":
                            await js("document.forms[0].target='_self'")
                        if mode=="unrelated":
                            await js("""document.forms[0].addEventListener("submit", e=>{
                                e.preventDefault(); window.open('/unrelated','_blank');
                            });true""")
                        sb.release_tab_claim()
                        visited = []
                        before = {t["id"] for t in (await sb.manage_tabs("list"))["tabs"]}
                        async def choose(**kwargs):
                            visited.append(sb.current_url)
                            if len(visited)>1:
                                action = {"action":"finish","answer":"Opened the project search results."}
                            elif mode=="button":
                                action = {"action":"press_key","key":"Enter"}
                            elif mode=="click":
                                idx = next(e["index"] for e in sb.indexed_elements if e["tag"]=="button")
                                action = {"action":"click","index":idx}
                            else:
                                idx = next(e["index"] for e in sb.indexed_elements if e["tag"]=="input")
                                action = {"action":"type","index":idx,"text":"atlas","press_enter":True}
                            return {"content": json.dumps(action)}
                        with patch.object(llm_service,"chat_completion",choose):
                            result = await sb.run_browser_mission("Search projects and open the results.",
                                                                  start_url="current",max_steps=4)
                        pages = [t for t in (await sb.manage_tabs("list"))["tabs"]
                                 if t["type"]=="page" and t["id"] not in before]
                        dest = url+"/review?q="+("demo" if mode in ("button","click") else "atlas")
                        if mode in ("redirect","post"):
                            dest = url+"/search-complete"
                            destinations[mode] = pages[0]["id"] if len(pages)==1 else None
                        if mode=="cross":
                            ok = (len(pages)==1 and pages[0]["url"]==url.replace("127.0.0.1","localhost")+"/search-complete"
                                  and result["status"]=="needs_input" and len(visited)==1
                                  and sb.active_tab_id==source["tab_id"])
                        elif mode=="unrelated":
                            ok = (len(pages)==1 and pages[0]["url"]==url+"/unrelated"
                                  and result["status"]=="needs_input" and len(visited)==1
                                  and sb.active_tab_id==source["tab_id"])
                        elif mode in ("cancel","cleared"):
                            ok = (not pages and result["status"]=="needs_input" and len(visited)==1
                                  and sb.active_tab_id==source["tab_id"])
                        else:
                            ok = (len(pages)==1 and pages[0]["url"]==dest and sb.active_tab_id==pages[0]["id"]
                                  and result["status"]=="completed" and set(visited[1:])=={dest})
                        assert (await sb.claim_tab(source["tab_id"]))["success"]
                        count = await js("submits")
                        ok = ok and count==1
                        print("PASS" if ok else "FAIL", mode, count, result["status"], visited,
                              [t["url"] for t in pages], result["final_answer"][:110], flush=True)
                        if not ok:
                            failures.append(mode)
                    assert not failures, failures
                    if destinations:
                        for mode, path in (("redirect","/find?q=atlas"), ("post","/submit-search"), ("missing","/other")):
                            matches = await sb._popup_candidates(initial, source["tab_id"], url+path, native_route=True)
                            expected = [destinations[mode]] if mode in destinations else []
                            assert matches is not None and [p["id"] for p in matches]==expected, matches
                        assert redirect_requests == [("GET","/find?q=atlas"), ("POST","/submit-search"),
                                                     ("GET","/leave?q=atlas")], redirect_requests
                        print("PASS identical final URLs resolved by original request, no network replay")
                finally:
                    sb.release_tab_claim()
                    bc.background.reset(token)
                return
            if "--vision-privacy" in sys.argv:
                import base64, io
                from PIL import Image
                from app.services import browser_sandbox as bs, vision
                from app.services.llm import llm_service
                sb.headless = True
                async def render(html):
                    result = await sb.evaluate_js("document.body.innerHTML="+json.dumps(html)+";true")
                    assert result.get("result")
                def colors(uri):
                    with Image.open(io.BytesIO(base64.b64decode(uri.split(",",1)[1]))) as pic:
                        rgb = pic.convert("RGB").resize((160,100))
                        pixels = tuple(rgb.getpixel((x,y)) for x in range(rgb.width) for y in range(rgb.height))
                        return tuple(sum(c[i]>180 and max(c[(i+1)%3],c[(i+2)%3])<80
                                         for c in pixels) for i in range(3))
                main = await sb.find_or_open_site_tab(url+"/work", False)
                assert main["success"]
                await render("""<h1>Harbor</h1><div style="background:lime;width:260px;height:80px">Public</div>
                    <label>Private note<textarea style="width:270px;height:90px;background:red">Synthetic draft</textarea></label>""")
                await sb.evaluate_js("document.title='Harbor - desk';true")
                assert (await sb.manage_tabs("new",url=url+"/typing"))["success"]
                await render('<div style="background:blue;width:320px;height:200px">Other account</div>')
                await sb.evaluate_js("document.title='Harbor Annex - desk';true")
                failures=[]
                for helper in (False,True):
                    frames=[]
                    async def describe(uri,*args,**kwargs):
                        frames.append(colors(uri))
                        return "Public"
                    async def planner(*args,**kwargs):
                        for message in kwargs.get("messages",[]):
                            blocks=message.get("content")
                            if isinstance(blocks,list):
                                frames.extend(colors(part["image_url"]["url"]) for part in blocks if part.get("type")=="image_url")
                        return {"content":json.dumps({"action":"finish","answer":"Public"})}
                    with (patch.object(bs,"MISSION_USE_VISION",True), patch.object(bs,"MISSION_VISION","always"),
                          patch.object(bs,"_NO_VISION",set()),patch.object(vision,"main_sees",return_value=not helper),
                          patch.object(vision,"model",return_value="test"),patch.object(vision,"describe",describe),
                          patch.object(llm_service,"chat_completion",planner)):
                        result=await sb.run_browser_mission("I have the Harbor tab open. What color is the public box?",
                                                            start_url="current",max_steps=4)
                    ok=(sb.active_tab_id==main["tab_id"] and frames and
                        all(red==blue==0 and green>15 for red,green,blue in frames))
                    print("PASS" if ok else "FAIL","vision helper",helper,"red green blue",frames,result["status"],flush=True)
                    if not ok:
                        failures.append(helper)
                assert not failures,failures
                capture = sb._capture_frame
                async def moving(ws, params):
                    frame = await capture(ws,params)
                    await sb._send_cdp(ws,"Runtime.evaluate",{"expression":
                        "document.querySelector('textarea').style.transform='translateX(90px)';true"})
                    return frame
                with patch.object(sb,"_capture_frame",moving):
                    result=await sb._mission_preview(hidden=False,wanted=True)
                    assert not result.get("screenshot_uri") and sb.latest_screenshot_uri is None
                print("PASS withheld frame when draft moved during capture")
                return
            if any(mode in sys.argv for mode in ("--reuse-draft","--reuse-race","--named-start")):
                import websockets
                from app.services.llm import llm_service
                sb.headless = True
                failures = []
                async def js(expr):
                    return (await sb.evaluate_js(expr))["result"]
                races = ("replacement", "changed", "sibling", "sibling-edit", "final-edit", "switch-edit",
                         "before-record", "after-record")
                modes = races if "--reuse-race" in sys.argv else ("same","reload","other","unicode","missing","ambiguous","fresh","start")
                if "--named-start" in sys.argv:
                    modes = ("named","read-change","duplicate-name")
                for mode in modes:
                    dest = url + "/typing?draft=" + ("caf%C3%A9" if mode=="unicode" else mode)
                    draft = await sb.find_or_open_site_tab(dest, False)
                    assert draft["success"],draft
                    if mode=="same":
                        original_body = await js("document.body.innerHTML")
                        async def read(content, heading="Cedar"):
                            await js("document.body.innerHTML="+json.dumps(
                                "<h1>Cedar</h1><button>Show ID</button>"+content)+";true")
                            return await bc.reveal_snapshot(sb, "Show ID", heading, dest)
                        assert await read("<output></output>") == ""
                        assert await read("<output>ID R902</output>") == "ID R902"
                        assert await read("<output>ID R902</output>", "Cedar Annex") is None
                        for extra in ("<output>ID R902</output><output>ID R901</output>",
                                      "<output hidden>ID R902</output>", "<output>ID R902</output><div role=alert>Error</div>",
                                      "<output>ID R902</output><button>Show ID</button>",
                                      "<output>ID R902</output><div aria-busy=true></div>"):
                            assert await read(extra) is None, extra
                        async def linked(extra="", target="answer"):
                            layout = ('<h1>Cedar</h1><div><button aria-controls="'+target+'">Details</button></div>'
                                      '<section id="answer" role="status">ID X405</section>'+extra)
                            await js("document.body.innerHTML="+json.dumps(layout)+";true")
                            return await bc.reveal_snapshot(sb,"Details","Cedar",dest,panel_id="answer")
                        assert await linked('<aside aria-busy="true" hidden></aside>') == "ID X405"
                        assert not await linked(target="different")
                        assert not await linked('<section id="answer">ID X900</section>')
                        assert await bc.panel_state(sb,"answer",dest) is None
                        await linked()
                        await js("document.querySelector('section').setAttribute('aria-busy','true');true")
                        assert await bc.panel_state(sb,"answer",dest) == "busy"
                        assert await bc.reveal_snapshot(sb,"Details","Cedar",dest,panel_id="answer",waiting=True) == ""
                        assert await js("document.body.innerHTML="+json.dumps(original_body)+";true")
                        print("PASS reveal control, record, duplicate, visibility, failure and loading checks")
                    assert await js("item.value='unsaved notes';window.draftMarker=true;true")
                    if mode=="ambiguous":
                        assert (await sb.manage_tabs("new",url=dest))["success"]
                    name = {"after-record":"Birch Office","read-change":"Field Lab","duplicate-name":"Hill Studio"}.get(mode,"Cedar Office")
                    if mode.endswith("-record"):
                        await js("document.title="+json.dumps(name)+";document.body.insertAdjacentHTML('afterbegin','<h1>Record A</h1>');true")
                    if mode.endswith("-record") or mode in ("other","unicode","ambiguous","sibling","sibling-edit","switch-edit"):
                        assert (await sb.manage_tabs("new",url=url+"/work"))["success"]
                    if mode in ("named","read-change","duplicate-name"):
                        await js("document.title="+json.dumps(name+" - Desk")+";true")
                        assert (await sb.manage_tabs("new",url=url+"/work"))["success"]
                        suffix = " - Other" if mode=="duplicate-name" else " Annex - Desk"
                        await js("document.title="+json.dumps(name+suffix)+";true")
                    source = sb.active_tab_id
                    requested = dest if mode!="missing" else dest+"-absent"
                    if mode=="unicode":
                        requested=url+"/typing?draft=caf\u00e9"
                    before = {t["id"] for t in (await sb.manage_tabs("list"))["tabs"] if t["type"]=="page"}
                    seen = []
                    async def choose(**kwargs):
                        seen.append(sb.active_tab_id)
                        if mode in races and mode not in ("switch-edit","after-record") and len(seen)==(2 if mode=="final-edit" else 1):
                            endpoint = f"ws://127.0.0.1:{port}/devtools/page/{draft['tab_id']}"
                            async with websockets.connect(endpoint) as ws:
                                if mode in ("replacement","sibling"):
                                    await sb._send_cdp(ws,"Page.reload")
                                    for _ in range(60):
                                        await asyncio.sleep(.05)
                                        check = await sb._send_cdp(ws,"Runtime.evaluate",{
                                            "expression":"document.readyState==='complete' && !window.draftMarker && !!document.getElementById('item')"})
                                        if check.get("result",{}).get("value"):
                                            break
                                    else:
                                        raise AssertionError("No new document")
                                change = ("item.value='unsaved notes';window.draftMarker=true;true"
                                          if mode in ("replacement","sibling") else "item.value='my newer draft';true")
                                if mode=="before-record":
                                    change="document.querySelector('h1').textContent='Record B';true"
                                assert (await sb._send_cdp(ws,"Runtime.evaluate",{"expression":change}))["result"]["value"]
                        if mode=="read-change":
                            if kwargs.get("task")=="browser_extract":
                                await js("item.value='my newer draft';true")
                                return {"content":"NONE"}
                            return {"content":json.dumps({"action":"extract","text":"Find the draft"})}
                        if mode=="named":
                            answer="Wrong page" if sb.active_tab_id==source else "Found the project draft."
                            return {"content":json.dumps({"action":"finish","answer":answer})}
                        if mode.endswith("-record") and len(seen)==1:
                            number=sb._shown_tabs.index((draft["tab_id"],dest))+1
                            return {"content":json.dumps({"action":"switch_tab","tab":number})}
                        plan = ({"action":"navigate" if mode=="reload" else "open_tab","url":requested}
                                if len(seen)==1 else {"action":"finish","answer":"Found the project draft."})
                        return {"content":json.dumps(plan)}
                    goal = ("Open a fresh tab for " if mode=="fresh" else "Use the existing tab for ") + requested
                    if mode.endswith("-record") or mode in ("named","read-change","duplicate-name"):
                        goal=f"I have the {name} tab open. Find my draft there."
                    token = bc.background.set("Use the assigned tab") if mode in ("same","missing","reload") else None
                    try:
                        manage = sb.manage_tabs
                        async def switching(action, *args, **kwargs):
                            response = await manage(action,*args,**kwargs)
                            if mode=="after-record" and action=="switch" and response.get("success"):
                                await js("document.querySelector('h1').textContent='Record B';true")
                            if mode=="switch-edit" and action=="switch" and response.get("success"):
                                await js("item.value='my newer draft';true")
                            return response
                        select = sb._mission_tab_action
                        async def before_switch(*args, **kwargs):
                            if mode=="before-record":
                                endpoint=f"ws://127.0.0.1:{port}/devtools/page/{draft['tab_id']}"
                                async with websockets.connect(endpoint) as ws:
                                    changed=await sb._send_cdp(ws,"Runtime.evaluate",{
                                        "expression":"document.querySelector('h1').textContent='Record B';true"})
                                    assert changed["result"]["value"]
                            return await select(*args,**kwargs)
                        with (patch.object(llm_service,"chat_completion",choose), patch.object(sb,"manage_tabs",switching),
                              patch.object(sb,"_mission_tab_action",before_switch)):
                            result = await sb.run_browser_mission(goal,start_url=dest if mode=="start" else "current",max_steps=4)
                    finally:
                        if token is not None:
                            bc.background.reset(token)
                    after = {t["id"] for t in (await sb.manage_tabs("list"))["tabs"] if t["type"]=="page"}
                    if mode=="fresh":
                        ok = len(after-before)==1 and sb.active_tab_id in after-before and result["status"]=="completed"
                    elif mode in races:
                        expected = draft["tab_id"] if mode in ("switch-edit","after-record") else source
                        ok = (after==before and sb.active_tab_id==expected and result["status"]=="needs_input"
                              and len(seen)==(0 if mode.endswith("-record") else 2 if mode=="final-edit" else 1))
                    elif mode=="duplicate-name":
                        ok = after==before and sb.active_tab_id==source and not seen and result["status"]=="needs_input"
                    elif mode=="read-change":
                        ok = (after==before and sb.active_tab_id==draft["tab_id"] and result["status"]=="needs_input"
                              and seen==[draft["tab_id"]]*2 and result.get("form_changed"))
                    elif mode=="named":
                        ok = (after==before and sb.active_tab_id==draft["tab_id"] and result["status"]=="completed"
                              and seen==[draft["tab_id"]] and result["steps"][0]["action"]=="switch_tab"
                              and "Wrong page" not in result["final_answer"])
                    elif mode in ("missing","ambiguous"):
                        ok = after==before and sb.active_tab_id==source and result["status"]=="needs_input"
                    else:
                        ok = (after==before and sb.active_tab_id==draft["tab_id"] and result["status"]=="completed"
                              and set(seen[1:])=={draft["tab_id"]} and any(
                                  s.get("verified")=="read-back" and "without reloading" in s.get("landing","")
                                  for s in result["steps"]))
                    assert (await sb.claim_tab(draft["tab_id"]))["success"]
                    value = "my newer draft" if mode in ("changed","sibling-edit","final-edit","switch-edit","read-change") else "unsaved notes"
                    retained = await js("window.draftMarker===true && item.value==="+json.dumps(value))
                    sb.release_tab_claim()
                    print("PASS" if ok and retained else "FAIL",mode,len(after-before),retained,result["status"],
                          result["final_answer"][:100],flush=True)
                    if not ok or not retained:
                        failures.append(mode)
                assert not failures, failures
                return
            if "--link-redirect" in sys.argv:
                from app.services.llm import llm_service
                sb.headless = True
                source = await sb.find_or_open_site_tab(url + "/work", False)
                assert source["success"], source

                async def js(expr):
                    return (await sb.evaluate_js(expr))["result"]

                token = bc.background.set("Review in background")
                failures = []
                try:
                    for mode in ("enter", "pointer", "quiet", "quiet-enter", "long", "cancelled",
                                 "quiet-cancel", "quiet-enter-cancel", "cross"):
                        assert (await sb.claim_tab(source["tab_id"]))["success"]
                        assert await js("""document.body.innerHTML='<a id="review" href="/find?q=atlas" target="_blank">Review project</a>';
                            window.clicks=0; review.addEventListener('click',e=>{if(e.isTrusted) clicks++});
                            review.focus();document.activeElement===review""")
                        if mode=="long":
                            await js("review.href='/find?q='+'x'.repeat(140)")
                        if mode=="cross":
                            await js("review.href='/leave?q=atlas'")
                        if mode.startswith("quiet"):
                            await js("review.rel='noreferrer'")
                        if mode in ("cancelled", "quiet-cancel", "quiet-enter-cancel"):
                            await js("""review.href='/review';review.addEventListener('click',e=>{
                                e.preventDefault(); window.open('/review','_blank','noopener');
                            });true""")
                        sb.release_tab_claim()
                        before = {t["id"] for t in (await sb.manage_tabs("list"))["tabs"]}
                        visited = []
                        async def choose(**kwargs):
                            visited.append(sb.current_url)
                            if len(visited)>1:
                                action = {"action":"finish","answer":"Opened the project review."}
                            elif mode in ("pointer", "quiet", "quiet-cancel", "long"):
                                idx = next(e["index"] for e in sb.indexed_elements if e["tag"]=="a")
                                action = {"action":"click","index":idx}
                            else:
                                action = {"action":"press_key","key":"Enter"}
                            return {"content":json.dumps(action)}
                        with (patch.object(llm_service,"chat_completion",choose),
                              patch.object(sb,"_background_tab",wraps=sb._background_tab) as create):
                            result = await sb.run_browser_mission("Open the project review link.",
                                                                  start_url="current",max_steps=4)
                        pages = [t for t in (await sb.manage_tabs("list"))["tabs"]
                                 if t["type"]=="page" and t["id"] not in before]
                        if mode in ("cancelled","quiet-cancel","quiet-enter-cancel","cross"):
                            ok = (len(pages)==1 and result["status"]=="needs_input" and len(visited)==1
                                  and sb.active_tab_id==source["tab_id"])
                        else:
                            dest = url+"/search-complete"
                            ok = (len(pages)==1 and pages[0]["url"]==dest and sb.active_tab_id==pages[0]["id"]
                                  and result["status"]=="completed" and set(visited[1:])=={dest})
                        assert (await sb.claim_tab(source["tab_id"]))["success"]
                        count = await js("clicks")
                        ok = ok and count==1 and create.await_count == int(mode in ("quiet","quiet-enter") and sys.platform=="win32")
                        print("PASS" if ok else "FAIL",mode,count,result["status"],visited,
                              [t["url"] for t in pages],result["final_answer"][:100],flush=True)
                        if not ok:
                            failures.append(mode)
                    assert not failures, failures
                    assert redirect_requests==[("GET","/find?q=atlas")]*4+[("GET","/find?q="+"x"*140),("GET","/leave?q=atlas")]
                finally:
                    sb.release_tab_claim()
                    bc.background.reset(token)
                return
            if "--keyboard-popup" in sys.argv:
                from app.services.llm import llm_service
                sb.headless = True
                source = await sb.find_or_open_site_tab(url + "/work", False)
                assert source["success"], source
                async def js(expr):
                    return (await sb.evaluate_js(expr))["result"]
                assert await js("""document.body.innerHTML='<a id="review" href="/review" target="_blank">Review project</a>';
                    window.clicks=0; review.addEventListener('click', e=>{if(e.isTrusted) clicks++});
                    review.focus();document.activeElement===review""")
                visited = []
                async def choose(**kwargs):
                    visited.append(sb.current_url)
                    action = ({"action": "press_key", "key": "Enter"} if len(visited)==1 else
                              {"action": "finish", "answer": "Opened the project review."})
                    return {"content": json.dumps(action)}
                token = bc.background.set("Review in background")
                try:
                    with patch.object(llm_service, "chat_completion", choose):
                        result = await sb.run_browser_mission("Open the focused project link with Enter.",
                                                              start_url="current", max_steps=4)
                    pages = [t for t in (await sb.manage_tabs("list"))["tabs"] if t.get("url")==url+"/review"]
                    print(result["status"], visited, len(pages), result["final_answer"][:150], flush=True)
                    assert len(pages)==1 and result["status"]=="completed"
                    assert len(visited)>=2 and visited[0]==url+"/work" and set(visited[1:])=={url+"/review"}
                    assert sb.active_tab_id==pages[0]["id"]
                    assert (await sb.claim_tab(source["tab_id"]))["success"]
                    assert await js("clicks") == 1
                    print("PASS Enter follows the newly opened tab exactly once")
                    # The first identical destination is still open. A cancelled
                    # Enter must neither reuse it nor replay the activation.
                    visited.clear()
                    assert await js("review.onclick=e=>e.preventDefault();review.focus();document.activeElement===review")
                    sb.release_tab_claim()
                    with patch.object(llm_service, "chat_completion", choose):
                        result = await sb.run_browser_mission("Open the focused project link with Enter.",
                                                              start_url="current", max_steps=4)
                    assert result["status"]=="needs_input" and "new tab" in result["final_answer"], result["final_answer"]
                    assert sb.active_tab_id==source["tab_id"] and await js("clicks")==2
                    print("PASS cancelled Enter ignores a pre-existing matching tab and stops without retrying")
                finally:
                    sb.release_tab_claim()
                    bc.background.reset(token)
                return
            if "--post-write" in sys.argv:
                from app.services.llm import llm_service
                from app.services.browser_sandbox import _guessed_followup
                sb.headless = True
                opened = await sb.find_or_open_site_tab(url + "/work", False)
                assert opened["success"], opened
                here = sb.current_url
                target = url + "/missing"
                assert _guessed_followup(target, here, "save this", [], "")
                assert _guessed_followup(target, here, "save this", [], "/missing-other")
                assert not _guessed_followup(target, here, "save then open "+target, [], "")
                assert not _guessed_followup(target, here, "save this", [{"href":"/missing"}], "")
                assert not _guessed_followup("https://another.test/docs", here, "save this", [], "")
                for complete in (True, False):
                    await sb.evaluate_js("""document.body.innerHTML='<button id="calc">Estimate</button><button id="save">Save changes</button><output id="line"></output>';
                        window.saves=0;
                        calc.onclick=()=>line.textContent="Estimate calculated";
                        save.onclick=()=>{saves++;line.textContent="Changes saved"};true""")
                    prompts=[]
                    async def choose(**kwargs):
                        prompts.append(kwargs["messages"][-1]["content"])
                        if len(prompts)<=2:
                            button=[e for e in sb.indexed_elements if e["tag"]=="button"][len(prompts)-1]
                            action=dict(action="click",index=button["index"])
                        elif len(prompts)==3 or not complete:
                            action=dict(action="open_tab",url=target)
                        else:
                            action=dict(action="finish",answer="Estimate calculated and changes saved.")
                        return {"content":json.dumps(action)}
                    pages=await sb._page_tab_ids()
                    with patch.object(llm_service,"chat_completion",choose):
                        result=await sb.run_browser_mission("Calculate an estimate and save the changes."
                            + ("" if complete else " Then read my order history."),start_url="current",max_steps=5)
                    assert len(prompts)>=3 and "Estimate calculated" in prompts[2],str(prompts[-1])[:400]
                    assert await sb._page_tab_ids()==pages and (await sb.evaluate_js("saves"))["result"]==1
                    assert any(s["action"]=="open_tab" and s["status"]=="skipped" for s in result["steps"])
                    if complete:
                        assert result["status"]=="completed",result["final_answer"]
                    else:
                        assert result["status"]=="needs_input" and "confirmed the save" in result["final_answer"],result["final_answer"]
                    print("PASS preserved calculation, skipped guessed route, one save",result["status"])
                for twice in (False, True):
                    await sb.evaluate_js("""document.body.innerHTML='<button id="save">Save changes</button><button id="view">View estimate</button><output id="line"></output>';
                        window.saves=0;window.views=0;
                        save.onclick=()=>{saves++;line.textContent="Changes saved"};
                        view.onclick=()=>{views++;line.textContent="Estimate $29.75"};true""")
                    prompts=[]
                    async def open_result(**kwargs):
                        prompts.append(kwargs["messages"][-1]["content"])
                        buttons=[e for e in sb.indexed_elements if e["tag"]=="button"]
                        action=(dict(action="click",index=buttons[int(len(prompts)>1)]["index"])
                                if len(prompts)<=3 else dict(action="finish",answer="Saved. Estimate $29.75."))
                        return {"content":json.dumps(action)}
                    goal="Save changes then open the estimate"+(" twice" if twice else "")+" and tell me the amount."
                    with patch.object(llm_service,"chat_completion",open_result):
                        result=await sb.run_browser_mission(goal,start_url="current",max_steps=6)
                    assert result["status"]=="completed",result["final_answer"]
                    assert "Estimate $29.75" in prompts[2],str(prompts[2])[:400]
                    assert (await sb.evaluate_js("[saves,views]"))["result"]==[1,2 if twice else 1],str(result["log"])[-700:]
                    print("PASS display opens once unless repetition requested",twice)
                return
            if "--stale-save" in sys.argv:
                sb.headless = True
                from app.services.llm import llm_service
                opened = await sb.find_or_open_site_tab(url + "/work", False)
                assert opened["success"], opened

                async def js(expr):
                    return (await sb.evaluate_js(expr))["result"]

                failures = []
                for key in ("click", "Enter", "Space"):
                    for phase in ("planning", "press", "unchanged"):
                        assert await js("""document.body.innerHTML='<input id="subject" value="original"><button type="button" id="store">Save draft</button><p id="statusline"></p>';
                            window.saves=0;store.focus();store.onclick=e=>{
                                if(e.isTrusted){saves++;statusline.textContent='Draft saved'}
                            };document.activeElement===store""")
                        if phase == "press":
                            event = "pointerdown" if key == "click" else "keydown"
                            await js(f"store.on{event}=()=>subject.value='changed';true")
                        plans = iter([key])

                        async def choose(**kwargs):
                            if not next(plans, None):
                                return {"content":json.dumps({"action":"finish","answer":"Draft saved"})}
                            if phase == "planning":
                                await js("subject.value='changed';true")
                            button = next(e["index"] for e in sb.indexed_elements if e["tag"] == "button")
                            action = ({"action":"click","index":button} if key == "click" else
                                      {"action":"press_key","key":key})
                            return {"content":json.dumps(action)}

                        with patch.object(llm_service, "chat_completion", choose):
                            result = await sb.run_browser_mission("Save my draft.", start_url="current", max_steps=4)
                        state = await js("[saves,subject.value]")
                        ok = (state == [1,"original"] and result["status"] == "completed" and
                              any(step.get("save_verified") for step in result["steps"])) if phase == "unchanged" else (
                              state == [0,"changed"] and result["status"] in ("needs_input","incomplete"))
                        if phase == "planning":
                            ok = ok and "review the draft" in result["final_answer"]
                        print("PASS" if ok else "FAIL", key, phase, state, result["status"], result["final_answer"][:100], flush=True)
                        if not ok:
                            failures.append((key, phase))
                assert not failures, failures
                return
            if "--keyboard-save" in sys.argv:
                sb.headless = True
                from app.services.llm import llm_service
                opened = await sb.find_or_open_site_tab(url + "/work", False)
                assert opened["success"],opened

                async def js(expr):
                    return (await sb.evaluate_js(expr))["result"]

                failures=[]
                for first,second,signal in [
                    ("Enter","Space","Draft saved"),
                    ("Space","click","Saved"),
                    ("click","Enter","Changes saved"),
                    ("Enter","Enter","Save failed"),
                    ("Enter","click","Receipt: AB1234"),
                ]:
                    assert await js("""document.body.innerHTML='<button type="button" id="store">Save draft</button><p>Project draft</p><p id="statusline"></p>';
                        window.saves=0;store.focus();store.onclick=e=>{
                            if(!e.isTrusted)return;
                            saves++;
                            setTimeout(()=>statusline.textContent="""+json.dumps(signal)+""",2200)
                        }; document.activeElement===store""")
                    plans=iter([first,second])
                    async def choose(**kwargs):
                        key=next(plans,None)
                        button=next(e["index"] for e in sb.indexed_elements if e["tag"]=="button")
                        action=({"action":"press_key","key":key} if key and key!="click" else
                                {"action":"click","index":button} if key else
                                {"action":"finish","answer":signal})
                        return {"content":json.dumps(action)}
                    goal="Save my draft." if "Receipt" not in signal else "Save my draft and report the receipt number."
                    with patch.object(llm_service,"chat_completion",choose):
                        result=await sb.run_browser_mission(goal,start_url="current",max_steps=5)
                    count=await js("saves")
                    evidence=any(step.get("new_receipt")=="AB1234" if "Receipt" in signal else
                                 step.get("verification")=="rejected" if signal=="Save failed" else step.get("save_verified")
                                 for step in result["steps"])
                    ok=count==1 and evidence and result["status"]==("needs_input" if signal=="Save failed" else "completed")
                    print("PASS" if ok else "FAIL",first,second,signal,count,result["status"],evidence,
                          result["final_answer"][:120],flush=True)
                    if not ok:
                        failures.append((first,second,signal))
                    await asyncio.sleep(2.3)
                assert not failures, failures
                return
            if "--blank-forms" in sys.argv:
                async def js(expr):
                    return (await sb.evaluate_js(expr))["result"]
                task = await sb.find_or_open_site_tab(url + "/work", False)
                assert await js("""document.body.innerHTML='<form action="/review"><input name="q" value="demo">'+
                    '<button id="review"><span>Preview</span></button></form>';
                    window.eventsSeen=[];
                    document.forms[0].onsubmit=e=>eventsSeen.push([e.isTrusted,e.submitter.id]);true""")
                front = await sb.find_or_open_site_tab(url + "/typing", False)
                await js("""item.focus();item.value='draft';window.losses=0;
                    document.addEventListener('visibilitychange',()=>losses++);true""")
                token = bc.background.set("Open preview in background")
                try:
                    for count,setup in enumerate([
                        "document.forms[0].target='_blank'",
                        "document.forms[0].target='_self';review.formTarget='_blank'",
                        """review.removeAttribute('formtarget');document.forms[0].removeAttribute('target');
                            document.head.insertAdjacentHTML('beforeend','<base target="_blank">')""",
                        "document.forms[0].target='_blank'",
                        "document.forms[0].target='_self';review.formTarget='_blank'",
                        "document.forms[0].target='_blank'",
                        "document.forms[0].target='_blank'",
                    ],1):
                        assert (await sb.claim_tab(task["tab_id"]))["success"]
                        assert await js(setup+";document.hidden")
                        before={t["id"] for t in (await sb.manage_tabs("list"))["tabs"]}
                        if count==5:
                            result=await sb.type_text("input[name=q]","selector",press_enter=True)
                        elif count==6:
                            idx=next(t["index"] for t in (await sb.observe())["elements"] if t["tag"].lower()=="input")
                            result=await sb.interact_by_index(index=idx,action="type",text="indexed",press_enter=True)
                        elif count==7:
                            await js("review.focus();true")
                            result=await sb.press_key("Enter")
                        elif count==4:
                            result=await sb.fill_form([{"selector":"input[name=q]","value":"filled"}],"#review")
                        elif count==2:
                            btn=next(t for t in (await sb.observe())["elements"] if t.get("text")=="Preview")
                            result=await sb.interact_by_index(index=btn["index"],action="click")
                        else:
                            result=await sb.click("#review span")
                        assert result["success"],result
                        assert await js("eventsSeen")==[[True,"review"]]*count
                        children=[t for t in (await sb.manage_tabs("list"))["tabs"]
                                  if t["type"]=="page" and t["id"] not in before]
                        expected={4:"filled",5:"selector",6:"indexed",7:"indexed"}.get(count,"demo")
                        assert len(children)==1 and children[0]["url"]==url+"/review?q="+expected,children
                        sb.release_tab_claim()
                        assert (await sb.manage_tabs("switch",target_id=front["tab_id"]))["success"]
                        state=await js("[document.visibilityState,document.activeElement.id,item.value,losses]")
                        assert state==["visible","item","draft",0],state
                        print("PASS hidden form preview",count)
                    assert (await sb.claim_tab(task["tab_id"]))["success"]
                    assert await js("""review.onmousemove=()=>document.querySelector('input').value='unexpected';
                        document.hidden""")
                    before={t["id"] for t in (await sb.manage_tabs("list"))["tabs"] if t["type"]=="page"}
                    result=await sb.fill_form([{"selector":"input[name=q]","value":"requested"}],"#review")
                    assert not result["success"] and not result.get("retryable"),result
                    assert await js("eventsSeen.length===7 && document.querySelector('input').value==='unexpected'")
                    assert before=={t["id"] for t in (await sb.manage_tabs("list"))["tabs"] if t["type"]=="page"}
                    print("PASS changed field on hover blocked batch dispatch")
                finally:
                    sb.release_tab_claim()
                    bc.background.reset(token)
                return
            if "--popup-only" in sys.argv:
                async def js(expr):
                    return (await sb.evaluate_js(expr))["result"]
                task = await sb.find_or_open_site_tab(url + "/work", False)
                await js("""document.body.innerHTML='<a id="link" href="/review" target="_blank"><span>Review</span></a>';
                    window.clicks=0;link.addEventListener('click',()=>clicks++);true""")
                if "--inherited-target" in sys.argv:
                    assert await js("""document.head.insertAdjacentHTML('beforeend','<base target="_BLANK">');
                        link.removeAttribute('target');true""")
                front = await sb.find_or_open_site_tab(url + "/typing", False)
                await js("""item.focus();item.value='draft';window.losses=0;
                    document.addEventListener('visibilitychange',()=>losses++);true""")
                import websockets
                with socket.socket() as sock:
                    sock.bind(("127.0.0.1", 0))
                    other_port = sock.getsockname()[1]
                other = BrowserSandboxService(port=other_port, data_dir=root + "/extra/xod_ai_browser_sandbox")
                done = asyncio.Event()
                typed = []
                async def concurrent_typing():
                    async with websockets.connect(await other._get_active_tab_ws_url()) as ws:
                        while not done.is_set():
                            char = str(len(typed) % 10)
                            await other._send_cdp(ws, "Input.insertText", {"text":char})
                            typed.append(char)
                            await asyncio.sleep(.08)
                try:
                    assert (await other.find_or_open_site_tab(url + "/other",False))["success"]
                    assert (await other.evaluate_js("item.focus();item.value='';true"))["result"]
                except BaseException:
                    other.close()
                    raise
                writer = asyncio.create_task(concurrent_typing())
                token = bc.background.set("Open review in background")
                try:
                    for attempt, indexed in enumerate((True, False, None),1):
                        assert (await sb.claim_tab(task["tab_id"]))["success"]
                        assert await js("document.visibilityState") == "hidden"
                        pages = (await sb.manage_tabs("list"))["tabs"]
                        if indexed is None:
                            assert await js("link.focus();document.activeElement===link")
                            result=await sb.press_key("Enter")
                        elif indexed:
                            link = next(t for t in (await sb.observe())["elements"] if t.get("href","").endswith("/review"))
                            result = await sb.interact_by_index(index=link["index"],action="click")
                        else:
                            result = await sb.click("#link span")
                        assert result["success"], result
                        for _ in range(30):
                            updated = (await sb.manage_tabs("list"))["tabs"]
                            matches = bc.popup_matches(updated, [t["id"] for t in pages], task["tab_id"], url+"/review")
                            if matches and matches[0]["url"] == url+"/review":
                                break
                            await asyncio.sleep(.1)
                        assert len(matches)==1 and matches[0]["url"] == url+"/review", updated
                        assert await js("clicks") == attempt
                        assert (await sb.manage_tabs("switch", target_id=matches[0]["id"]))["success"]
                        await sb._wait_for_page_ready()
                        value = "first" if indexed else "second"
                        assert (await sb.type_text("#item",value))["success"]
                        assert (await sb.click("#go"))["success"]
                        assert await js("document.querySelector('output').textContent") == value
                        assert await js("document.visibilityState") == "hidden"
                        sb.release_tab_claim()
                        assert (await sb.manage_tabs("switch",target_id=front["tab_id"]))["success"]
                        actual = await js("[document.visibilityState,document.activeElement.id,item.value,losses]")
                        assert actual == ["visible","item","draft",0], actual
                    done.set()
                    await writer
                    assert len(typed) >= 3
                    assert (await other.evaluate_js("[document.activeElement.id,item.value]"))["result"] == [
                        "item", "".join(typed)]
                    print("PASS background review links, foreground visibility and draft, second browser characters", len(typed))
                finally:
                    done.set()
                    try:
                        await writer
                    finally:
                        other.close()
                        sb.release_tab_claim()
                        bc.background.reset(token)
                return
            if "--accounts-only" in sys.argv:
                email = "riley@example.test"
                async def label(html):
                    applied = await sb.evaluate_js("document.body.innerHTML=" + json.dumps(html))
                    assert applied.get("result")==html, applied
                for path in ("/a", "/b"):
                    opened = await sb.find_or_open_site_tab(url + path, False)
                    assert opened["success"], opened
                    await label("<header>Signed in as riley@example.test</header>")
                before = await sb.manage_tabs("list")
                duplicate = await sb.find_tab(url, False, account=email)
                assert not duplicate["success"] and len(duplicate["matches"]) == 2, duplicate
                assert sb.active_tab_id == opened["tab_id"]
                await label("<header>Signed in as sam@example.test</header>")
                found = await sb.find_tab(url, False, account=email)
                assert found["account_verified"] and found["url"] == url + "/a", found
                for html in ("<main><header>Signed in as riley@example.test</header></main>",
                             "<header hidden>Signed in as riley@example.test</header>",
                             "<header>Signed in as riley@example.test</header><nav>Logged in as sam@example.test</nav>",
                             "<p>Shared with riley@example.test</p>"):
                    await label(html)
                    marker = await bc.visible_account(sb, sb.active_port(), {"id":found["tab_id"], "url":found["url"]})
                    assert marker == (None if "<nav>" in html else ""), (html,marker)
                    rejected = await sb.find_tab(url, False, account=email)
                    assert not rejected["success"] and not rejected["opened"], rejected
                async def identity(html):
                    await label(html)
                    return await bc.visible_account(sb,sb.active_port(),{"id":found["tab_id"],"url":found["url"]})
                for attr in ('style="opacity:0"', 'aria-hidden="true"', 'inert', 'style="display:none"'):
                    stale=f'<div {attr}>Signed in as riley@example.test</div>'
                    assert await identity(f'<header>{stale}<button>Profile</button></header>')=="",attr
                    assert await identity(f'<header>{stale}<div>Signed in as sam@example.test</div></header>')=="sam@example.test"
                assert await identity('<header>Signed in as <b>riley@example.test</b></header>')==email
                print("PASS invisible and inert child text cannot supply or override the active header account")
                control='<button aria-labelledby="kind who"><span id="kind">Account:</span></button>'
                who='<span id="who">riley@example.test</span>'
                assert await identity(f'<header>{control}{who}</header>')==email
                assert await identity(f'<header>{control}</header><main>{who}</main>')==""
                assert await identity(f'<header>{control}{who}{who}</header>')==""
                assert await identity(f'<header>{control}<div inert>{who}</div></header>')==""
                assert await identity(f'<header>{control}{who}<div>Signed in as sam@example.test</div></header>') is None
                print("PASS account button labels require visible references in the same header and no conflicting identity")
                described = ('<button aria-label="Profile" aria-describedby="kind who">Me</button>'
                             '<span id="kind">Current account</span>')
                assert await identity(f'<header>{described}{who}</header>')==email
                assert await identity(f'<header>{described}{who}{who}</header>')==""
                assert await identity(f'<header>{described}</header><main>{who}</main>')==""
                assert await identity(f'<header>{described}<div inert>{who}</div></header>')==""
                assert await identity(f'<header>{described}{who}</header>'.replace('Profile','Share with'))==""
                stale = described.replace('<button ', '<button aria-expanded="false" aria-description="Signed in as sam@example.test" ')
                named = described.replace('Profile','Account: sam@example.test')
                assert await identity(f'<header>{named}{who}</header>') is None
                assert await identity(f'<header>{stale}{who}</header>') is None
                assert await identity(f'<header>{stale}</header>')==""
                assert await identity(f'<header>{stale}{who}</header>'.replace('sam@example.test',email))==email
                await label('<header><div id="accountHost"></div></header>')
                shadow = "document.getElementById('accountHost').attachShadow({mode:'open'}).innerHTML="
                await sb.evaluate_js(shadow + json.dumps(described+who))
                assert await bc.visible_account(sb,sb.active_port(),{"id":found["tab_id"],"url":found["url"]})==email
                print("PASS referenced current account, stale descriptions, hidden and ambiguous identities")
                switcher = ('<header><button aria-controls="people" aria-label="Switch account" '
                            'aria-expanded="true" onclick="window.touched=true">Profile</button></header>')
                options = ('<div role="listbox" id="people"><span role="option" aria-selected="false" '
                           'aria-label="Account: sam@example.test">Sam</span>'
                           '<span role="option" aria-selected="true">riley@example.test</span></div>')
                assert await identity(switcher+options)==email
                assert await identity(switcher.replace("true","false")+options)==""
                assert await identity(switcher.replace("Switch account","Share with")+options)==""
                assert await identity(switcher+options.replace('aria-selected="false"','aria-selected="true"')) is None
                assert await identity(switcher+options.replace('aria-selected="true"','hidden aria-selected="true"')) is None
                assert await identity(switcher+options+options) is None
                assert await identity(switcher+options.replace('riley@example.test','riley@example.test sam@example.test')) is None
                closed = switcher.replace('aria-expanded="true"','aria-expanded="false" aria-description="Signed in as sam@example.test"')
                assert await identity(closed+options)=="sam@example.test"
                assert await identity(closed.replace('aria-expanded="false"','aria-expanded="true"')+options) is None
                assert await identity('<header><div role="menu"><button role="menuitemradio" aria-checked="false" '
                                      'aria-label="Account: riley@example.test">Signed in as riley@example.test</button></div></header>')==""
                assert (await sb.evaluate_js("window.touched===true"))["result"] is False
                print("PASS switcher uses one active identity, rejects conflicting or unrelated menus and never clicks")
                await label("<header>Signed in as sam@example.test</header><main>Shared with riley@example.test</main>")
                with patch.object(sb,"observe",side_effect=AssertionError("wrong profile observed")) as observed, \
                     patch.object(sb,"extract_clean_markdown",side_effect=AssertionError("wrong account read")) as read:
                    result=await sb.run_browser_mission("On this tab with my riley@example.test account, read the project.",
                                                        start_url="current", max_steps=2)
                    assert result["status"]=="needs_input" and result["final_answer"]==bc.ACCOUNT_STOP,result
                    observed.assert_not_called()
                    read.assert_not_called()
                print("PASS current tab with a mismatched account stops before planner observation")
                await label('<header><button aria-label="Account: riley@example.test">Profile</button></header>')
                assert (await sb.find_tab(url, False, account=email))["account_verified"]
                after = await sb.manage_tabs("list")
                def page_ids(snapshot):
                    return {t["id"] for t in snapshot["tabs"] if t["type"] == "page"}
                assert page_ids(after) == page_ids(before)
                assert sum(t["url"].startswith(url) for t in after["tabs"]) == 2
                parent = found["tab_id"]
                await label('<a id="edit" href="/editor" target="_blank" rel="noreferrer">Edit</a>')
                token = bc.background.set("Open the editor")
                try:
                    assert (await sb.click("#edit"))["success"]
                    candidates = await sb._popup_candidates(page_ids(after), parent, url+"/editor")
                    assert candidates and len(candidates)==1
                    child = candidates[0]
                    assert (await sb.manage_tabs("switch", target_id=child["id"]))["success"]
                    await sb._wait_for_page_ready()
                    await label("<header>Signed in as riley@example.test</header>")
                    assert await bc.account_matches(sb,port,child,email)
                    assert not await bc.account_matches(sb,port,child,email,referrer=url+"/a")
                    assert not await bc.account_matches(sb,port,child,email,referrer="")
                    print("PASS matching account cannot substitute for a missing referrer")
                finally:
                    bc.background.reset(token)
                print("PASS duplicate, conflicting, hidden and body labels, accessible marker, no new tabs")
                return
            if "--busy" in sys.argv:
                first = await sb.find_or_open_site_tab(url + "/keep", False)
                assert first["success"], first
                await sb.evaluate_js("item.value='unsaved'")
                before = {t["id"]: t["url"] for t in (await sb.manage_tabs("list"))["tabs"] if t["type"] == "page"}
                token = bc.background.set("Work in background")
                try:
                    result = await sb.find_or_open_site_tab(url + "/busy", False)
                    assert result["success"], result
                    after = {t["id"]: t["url"] for t in (await sb.manage_tabs("list"))["tabs"] if t["type"] == "page"}
                    assert after == {**before, result["tab_id"]: url + "/busy"} and result["tab_id"] not in before, (before, after)
                    assert result["title"] == "Ready" and result["url"] == url + "/busy"
                    assert (await sb.evaluate_js("!!document.querySelector('#ready')"))["result"]
                finally:
                    bc.background.reset(token)
                assert (await sb.manage_tabs("switch", target_id=first["tab_id"]))["success"]
                assert (await sb.evaluate_js("item.value"))["result"] == "unsaved"
                print("PASS one slow background document, confirmed target and preserved draft")
                return
            if "--loading-only" in sys.argv:
                for background in (False, True):
                    token = bc.background.set("Work in background" if background else None)
                    try:
                        opened = await sb.find_or_open_site_tab(url + "/slow", False)
                        assert opened.get("success"), opened
                        ready = await sb.evaluate_js("[location.pathname,document.title,!!document.querySelector('#ready')]")
                        assert ready.get("result") == ["/delayed", "Ready", True], (opened, ready)
                        assert opened["url"] == url+"/delayed" and opened["title"] == "Ready"
                        await sb.manage_tabs("close", target_id=opened["tab_id"])
                    finally:
                        bc.background.reset(token)
                print("PASS foreground and background tab creation wait for the redirected document and first control")
                keep = await sb.find_or_open_site_tab(url + "/keep", False)
                assert keep["success"]
                await sb.evaluate_js("item.value='unsaved'")
                waiting = asyncio.Event()
                original = sb._new_tab_document
                async def delayed(tab_id):
                    waiting.set()
                    return await original(tab_id)
                with patch.object(sb, "_new_tab_document", delayed):
                    pending = asyncio.create_task(sb.find_or_open_site_tab(url + "/slow", False))
                    await asyncio.wait_for(waiting.wait(), 5)
                    created = sb.active_tab_id
                    assert created != keep["tab_id"]
                    switched = await sb.manage_tabs("switch", target_id=keep["tab_id"])
                    assert switched["success"]
                    result = await pending
                assert not result["success"] and result["opened"] and not result["retryable"]
                assert result["tab_id"] == created and sb.active_tab_id == keep["tab_id"]
                assert sb.current_url == url + "/keep" and (await sb.evaluate_js("item.value"))["result"] == "unsaved"
                print("PASS interrupted load preserves the selected tab, its address and unsaved draft")
                return
            if "--dialogs-only" in sys.argv:
                async def page():
                    await sb.evaluate_js("""(() => {
                        document.body.innerHTML='<button id="ask">Prompt</button><button id="ok">Confirm</button>';
                        window.responses=[];
                        document.querySelector('#ask').onclick=()=>responses.push(prompt('Project name?'));
                        document.querySelector('#ok').onclick=()=>responses.push(confirm('Apply changes?'));
                    })()""")

                async def answer(selector):
                    result = await sb.click(selector)
                    assert result.get("success"), result.get("error")
                    return (await sb.evaluate_js("responses.splice(0)"))["result"]

                first = await sb.find_or_open_site_tab(url + "/first", False)
                await page()
                assert sb.set_next_dialog(True, "first only")["success"]
                other = await sb.find_or_open_site_tab(url + "/second", False)
                assert first["tab_id"] != other["tab_id"]
                await page()
                assert await answer("#ask") == [None], "prompt response reached a different tab"
                await sb.manage_tabs("switch", target_id=first["tab_id"])
                assert await answer("#ask") == [None], "old policy survived a tab switch"
                assert sb.set_next_dialog(True, "first only")["success"]
                assert await answer("#ask") == ["first only"]
                assert "first only" not in str(sb.last_dialog)
                assert await answer("#ask") == [None]
                print("PASS prompt text stays in its selected tab and applies once")
                assert sb.set_next_dialog(True)["success"]
                for tab in (other, first):
                    assert (await sb.manage_tabs("switch", target_id=tab["tab_id"]))["success"]
                assert await answer("#ok") == [False]
                assert sb.set_next_dialog(True)["success"]
                await sb.evaluate_js("history.pushState({}, '', '/next')")
                assert await answer("#ok") == [False], "same-tab route change reused a confirmation"
                assert sb.set_next_dialog(True)["success"]
                sb._next_dialog_policy["expires"] = 0
                assert await answer("#ok") == [False]
                from app.services import activity
                token = activity.origin.set("chat:original")
                try:
                    assert sb.set_next_dialog(True)["success"]
                finally:
                    activity.origin.reset(token)
                assert await answer("#ok") == [False]
                print("PASS tab round trip, in-page navigation, expiration and chat changes clear stale responses")
                assert sb.set_next_dialog(True, "not a confirmation")["success"]
                assert await answer("#ok") == [False]
                assert await answer("#ask") == [None]
                await sb.evaluate_js("history.pushState({}, '', '/outside')")
                stale = await sb.handle_dialog(accept=True)
                assert not stale["success"] and not stale.get("armed"), stale
                assert await answer("#ok") == [False]
                assert sb.set_next_dialog(True)["success"]
                await sb.navigate(url + "/replacement")
                await page()
                assert await answer("#ok") == [False], "navigation carried confirmation to a new page"
                assert (await sb.claim_tab(owner="one"))["success"]
                assert sb.set_next_dialog(True)["success"]
                sb.release_tab_claim()
                assert (await sb.claim_tab(owner="two"))["success"]
                assert await answer("#ok") == [False]
                sb.release_tab_claim()
                print("PASS wrong dialog type, changed page and changed task do not inherit confirmation")
                result = await sb.handle_dialog(accept=True)
                assert result.get("armed"), str(result)[:160]
                assert await answer("#ok") == [True]
                assert await answer("#ok") == [False]
                with patch.object(sb, "_get_active_tab_ws_url", side_effect=TimeoutError("tab lost")):
                    failed = await sb.handle_dialog(accept=True)
                    assert not failed["success"] and not failed.get("armed")
                assert await answer("#ok") == [False]
                print("PASS explicit dialog request arms once, connection failure never arms")
                return
            if "--overlays-only" in sys.argv:
                await sb.find_or_open_site_tab(url + "/overlay", False)
                async def inspect(expression):
                    return (await sb.evaluate_js(expression))["result"]

                await inspect("""(() => {
                    document.body.style.overflow = 'hidden';
                    document.body.innerHTML = `
                        <nav role="dialog"><a href="#wrong">Allowed Food Storage Containers</a>
                        <button>Directions when the road is closed</button></nav>
                        <button>Accept</button>
                        <div id="work-overlay" style="position:fixed;inset:0;z-index:9999">
                            <button>Continue</button><button>Close account</button>
                        </div>
                        <div class="cookie-banner" hidden><button>Reject all</button></div>`;
                    window.clicked = [];
                    document.addEventListener('click', e => clicked.push(e.composedPath()[0].textContent));
                })()""")
                result = await sb.dismiss_overlays()
                assert await inspect("[clicked, location.hash, !!document.querySelector('#work-overlay'), document.body.style.overflow]") == [[], "", True, "hidden"], result
                await inspect("""(() => {
                    document.querySelector('#work-overlay').remove();
                    document.body.insertAdjacentHTML('beforeend', `
                        <section class="cookie-banner" style="position:fixed;bottom:0;background:white">
                        We use cookies. <button>Accept all</button><button>Reject all</button>
                        <button onclick="this.parentElement.remove()">Close</button></section>`);
                })()""")
                assert (await sb.dismiss_overlays())["dismissed_count"] == 1
                assert await inspect("clicked") == ["Close"]
                await inspect("""(() => {
                    const shadow = document.body.appendChild(document.createElement('div')).attachShadow({mode:'open'});
                    shadow.innerHTML = `<aside role="dialog" style="position:fixed;top:0;background:white">
                        Subscribe to our newsletter <button>Continue</button>
                        <button onclick="this.parentElement.remove()">No thanks</button></aside>`;
                })()""")
                assert (await sb.dismiss_overlays())["dismissed_count"] == 1
                assert await inspect("clicked") == ["Close","No thanks"]
                assert (await sb.dismiss_overlays())["dismissed_count"] == 0
                print("PASS overlay handling preserves navigation, work dialogs and scrolling, closes visible notices only")
                await inspect("""(() => {
                    document.title = '';
                    document.body.innerHTML = '<input id="draft"><button id="confirm">Check</button>';
                    draft.focus();
                    draft.value='in progress';
                    window.events = [];
                    draft.onblur = () => events.push("blur");
                    document.onkeydown = e => events.push(e.key);
                    document.querySelector('#confirm').onclick=()=>events.push(window.confirm('Confirm change?'));
                })()""")
                send_recovery = sb._send_cdp
                captures = []
                async def no_paint(ws, method, *args, **kwargs):
                    if method=="Page.captureScreenshot":
                        captures.append(kwargs.get("timeout"))
                        raise TimeoutError()
                    return await send_recovery(ws, method, *args, **kwargs)
                with patch.object(sb, "_send_cdp", no_paint):
                    automatic = await sb.unstuck(capture=False)
                    assert automatic["success"] and not captures
                    sb.latest_screenshot_uri = "stale"
                    result = await sb.unstuck()
                    assert captures==[2] and result["success"] and result["screenshot_uri"] is None
                    assert sb.latest_screenshot_uri is None
                print("PASS automatic recovery skips capture and missing screenshot cannot abort recovery or reuse stale pixels")
                assert not result["unstuck"] and await inspect(
                    "[draft.value, document.activeElement.id, events, document.body.style.overflow]"
                ) == ["in progress","draft",[],"hidden"], result.get("message")
                await sb.click("#confirm")
                assert await inspect("events.at(-1)") is False
                sb.set_next_dialog(accept=True)
                await sb.click("#confirm")
                assert await inspect("events.at(-1)") is True
                await sb.click("#confirm")
                assert await inspect("events.at(-1)") is False
                print("PASS recovery preserves untitled drafts and focus, explicit confirmation applies once")
                return
            if "--replay-only" in sys.argv:
                from app.services.llm import llm_service
                await sb.find_or_open_site_tab(url + "/edit", False)
                await sb.evaluate_js("""(() => {
                    document.body.innerHTML='<button>Save draft</button><output></output>';
                    window.saves = 0;
                    document.querySelector("button").onclick = () => {
                        window.saves++;
                        document.querySelector("output").innerText="Receipt R-777";
                    };
                })()""")
                from urllib.parse import urlsplit
                await sb.evaluate_js("document.body.insertAdjacentHTML('beforeend','<textarea>original</textarea>')")
                original = await bc.form_stamp(sb,sb.active_port(),sb.active_tab_id,sb.current_url)
                assert original
                async def changed_while_thinking(**kwargs):
                    button = next(e for e in sb.indexed_elements if "Save draft" in e.get("text",""))
                    await sb.evaluate_js("document.querySelector('textarea').value='my changes'")
                    return {"content":json.dumps({"action":"click","index":button["index"]})}
                parts = urlsplit(sb.current_url)
                target = (sb.active_port(),sb.active_tab_id,(parts.scheme,parts.netloc),"me@example.test")
                with patch.object(llm_service,"chat_completion",changed_while_thinking), patch.object(bc,"account_matches",return_value=True):
                    result = await sb._run_browser_mission_unlocked("Save the draft and tell me the receipt number.",
                        start_url="current",account_target=target,return_form=original,return_url=sb.current_url,max_steps=3)
                assert result["status"]=="needs_input" and result["final_answer"]==bc.FORM_STOP, result["final_answer"]
                assert (await sb.evaluate_js("[window.saves,document.querySelector('textarea').value]"))["result"] == [0,"my changes"]
                print("PASS editing during planning stops a resumed save before dispatch")
                await sb.evaluate_js("document.querySelector('textarea').remove()")
                async def premature(**kwargs):
                    return {"content":json.dumps({"action":"finish", "answer":"Stopped. The draft was not saved."})}
                with patch.object(llm_service, "chat_completion", premature):
                    result = await sb.run_browser_mission("Name it Harbor, save the draft and report the receipt.",
                                                          start_url="current", max_steps=3)
                assert result["status"]=="needs_input" and "receipt" in result["final_answer"]
                assert result["verdict"]["reason"]=="missing_draft_receipt"
                assert (await sb.evaluate_js("window.saves"))["result"] == 0
                print("PASS premature finish cannot claim a draft receipt without a save")
                admission = ("I could not complete this: the dashboard renders only Home. "
                             "The receipt number could not be retrieved.")
                async def admitted_failure(**kwargs):
                    return {"content":json.dumps({"action":"finish", "answer":admission})}
                with patch.object(llm_service, "chat_completion", admitted_failure):
                    result = await sb.run_browser_mission("Get the weekly summary receipt number.",
                                                          start_url="current", max_steps=3)
                assert result["status"] == "incomplete", (result["status"], result["final_answer"])
                assert result["final_answer"] == admission
                assert result["steps"][-1]["status"] == "failed"
                assert result["verdict"]["reason"] == "reported_incomplete"
                assert not result["verdict"]["passed"]
                print("PASS explicit inability to complete a request cannot be marked done")
                from app.services.browser_sandbox import evaluate_mission_verdict
                for answer, expected in (
                    ("I couldn’t finish the request because sign-in is required.",False),
                    ("**I was unable to complete the task.**",False),
                    ("I could not complete this on the first attempt and still cannot.",False),
                    ("I could not finish at first, but the retry succeeded.",True),
                    ("I could not find any matching invoices.",True),
                    ("The page says the application is incomplete.",True),
                    ("I couldn't complete this at first, but then the receipt appeared.",True),
                    ("The report includes the phrase 'I could not complete this'.",True),
                ):
                    task = {"goal":"Check the page", "final_answer":answer,
                            "steps":[{"action":"navigate","status":"success","verified":"state-read"}]}
                    assert evaluate_mission_verdict(task, url)["passed"] is expected, answer
                print("PASS successful navigation does not override failure and negative search findings remain valid")
                decisions = []
                async def choose(**kwargs):
                    decisions.append(len(decisions))
                    button = next(e for e in sb.indexed_elements if "Save draft" in e.get("text",""))
                    actions = [{"action":"click", "index":button["index"]},
                               {"action":"navigate", "url":sb.current_url},
                               {"action":"click", "index":button["index"]},
                               {"action":"finish", "answer":"Draft saved with receipt R-777."}]
                    return {"content":json.dumps(actions[decisions[-1]])}
                with patch.object(llm_service, "chat_completion", choose):
                    result = await sb.run_browser_mission("Save the draft and tell me the receipt number.",
                                                          start_url="current", max_steps=6)
                assert result["status"]=="completed", (result["status"], str(result.get("final_answer"))[:260], decisions)
                assert (await sb.evaluate_js("window.saves"))["result"] == 1
                assert len(decisions)==4 and sum(s["status"]=="skipped" for s in result["steps"])==2
                print("PASS verified receipt survives attempted reload and repeated click, then finishes once")
                from app.services.llm import BrowserPlanExpired, EngineUnresponsive, StreamStalled
                request = "Save the draft and give me the receipt number"
                for goal, expected, error in (
                    (request + ".", "completed", BrowserPlanExpired()),
                    (request + " and check the inbox.", "needs_input", BrowserPlanExpired()),
                    ("Check the inbox first. " + request + ".", "needs_input", BrowserPlanExpired()),
                    ("Name the project Harbor, " + request + ".", "needs_input", BrowserPlanExpired()),
                    ("Could you please " + request + "?", "completed", EngineUnresponsive()),
                    ("Review the notes. " + request, "needs_input", EngineUnresponsive()),
                    ("Review the notes. " + request, "needs_input", StreamStalled(30)),
                ):
                    await sb.evaluate_js("window.saves=0; document.querySelector('output').innerText=''")
                    async def delayed_report(**kwargs):
                        if (await sb.evaluate_js("window.saves"))["result"]:
                            raise error
                        button = next(e for e in sb.indexed_elements if "Save draft" in e.get("text",""))
                        return {"content":json.dumps({"action":"click","index":button["index"]})}
                    with patch.object(llm_service, "chat_completion", delayed_report):
                        result = await sb.run_browser_mission(goal,
                                                              start_url="current", max_steps=5)
                    assert (await sb.evaluate_js("window.saves"))["result"] == 1
                    assert result["status"]==expected and "R-777" in result["final_answer"], result["final_answer"]
                    assert "retry" not in result["final_answer"].lower()
                    assert "nothing was submitted" not in result["final_answer"].lower()
                    print("PASS one verified write after",type(error).__name__,expected,goal)
            if "--replay-only" in sys.argv or "--lookup-only" in sys.argv:
                from app.services.llm import llm_service
                if "--lookup-only" in sys.argv:
                    await sb.find_or_open_site_tab(url + "/edit", False)
                decisions=[]
                await sb.evaluate_js("""(() => {
                    document.body.innerHTML = '<label>Order<input value="PINE-47"></label><button>Look up</button><output></output>';
                    window.lookups=0;
                    document.querySelector("button").onclick=()=>{
                        document.querySelector("output").innerText="Receipt L-77"+(++window.lookups);
                    };
                })()""")
                decisions.clear()
                async def lookup(**kwargs):
                    decisions.append(len(decisions))
                    button=next(e for e in sb.indexed_elements if "Look up" in e.get("text",""))
                    actions = [{"action":"click","index":button["index"]},
                               {"action":"wait","seconds":0.1},
                               {"action":"click","index":button["index"]},
                               {"action":"finish","answer":"Receipt L-771"}]
                    return {"content":json.dumps(actions[min(3,decisions[-1])])}
                with patch.object(llm_service,"chat_completion",lookup):
                    result = await sb.run_browser_mission("Look up PINE-47 and give me its receipt in plain text.",start_url="current",max_steps=6)
                observed = [(s["action"],s.get("lookup_receipt"),s["status"]) for s in result["steps"]]
                assert (await sb.evaluate_js("window.lookups"))["result"]==1, observed
                assert result["status"]=="completed" and "L-771" in result["final_answer"],(observed,result["final_answer"])
                assert any(s["status"]=="skipped" and "L-771" in s["reasoning"] for s in result["steps"]), observed
                print("PASS repeat lookup after waiting keeps one fresh receipt")
                decisions.clear()
                async def different_order(**kwargs):
                    decisions.append(len(decisions))
                    button=next(e for e in sb.indexed_elements if "Look up" in e.get("text",""))
                    if len(decisions)==2:
                        await sb.evaluate_js("document.querySelector('input').value='MAPLE-12'")
                    return {"content":json.dumps({"action":"click","index":button["index"]} if len(decisions)<3
                                                 else {"action":"finish","answer":"Receipts L-772 and L-773"})}
                with patch.object(llm_service,"chat_completion",different_order):
                    result = await sb.run_browser_mission("Look up PINE-47 and MAPLE-12 and give me each receipt.",
                                                          start_url="current",max_steps=5)
                assert (await sb.evaluate_js("window.lookups"))["result"]==3
                assert [s["lookup_receipt"] for s in result["steps"] if s.get("lookup_receipt")]==["L-772","L-773"]
                assert result["status"]=="completed"
                print("PASS a changed order in the same form gets a new lookup")
                decisions.clear()
                async def wrong_receipt(**kwargs):
                    decisions.append(len(decisions))
                    button=next(e for e in sb.indexed_elements if "Look up" in e.get("text",""))
                    return {"content":json.dumps({"action":"click","index":button["index"]} if len(decisions)==1
                                                 else {"action":"finish","answer":"Receipt L-7740"})}
                with patch.object(llm_service,"chat_completion",wrong_receipt):
                    result=await sb.run_browser_mission("Look up MAPLE-12 and report the receipt in plain text.",start_url="current",max_steps=4)
                assert result["status"]=="incomplete" and "L-774" in result["final_answer"] and "L-7740" not in result["final_answer"]
                assert (await sb.evaluate_js("window.lookups"))["result"]==4
                print("PASS incorrect receipt cannot claim success or trigger a repeat")
                decisions.clear()
                with patch.object(llm_service,"chat_completion",wrong_receipt):
                    result=await sb.run_browser_mission("Look up MAPLE-12 and report the receipt.",start_url="current",max_steps=4)
                assert result["status"]=="completed" and result["final_answer"]=="Receipt for MAPLE-12: L-775",result["final_answer"]
                assert len(decisions)==1 and (await sb.evaluate_js("window.lookups"))["result"]==5
                print("PASS finish a single verified lookup without another planner call")
                from app.services.browser_choice import InlineLookup
                assert (await sb.claim_tab(sb.active_tab_id))["success"]
                try:
                    reader=InlineLookup(sb,"MAPLE-12")
                    assert (await reader.read())[2]
                    await sb.evaluate_js("document.body.append(document.createElement('input'));true")
                    assert not (await reader.read())[2]
                    await sb.evaluate_js("document.body.lastChild.remove();document.querySelector('output').setAttribute('for','other');true")
                    assert not (await reader.read())[2]
                    print("PASS bare output rejects multiple fields and mismatched field association")
                finally:
                    sb.release_tab_claim()
                return
            first = await sb.find_or_open_site_tab(url + "/keep", False)
            home = await sb.find_or_open_site_tab(url + "/",False)
            assert home["success"]
            before = await sb.manage_tabs("list")
            lookup = await tools._execute_tool("browser_find_tab",{"site_or_url":url,"adopt_first":False})
            assert lookup["reused_existing_tab"] and lookup["tab_id"]==first["tab_id"],lookup
            miss = await sb.find_tab(url+"/absent",False)
            assert not miss["success"] and not miss["opened"]
            after = await sb.manage_tabs("list")
            # Chrome can load a New Tab iframe while the lookup runs.
            def page_map(snapshot):
                assert snapshot["success"]
                return {t["id"]:t["url"] for t in snapshot["tabs"] if t["type"]=="page"}
            assert page_map(before) == page_map(after), (before,after)
            second = await sb.find_or_open_site_tab(url + "/form?q=2", False)
            ambiguous = await sb.find_tab(url,False)
            assert not ambiguous["success"] and len(ambiguous["matches"])==2
            print("PASS real Chrome prefers work page, no duplicate on miss, ambiguous pages stay untouched")
            assert first["success"] and second["success"] and first["tab_id"] != second["tab_id"], (first, second)
            await sb._wait_for_page_ready()
            again = await sb.find_or_open_site_tab(url + "/form?q=2", False)
            assert again["reused_existing_tab"] and again["tab_id"] == second["tab_id"], again
            assert (await sb.type_text("#item", "Bluebird"))["success"]
            assert (await sb.click("#go"))["success"]
            ok = await run({"action": "wait", "target": "output"}, {"action": "extract", "name": "receipt"},
                           {"action": "assert", "expect": {"text_contains": "Bluebird"}})
            assert ok["success"] and "Bluebird" in ok["extracts"]["receipt"], ok
            from app.services.browser_sandbox import _element_sig, _match_element
            original = (await sb.observe())["elements"]
            button = next(e for e in original if e["text"] == "Preview")
            sig = _element_sig(button)
            assert (await sb.click("#add"))["success"]
            duplicate = await sb.interact_by_index(index=button["index"], action="click")
            assert not duplicate["success"] and "ambiguous" in duplicate["error"], duplicate
            updated = (await sb.observe())["elements"]
            assert len([e for e in updated if _element_sig(e) == sig]) == 2
            assert _match_element(updated, sig, button["index"]) is None
            assert (await sb.click("#remove"))["success"]
            missing = await sb.interact_by_index(index=button["index"], action="click")
            assert not missing["success"] and "Observe" in missing["error"], missing
            print("PASS real Chrome rejects duplicated and missing targets before dispatch")
            async def js(expression):
                return (await sb.evaluate_js(expression)).get("result")

            await js("""(() => {
                document.body.innerHTML = '<textarea>abc</textarea><select><option>A</option><option>B</option></select>'
                    + '<div contenteditable>note</div><span id=box></span><iframe></iframe>';
                box.attachShadow({mode:"open"}).innerHTML='<input type="checkbox">';
                document.querySelector('iframe').contentDocument.body.innerHTML='<input value="abc">';
            })()""")
            async def stamp():
                return await bc.form_stamp(sb,sb.active_port(),sb.active_tab_id,sb.current_url)
            original = await stamp()
            assert original and len(original)==64
            for edit in ["document.querySelector('textarea').value='other'",
                         "document.querySelector('select').selectedIndex=1",
                         "document.querySelector('[contenteditable]').textContent='updated'",
                         "box.shadowRoot.querySelector('input').checked=true",
                         "document.querySelector('iframe').contentDocument.querySelector('input').value='other'"]:
                await js(edit)
                current = await stamp()
                assert current and current!=original, edit
                original = current
            await js("document.body.insertAdjacentHTML('beforeend','<input type=password value=sample>')")
            assert await stamp() is None
            print("PASS form checks cover textarea, select, rich text, shadow DOM, iframe and sensitive fields")

            await js("""(() => {
                document.body.innerHTML = '<div style="width:300px;font:20px monospace"><span style="display:inline-block;width:218px"></span><a id="wrap" href="#wrap">Open Editor</a></div>';
                window.hits=[];
                document.querySelector("#wrap").onclick=e=>{e.preventDefault();hits.push(e.isTrusted)};
            })()""")
            assert await js("document.querySelector('#wrap').getClientRects().length") == 2
            assert (await sb.click("#wrap"))["success"]
            idx = next(e["index"] for e in (await sb.observe())["elements"] if "Editor" in e["text"])
            assert (await sb.interact_by_index(index=idx,action="click"))["success"]
            assert await js("hits") == [True,True]
            print("PASS wrapped links receive one trusted click by selector and by index")

            await js("""(() => {
                document.body.innerHTML = '<input id="trap"><input id="search"><div id="editor" contenteditable>old</div>'
                    + '<button id="send">Continue</button><button id="swap">Preview</button>'
                    + '<iframe srcdoc="<input id=nested>"></iframe><div id="host"></div>';
                host.attachShadow({mode:"open"}).innerHTML = '<button id="deep">Deep</button>';
                window.eventsSeen = [];
                document.addEventListener("keydown", e => eventsSeen.push(e.target.id + ":" + e.key));
                document.addEventListener("click", e => eventsSeen.push(e.composedPath()[0].id));
                document.querySelector("#search").oninput = () => trap.focus();
                swap.onmousemove = function(){ this.replaceWith(this.cloneNode(true)); };
            })()""")
            for by_number in (False, True):
                controls = (await sb.observe())["elements"]
                idx = next(e["index"] for e in controls if e["text"] == "Preview")
                await js("document.querySelector('#swap').onmousemove = function(){this.replaceWith(this.cloneNode(true))}")
                if by_number:
                    result = await sb.interact_by_index(index=idx, action="click")
                else:
                    result = await sb.click("#swap")
                assert result.get("retryable") is False, str(result)[:160]
                if by_number:
                    result = await sb.interact_by_index(selector="#search", action="type", text="query", press_enter=True)
                else:
                    result = await sb.type_text("#search", "query", press_enter=True)
                assert result.get("retryable") is False, str(result)[:160]
                assert await js("eventsSeen") == []
            print("PASS hover replacement and redirected Enter send zero events to substitute controls")
            await js("document.querySelector('#search').oninput = function(){this.value='changed'}")
            for method in (sb.type_text, lambda sel, text, **kw: sb.interact_by_index(
                    selector=sel, action="type", text=text, **kw)):
                result = await method("#search", "test", press_enter=True)
                assert result.get("retryable") is False and await js("eventsSeen") == []
            print("PASS altered field value blocks Enter on both action paths")
            await js("document.querySelector('#search').oninput = null")
            assert (await sb.type_text("#search", "test", press_enter=True))["success"]
            assert (await sb.type_text("#editor", "new"))["success"]
            assert (await sb.type_text("#editor", " content", clear_first=False))["success"]
            assert await js("editor.innerText") == "new content"
            assert (await sb.type_text("#nested", "frame", press_enter=True))["success"]
            assert await js("document.querySelector('iframe').contentDocument.querySelector('input').value") == "frame"
            assert (await sb.click("#deep"))["success"]
            assert await js("eventsSeen") == ["search:Enter", "deep"]
            print("PASS normal Enter, rich editor replace and append, same-origin frame and shadow DOM")
            await js("""(() => {
                window.batchClicks = 0;
                const form = document.createElement('form');
                form.id = 'batch';
                form.innerHTML = `<input id="other" name="otherCity"><input id="town" name="city">
                    <input id="zip"><input type="checkbox" checked id="agree">
                    <select id="country"><option>United Kingdom</option><option value="US">United States</option></select>
                    <button id="save">Save</button>`;
                form.onsubmit = e => {e.preventDefault(); window.batchClicks++};
                document.body.appendChild(form);
            })()""")
            fields = [{"name": "city", "value": "Cambridge"}, {"selector": "#zip", "value": "02139"}]
            partial = await sb.fill_form(fields + [{"selector": "#gone", "value": "missing"}], "#save")
            assert not partial["success"] and await js("batchClicks") == 0, "partial submission"
            await js("zip.oninput = () => setTimeout(() => town.value = '', 30)")
            drift = await sb.fill_form(fields, "#save")
            assert not drift["success"] and await js("batchClicks") == 0
            await js("zip.oninput = null")
            for target in ("#missing", "#batch button, #batch input"):
                assert not (await sb.fill_form(fields, target))["success"]
                assert await js("batchClicks") == 0
            await js("document.querySelector('#save').onfocus = () => town.value = 'reset'")
            assert not (await sb.fill_form(fields, "#save"))["success"]
            assert await js("batchClicks") == 0
            await js("document.querySelector('#save').onfocus = null")
            print("PASS partial, delayed reset, missing or ambiguous button and focus reset block submit")
            all_fields = fields + [{"selector": "#agree", "value": "false"},
                                   {"selector": "#country", "value": "United States"}]
            saved = await sb.fill_form(all_fields, "#save")
            assert await js("batchClicks") == 1 and saved["retryable"] is False
            assert saved["filled_summary"]["submitted"] and not saved["submit_verified"]
            assert await js("[other.value,town.value,agree.checked,country.value]") == ["", "Cambridge", False, "US"]
            from app.services.browser_run import run_browser_steps
            batch = {"action":"fill", "fields":fields, "submit_index":"#save"}
            for expect in ({}, {"typo":"ignored"}, {"value_equals":{}}, {"selector":"#save"}, {"selector":"#receiptAbsent"}):
                res = await run_browser_steps(sb, [{**batch, "expect":expect}])
                assert res["status"] == "incomplete", str(res)[:360]
            assert await js("batchClicks") == 2
            await js("document.querySelector('#save').onclick = () => document.querySelector('#batch').dataset.sent='yes'")
            res = await run_browser_steps(sb, [{**batch, "expect":{"selector":"#batch[data-sent=yes]"}}])
            assert res["status"] == "completed" and await js("batchClicks") == 3, str(res)[:360]
            print("PASS browser run requires a new receipt and never repeats an unconfirmed submit")
            await js("""document.querySelector('#save').onclick = () => setTimeout(() => {
                document.querySelector('#batch').dataset.late = 'yes';
            }, 3300)""")
            late = {**batch, "expect":{"selector":"#batch[data-late=yes]"}}
            res = await run_browser_steps(sb, [late])
            assert res["status"] == "completed" and await js("batchClicks") == 4, str(res)[:450]
            assert res["steps"][0]["attempts"][-1]["strategy"] == "receipt-read"
            print("PASS delayed form receipt confirmed in the original tab after exactly one click")
            await js("""zip.oninput = () => document.querySelector('#batch').dataset.draft='saved'""")
            res = await run_browser_steps(sb, [{**batch, "expect":{"selector":"#batch[data-draft=saved]"}}])
            assert res["status"] == "incomplete" and await js("batchClicks") == 4
            await js("""(() => {
                zip.oninput = null;
                const receipt = document.createElement('div');
                receipt.id = 'hiddenReceipt';
                receipt.hidden = true;
                receipt.innerText = 'Saved';
                document.querySelector('#batch').appendChild(receipt);
                document.querySelector('#save').onclick = () => {receipt.hidden = false};
            })()""")
            res = await run_browser_steps(sb, [{**batch, "expect":{"selector":"#hiddenReceipt"}}])
            assert res["status"] == "completed" and await js("batchClicks") == 5, str(res)[:450]
            print("PASS editing alone cannot confirm submission and a hidden receipt must become visible")
            await js("""(() => {
                const button = document.querySelector('#save');
                button.setAttribute('data-xod-idx', '901');
                button.onclick = () => setTimeout(() => {
                    document.querySelector('#batch').dataset.chat = 'confirmed';
                }, 2300);
            })()""")
            args = {"fields":fields, "submit_index":901}
            for extra in ({}, {"expect":{"text_contains":" "}}, {"expect":{"bogus":"success"}}):
                denied = await tools.execute_tool("browser_fill_form", {**args, **extra})
                assert denied.get("invalid_arguments") and await js("batchClicks") == 5, str(denied)[:260]
            args["expect"] = {"selector":"#batch[data-chat=confirmed]"}
            stale = await tools.execute_tool("browser_fill_form", args)
            assert not stale.get("submit_verified") and await js("batchClicks") == 5
            print("PASS fabricated submit index is not an observation")
            observed = await sb.observe()
            args["submit_index"] = next(e["index"] for e in observed["elements"] if e["text"] == "Save")
            result = await tools.execute_tool("browser_fill_form", args)
            assert result.get("submit_verified") and not result["retryable"], str(result)[:340]
            assert await js("batchClicks") == 6 and not sb.claimed_tab_id
            print("PASS chat form tool validates receipt arguments and verifies one delayed submission")
            await js("document.querySelector('#batch').remove(); eventsSeen.splice(2)")
            print("PASS exact field, checkbox false, option label and one dispatch without a receipt")
            original_cdp = sb._send_cdp
            async def lose_receipt(ws, method, params=None, **kwargs):
                data = await original_cdp(ws, method, params, **kwargs)
                if method == "Input.dispatchMouseEvent" and params["type"] == "mouseReleased":
                    raise TimeoutError("receipt lost after dispatch")
                return data
            with patch.object(sb, "_send_cdp", lose_receipt):
                from app.services.browser_run import run_browser_steps
                uncertain = await run_browser_steps(sb, [{"action":"click", "target":"button#send"}])
            assert uncertain["status"] == "incomplete" and uncertain["steps"][0]["retryable"] is False, str(uncertain)[:360]
            received = await js("eventsSeen")
            assert received == ["search:Enter", "deep", "send"], (received, str(uncertain)[:360])
            print("PASS lost click receipt never triggers a second dispatch")
            assert (await sb.manage_tabs("switch", target_id=first["tab_id"]))["success"]
            await js("item.focus();item.value='foreground draft'")
            token = bc.background.set("Continue in background")
            try:
                assert (await sb.claim_tab(second["tab_id"]))["success"]
                assert await js("document.visibilityState") == "hidden"
                async def no_preview(ws, method, params=None, **kwargs):
                    assert method != "Page.captureScreenshot", "Background action waited for a screenshot"
                    return await original_cdp(ws, method, params, **kwargs)
                with patch.object(sb, "_send_cdp", no_preview):
                    assert (await sb.type_text("#search", "background", press_enter=True))["success"]
                    assert (await sb.click("#send"))["success"]
                    assert sb.latest_screenshot_uri is None
                assert await js("document.visibilityState") == "hidden"
                assert await js("eventsSeen.slice(-2)") == ["search:Enter", "send"]
            finally:
                sb.release_tab_claim()
                bc.background.reset(token)
            token = bc.background.set("Inspect without activating")
            try:
                assert (await sb.manage_tabs("switch", target_id=first["tab_id"]))["success"]
                assert await js("[document.visibilityState,document.activeElement.id,item.value]") == [
                    "visible","item","foreground draft"]
            finally:
                bc.background.reset(token)
            print("PASS background typing, Enter and click preserve foreground tab, focus and draft")
            bad = await run({"action": "assert", "expect": {"title_contains": "missing"}},
                            {"action": "scroll"})
            assert not bad["success"] and len(bad["steps"]) == 1 and bad["next_tool"] == "browser_observe", bad
            assert not sb.claimed_tab_id
            assert (await sb.find_or_open_site_tab(url + "/keep", False))["tab_id"] == first["tab_id"]
            print("PASS real Chrome tab reuse, form entry, click, receipt, failed check, stop, release and original tab")
            duplicate = await sb.manage_tabs("close", target_title_contains="Test")
            assert not duplicate["success"] and "Multiple" in duplicate["error"], duplicate
            untouched = (await sb.manage_tabs("list"))["tabs"]
            assert {t["id"] for t in untouched} >= {first["tab_id"],second["tab_id"]}
            assert (await sb.manage_tabs("switch", target_id=second["tab_id"]))["success"]
            original_list = sb.manage_tabs
            reads = []
            async def external_close(action="list", **kw):
                if action == "list":
                    reads.append(1)
                    if len(reads) == 2:
                        # Model a real external close during planning, without notifying the runner.
                        await sb._devtools(f"http://127.0.0.1:{port}/json/close/{second['tab_id']}", 2)
                        for _ in range(30):
                            if all(t["id"] != second["tab_id"] for t in (await original_list("list"))["tabs"]):
                                break
                            await asyncio.sleep(.05)
                        else:
                            raise AssertionError("fixture failed to close the selected tab")
                        sb.release_tab_claim()
                        sb.active_tab_id = first["tab_id"]
                return await original_list(action, **kw)
            with patch.object(sb,"manage_tabs",external_close):
                stopped = await run_browser_steps(sb, [{"action":"type", "selector":"#item", "text":"misdirected"}])
            assert stopped["status"] == "incomplete" and stopped["steps"][0].get("retryable") is False, stopped
            assert await js("item.value") == "foreground draft"
            assert all(t["id"] != second["tab_id"] for t in (await original_list("list"))["tabs"])
            print("PASS duplicate tab title and external close leave the unrelated Chrome draft untouched")
            await js("""(() => {
                document.body.innerHTML = '<input id="resume" type="file"><input id="cover" type="file">';
                window.changes = [];
                document.addEventListener('change', e => changes.push(e.target.id));
            })()""")
            sample = Path(root) / "cover letter.txt"
            sample.write_text("local attachment", encoding="utf8")
            from app.services.browser_sandbox import _extract_explicit_file_path
            path = _extract_explicit_file_path({"path":"wrong.txt"}, f'Attach "{sample}" to the form.')
            assert path == str(sample)
            assert not _extract_explicit_file_path({"path":path}, "Attach my document")
            for selector in ("#missing", 500, "input[type=file]", None):
                assert not (await sb.upload_file([path], selector))["success"]
            assert await js("[resume.files.length, cover.files.length, changes]") == [0, 0, []]
            assert (await sb.upload_file([path], "#cover"))["success"]
            assert await js("[resume.files.length, cover.files[0].name, changes]") == [0, sample.name, ["cover"]]
            await js("cover.value='';cover.onchange=function(){this.value=''}")
            uncertain = await sb.upload_file([path], "#cover")
            assert not uncertain["success"] and uncertain.get("outcome") == "UNKNOWN"
            print("PASS Windows attachment path, exact file field, one change event and rejected attachment")
            assert (await sb.claim_tab(first["tab_id"]))["success"]
            try:
                await js("cover.onchange=null;changes=[]")
                receipts = []
                assert (await sb.upload_file([path], "#cover", receipts=receipts))["success"]
                assert not await sb._attachment_problem(receipts)
                assert not (await sb.upload_file([path], "#cover", receipts=receipts))["success"]
                assert await js("changes") == ["cover"]
                await js("cover.setCustomValidity('invalid')")
                assert await sb._attachment_problem(receipts)
                await js("cover.setCustomValidity('');cover.replaceWith(cover.cloneNode())")
                assert await sb._attachment_problem(receipts)
                print("PASS attachment recheck rejects duplicates, delayed invalidation and replaced nodes")
                from app.services.browser_sandbox import _document_pair
                resume_path = Path(root) / "Candidate B.txt"
                resume_path.write_bytes(b"sample")
                pair_goal = f'Attach "{sample}" as my cover letter and "{resume_path}" as my résumé.'
                assert _document_pair(pair_goal) == {"letter":path,"resume":str(resume_path)}
                assert not _document_pair(pair_goal.replace("as my cover letter", "as references"))
                await js("""document.body.innerHTML='<form><label for=cover>Cover letter</label>'
                    + '<input type=file id=cover><input type=file id=resume aria-label="CV"></form>'; changes=[]""")
                receipts = []
                async def attach_letter(selector):
                    return await sb.upload_file([path], selector, receipts=receipts, role="letter")
                assert not (await attach_letter("#resume"))["success"]
                await js("""resume.insertAdjacentHTML("afterend",'<input type=file id=extra aria-label="Résumé">')""")
                assert not (await attach_letter("#cover"))["success"]
                assert await js("changes") == []
                await js("extra.remove()")
                assert (await attach_letter("#cover"))["success"]
                assert await js("changes") == ["cover"]
                await js("document.querySelector('label').textContent='References'")
                assert await sb._attachment_problem(receipts)
                print("PASS reversed document roles, duplicate fields and relabeling after attachment")
            finally:
                sb.release_tab_claim()
    finally:
        sb.close()
        server.shutdown()
        server.server_close()


async def account_read_recovery():
    from unittest.mock import AsyncMock, MagicMock
    frame = {"frameTree": {"frame": {"id": "f", "loaderId": "one"}}}
    other = {"frameTree": {"frame": {"id": "f", "loaderId": "two"}}}
    world = {"executionContextId": 1}
    empty = {"result": {"value": ""}}
    pending = {"result": {"value": None}}
    conflict = {"result": {"value": False}}
    for replies, expected in [
        ([frame, world, pending, frame, world, empty], ""),
        ([TimeoutError(), frame, world, empty], ""),
        ([frame, world, conflict], None),
        ([frame, world, pending, other], None),
        ([TimeoutError(), TimeoutError()], None),
    ]:
        sb = MagicMock()
        sb._send_cdp = AsyncMock(side_effect=replies)
        with patch("websockets.connect") as connect:
            assert await bc.visible_account(sb, 1234, page("https://test.invalid")) == expected
            assert sb._send_cdp.await_count == len(replies)
            assert connect.call_count == (1 if len(replies) == 3 else 2)
    print("PASS transient account reads retry once, conflicts and replaced documents stop")
    sb = MagicMock()
    sb._send_cdp = AsyncMock(side_effect=[frame, world, TimeoutError(), frame, world, empty])
    with patch("websockets.connect"):
        assert await bc.visible_account(sb, 1234, page("https://test.invalid"),
                                        referrer="https://start.invalid/") == ""
    reads = [call for call in sb._send_cdp.await_args_list if call.args[1] == "Runtime.evaluate"]
    assert len(reads) == 2 and reads[1].kwargs["timeout"] > reads[0].kwargs["timeout"]
    assert all(call.args[2]["expression"].count("document.referrer ===") == 1 for call in reads)
    print("PASS retry gets more time while keeping exactly one referrer check")


async def planner_deadlines():
    from app.services import llm
    from unittest.mock import AsyncMock
    timeout = asyncio.timeout
    waits, cancelled = [], []
    async def stalled(*args, **kwargs):
        try:
            await asyncio.Event().wait()
        finally:
            cancelled.append(True)
    client = AsyncMock()
    client.post.side_effect = stalled
    def shorten(seconds):
        waits.append(seconds)
        return timeout(.01)
    with patch.object(asyncio, "timeout", shorten):
        for think in (False, None):
            try:
                await llm._planner_response(client, "test", {}, {}, {"provider":"fireworks"}, "browser_step", think)
            except TimeoutError:
                pass
            else:
                raise AssertionError("stalled plan survived deadline")
        client.post.side_effect = None
        client.post.return_value = "ok"
        for provider, task in (("fireworks","chat"), ("custom","browser_step")):
            assert await llm._planner_response(client, "test", {}, {}, {"provider":provider}, task, False) == "ok"
    assert waits == [30,60] and cancelled == [True,True]
    print("PASS Fireworks browser deadlines cancel stalled plans and leave other tasks unchanged")


def direct_write_replies():
    from types import SimpleNamespace
    w = bc.WriteRequestWatch(SimpleNamespace(claimed_tab_id="a",active_port=lambda:1,claim_owner="test"))
    for payload in ({"success":False},{"ok":False},{"status":"REJECTED"},
                    {"errors":[{"message":"example"}]},{"error":"conflict"}):
        w.failure=None
        w.read_status(None, {"body":json.dumps(payload)})
        assert w.failure=="a server-reported write failure"
    for body in ('{"success":true,"errors":[]}', '{"ok":true}', '{"ok":false,"ok":true}',
                 '{"data":{"error":"historical"}}', '[]', 'bad json', ' '*16384+'{"ok":false}'):
        w.failure=None
        w.read_status(None, {"body":body})
        assert w.failure is None
    w.failure=w.REPEATED
    w.read_status(None, {"body":'{"ok":false}'})
    assert w.failure==w.REPEATED
    print("PASS direct JSON write failures veto success without overriding duplicate detection")
    for status in ("queued","Accepted","running","processing","PENDING","in_progress"):
        w.failure=None
        reply={"body":json.dumps({"status":status,"success":True})}
        w.read_status(None,reply,tracked=True)
        assert w.failure is None
        w.read_status(None,reply)
        assert w.failure==w.QUEUED
    for flag in ("ok","success"):
        w.jobs={"job"}
        w.failure=None
        w.read_status("job",{"body":json.dumps({"status":"completed",flag:False})})
        assert w.jobs and w.failure=="a failed background job"
    print("PASS incomplete write responses need a matching poll and contradictory completion flags veto success")


def buffered_acknowledgement():
    import base64
    from types import SimpleNamespace
    def check(*, original=True, frame="a", path="save", payload=False, length="2", raw=b"ok", late=None):
        w = bc.WriteRequestWatch(SimpleNamespace(claimed_tab_id="a", active_port=lambda: 1, claim_owner="test"))
        w.writes, w.jobs, w.finished_targets = set(), set(), set()
        w.write_targets, w.pending, w.buffer_limits, w.ack_candidates = {}, {}, {}, {}
        w.polls = {}
        w.failure = w.buffered_ack = None
        def emit(name, key, **data):
            return w.observe(dict(method="Network."+name, params=dict(requestId=key, **data)))
        if original:
            emit("requestWillBeSent","1",frameId="a",type="Fetch",request=dict(
                method="POST",url="https://example.test/save",hasPostData=True,postData="draft"))
            emit("responseReceived","1",response=dict(status=200))
            emit("loadingFinished","1")
        emit("requestWillBeSent","2",frameId=frame,type="Fetch",request=dict(
            method="POST",url="https://example.test/"+path+"?confirm",hasPostData=payload))
        emit("responseReceived","2",response=dict(status=200,mimeType="text/plain",protocol="http/1.0",
             headers={"Content-Length":length} if length else {}))
        emit("dataReceived","2",dataLength=len(raw))
        for candidate in w.buffered_candidates():
            w.read_buffer(*candidate, dict(bufferedData=base64.b64encode(raw).decode()))
        if late:
            emit(late,"2",dataLength=1)
        return not w.pending and not w.failure
    assert check() and check(length=None)
    assert not check(original=False) and not check(frame="b") and not check(path="other")
    assert not check(payload=True) and not check(length="3") and not check(raw=b"no")
    assert not check(raw=b"ok failed") and not check(raw=b"o",length=None)
    assert not check(late="loadingFailed") and not check(late="dataReceived")
    print("PASS empty acknowledgements require an earlier write, matching page and intact result")


def buffered_jobs():
    import base64
    from types import SimpleNamespace
    watch = bc.WriteRequestWatch(SimpleNamespace(claimed_tab_id="a", active_port=lambda: 1, claim_owner="test"))
    url = "https://example.test/job"
    job = watch.status_key("f", url)
    complete = b'{"status":"completed"}'
    def check(raw=complete, headers=None, protocol="http/1.0", *, extra=False, late=False):
        watch.pending = {}
        watch.jobs, watch.failure, watch.buffer_limits = {job}, None, {}
        watch.polls = {"p": (job, None)}
        watch.observe_poll({"method":"Network.responseReceived"}, "p", dict(frameId="f", response=dict(
            url=url, status=200, mimeType="application/json", headers=headers or {}, protocol=protocol)))
        watch.observe_poll({"method":"Network.dataReceived"}, "p", dict(dataLength=len(raw)))
        if extra:
            watch.polls["q"] = (job, None)
        for key, target, size in watch.buffered_candidates():
            if late:
                watch.observe_poll({"method":"Network.loadingFailed"}, key, {})
            watch.read_buffer(key, target, size, dict(bufferedData=base64.b64encode(raw).decode()))
        return not watch.jobs and not watch.failure
    assert check() and check(headers={"Content-Length":str(len(complete))}, protocol="h2")
    assert not check(protocol="h2") and not check(extra=True) and not check(late=True)
    for header in ({"Content-Length":"99"}, {"Transfer-Encoding":"chunked"}, {"Content-Encoding":"gzip"}):
        assert not check(headers=header)
    for payload in (complete[:-1], complete + b'{}', b'{"status":"failed","status":"completed"}',
                    b'{"status":"completed","errors":["failed"]}', b'{"status":"completed","success":false}',
                    b'{"status":"completed","value":NaN}', b'{"status":"running"}', b'{"status":"failed"}', complete + b' ' * 16384):
        assert not check(payload)
    print("PASS unread job results require one matching bounded JSON object without failure or ambiguity")


async def job_wait_bounds():
    from types import SimpleNamespace
    class Page:
        def __init__(self):
            self.events=asyncio.Queue()
        async def send(self, message):
            self.events.put_nowait(json.dumps({"id":json.loads(message)["id"],"result":{}}))
        async def recv(self):
            return await self.events.get()

    for case in ("late-error","duplicate","cancel","silent","rejected","handoff-page"):
        browser=SimpleNamespace(active_tab_id="a",claimed_tab_id="a",active_port=lambda:1,
                                claim_owner="mine",_mission_steers=[])
        watch=bc.WriteRequestWatch(browser)
        watch.ws=Page()
        watch.pending,watch.polls,watch.ack_candidates={},{},{}
        watch.jobs,watch.failure,watch.buffered_ack=set(),None,None
        watch.seen=False
        watch.writes,watch.write_targets,watch.finished_targets=set(),{},set()
        stopped=asyncio.Event()
        async def read():
            try:
                if case=="late-error":
                    return ("saved","Saved")
                if case=="rejected":
                    return ("rejected","Save failed")
                if case=="silent":
                    await asyncio.sleep(.15)
                    return None
                await asyncio.sleep(5)
            finally:
                stopped.set()
        async def feed():
            await asyncio.sleep(.18)
            def emit(kind,key,**data):
                watch.ws.events.put_nowait(json.dumps({"method":"Network."+kind,
                    "params":{"requestId":key,"frameId":"frame",**data}}))
            if case in ("late-error","duplicate"):
                req={"method":"POST","url":"https://example.org/save","postData":"draft"}
                emit("requestWillBeSent","one",type="Fetch",request=req)
                if case=="duplicate":
                    emit("requestWillBeSent","two",type="Fetch",request=req)
                else:
                    emit("responseReceived","one",response={"status":409})
            elif case=="handoff-page":
                browser.claim_owner="other"
            elif case=="cancel":
                waiter.cancel()
        waiter=asyncio.create_task(watch.watch_receipt(read(),1,2))
        feeder=asyncio.create_task(feed())
        try:
            try:
                receipt,issue=await asyncio.wait_for(waiter,1.5)
            except asyncio.CancelledError:
                assert case=="cancel" and waiter.cancelled()
            else:
                if case=="late-error":
                    assert receipt and issue=="HTTP 409",(receipt,issue)
                elif case=="duplicate":
                    assert not receipt and issue==watch.REPEATED
                elif case=="handoff-page":
                    assert not receipt and issue
                elif case=="rejected":
                    assert receipt[0]=="rejected" and not issue
                else:
                    assert case=="silent" and not receipt and not issue
            assert stopped.is_set()
            print("PASS parallel receipt",case)
        finally:
            feeder.cancel()
            await asyncio.gather(feeder,return_exceptions=True)

    for case in ("idle","unrelated","cap","steer","handoff","renew-once","renew-cap"):
        browser=SimpleNamespace(active_tab_id="a",claimed_tab_id="a",active_port=lambda:1,
                                claim_owner="mine",_mission_steers=[])
        watch=bc.WriteRequestWatch(browser)
        watch.ws=Page()
        watch.pending,watch.polls,watch.ack_candidates={},{},{}
        watch.jobs,watch.failure,watch.buffered_ack={"job"},None,None
        watch.seen=True
        async def updates():
            await asyncio.sleep(.04)
            if case=="steer":
                browser._mission_steers.append("stop")
            elif case=="handoff":
                browser.claim_owner="other"
            elif case!="idle":
                while True:
                    watch.read_status("other" if case=="unrelated" else "job",{"body":'{"status":"running"}'})
                    watch.ws.events.put_nowait("{}")
                    if case.startswith("renew"):
                        return
                    await asyncio.sleep(.04)
        task=asyncio.create_task(updates())
        try:
            idle=3 if case in ("steer","handoff") else .2
            limit=.45 if case in ("cap","renew-cap") else 4
            start=asyncio.get_running_loop().time()
            result=await asyncio.wait_for(watch.settle(idle,job_timeout=limit,progress_window=.8),1.5)
            elapsed=asyncio.get_running_loop().time()-start
            assert result==watch.QUEUED,(case,result)
            if case in ("cap","renew-cap"):
                assert .35<elapsed<.75,(case,elapsed)
            if case=="renew-once":
                assert .75<elapsed<1.4,(case,elapsed)
            if case in ("idle","unrelated"):
                assert elapsed<.7,(case,elapsed)
            print("PASS bounded job wait",case,round(elapsed,2))
        finally:
            task.cancel()
            await asyncio.gather(task,return_exceptions=True)


async def main():
    if "--job-waits" in sys.argv:
        await job_wait_bounds()
    buffered_jobs()
    direct_write_replies()
    buffered_acknowledgement()
    from app.services.browser_sandbox import evaluate_mission_verdict
    for partial in ({"verified": "read-back"}, {"save_verified": True}, {"new_receipt": "AB1234"}):
        steps = [{"action": "press_key", "status": "success", **partial},
                 {"action": "click", "status": "failed"}]
        verdict = evaluate_mission_verdict({"steps": steps}, "https://example.test/draft")
        assert not verdict["passed"] and verdict["reason"] == "no_verified_mutation", verdict
    print("PASS ordinary keys and incomplete save evidence cannot mask a failed click")
    await planner_deadlines()
    await account_read_recovery()
    await checks()
    if "--live" in sys.argv:
        await live()


if __name__ == "__main__":
    try:
        asyncio.run(main())
    finally:
        # Wait for the executor and its thread-local DB readers to exit before
        # cleaning up. Chrome children may also briefly hold files on Windows.
        import gc
        import time
        from app.services import storage
        storage._close_settings_reader()
        gc.collect()
        for delay in (0, .25, .75, 1.5, 3):
            time.sleep(delay)
            sandbox_dir.cleanup()
            if not Path(root).exists():
                print("PASS temporary browser profile removed")
                break
        else:
            print("WARNING temporary profile remained locked:", root, file=sys.stderr)
