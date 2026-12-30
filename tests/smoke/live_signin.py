"""Chat-level handoff on a public practice site. Only the fixture enters its demo values."""
import asyncio
from contextlib import closing
import json
import os
from pathlib import Path
import sys
import socket
import subprocess
import websockets
import tempfile
from unittest.mock import patch
import httpx
from demo_login import fill_demo
from app.services import browser_sandbox as bs,storage,llm
from app.services.browser_run import run_browser_steps


async def restart_chrome(sb, folder, url, selector=None):
    """Close only the disposable sandbox, then ask Chrome to restore its own session."""
    process=sb.proc
    args=process.args
    assert process.poll() is None and "--headless=new" in args and "--user-data-dir="+folder in args
    assert "--xod-sandbox-instance=1" in args and folder==sb.sandbox_data_dir
    info=await sb.identify_chrome(sb.active_port())
    assert info["pid"]==process.pid and info["kind"]=="xod_sandbox"
    address=f"http://127.0.0.1:{sb.active_port()}/json"
    version=json.loads(await sb._devtools(address+"/version"))
    async with websockets.connect(version["webSocketDebuggerUrl"]) as ws:
        await ws.send(json.dumps(dict(id=1,method="Browser.close")))
    await asyncio.to_thread(process.wait,timeout=10)
    sb.proc=subprocess.Popen([*args,"--restore-last-session"],stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
    assert process.pid!=sb.proc.pid
    for _ in range(100):
        assert sb.proc.poll() is None
        if await asyncio.to_thread(sb._probe_devtools,.5)=="ready":
            tabs=json.loads(await sb._devtools(address))
            restored=[t for t in tabs if t["type"]=="page" and t["url"]==url]
            if len(restored)==1:
                tab=restored[0]["id"]
                assert (await sb.manage_tabs("switch",target_id=tab))["success"]
                selector=selector or ("#login" if url.endswith("/login") else "a[href$='/logout']")
                if (await sb.evaluate_js("document.readyState==='complete' && !!document.querySelector("+json.dumps(selector)+")")).get("result"):
                    print("PASS Chrome process replaced",process.pid,sb.proc.pid,flush=True)
                    return tab
        await asyncio.sleep(.15)
    raise AssertionError("Chrome did not restore the practice tab")


async def verify_logout(sb,tab,site):
    # A browser restart could discard the session and give a false positive.
    # Keep one connection to the original target for logout and the recheck.
    assert sb.proc.poll() is None and sb.active_tab_id==tab
    async with websockets.connect(f"ws://127.0.0.1:{sb.active_port()}/devtools/page/{tab}") as ws:
        for path in ("/logout","/secure"):
            result=await sb._send_cdp(ws,"Page.navigate",{"url":site+path},timeout=35)
            assert result.get("loaderId") and not result.get("errorText")
            for _ in range(150):
                frame=(await sb._send_cdp(ws,"Page.getFrameTree"))["frameTree"]["frame"]
                if frame.get("loaderId")==result["loaderId"] and frame.get("url")==site+"/login":
                    ready=await sb._send_cdp(ws,"Runtime.evaluate",{"expression":
                        "document.readyState==='complete' && !!document.querySelector('form#login')"})
                    if ready["result"].get("value") is True:
                        break
                await asyncio.sleep(.1)
            else:
                raise AssertionError(f"Demo logout failed on {path}")
    print("PASS logout and protected-page redirect verified on one connection",flush=True)


async def exercise(app):
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as folder:
        with socket.socket() as s:
            s.bind(("127.0.0.1",0))
            sb=bs.BrowserSandboxService(port=s.getsockname()[1],data_dir=folder)
        site="https://the-internet.herokuapp.com"
        sid=storage.create_session("Practice site")["id"]
        original=llm.llm_service.chat_completion
        planned=[]
        attempts=[]
        async def checked(**kwargs):
            attempts.append(kwargs.get("task"))
            assert sb.current_url==site+"/secure" and sb.active_tab_id==tab
            assert "subheader em" not in str(kwargs["messages"])
            result=await original(**kwargs)
            assert result["_provider"]=="underkeel"
            planned.append(kwargs.get("task"))
            return result
        async def reject_stream(*args, **kwargs):
            attempts.append("unexpected stream")
            raise AssertionError("A sign-in update must not start a new model task")
        async def send(prompt, session=sid):
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),base_url="http://127.0.0.1") as client:
                response=await asyncio.wait_for(client.post("/api/chat",json={"session_id":session,
                    "messages":[{"role":"user","content":prompt}]}),180)
                response.raise_for_status()
            last=storage.get_session_messages(session)[-1]["content"]
            print("Chat status",(sb.latest_mission or {}).get("status"),last[:132],flush=True)
            return last
        tab=None
        try:
            with patch.object(bs,"browser_sandbox_service",sb),patch.object(bs,"load_user_profile",return_value={}), \
                 patch.object(bs.credential_vault,"describe_login",return_value=None), \
                 patch.object(llm.LLMService, "stream_chat_completion", reject_stream), \
                 patch.object(llm.llm_service,"chat_completion",checked):
                result=await send("Go to https://the-internet.herokuapp.com/secure and tell me the main heading on the page.")
                assert sb.current_url==site+"/login" and "sign in" in result.lower() and not planned
                assert sb.latest_mission.get("signin_return")
                tab=sb.active_tab_id
                print("PASS chat stopped at login without model inference",flush=True)
                restart = "--restart-signin" in sys.argv
                if restart:
                    with closing(storage.get_db_connection()) as db:
                        saved = db.execute("SELECT * FROM chat_signin_wait WHERE session_id=?", (sid,)).fetchone()
                        assert saved and saved["tab"]==tab and "https" not in str(dict(saved))
                if not restart or "--early" in sys.argv:
                    assert "original tab" in await send("Continue")
                    print("PASS premature continuation stayed at login",flush=True)
                assert not attempts
                if "--restart-chrome" in sys.argv or "--after-login" in sys.argv:
                    key=(await sb.evaluate_js("navigation.currentEntry.key"))["result"]
                if "--restart-chrome" in sys.argv:
                    old=tab
                    tab=await restart_chrome(sb,folder,site+"/login")
                    assert tab!=old
                    assert key and key==(await sb.evaluate_js("navigation.currentEntry.key"))["result"]
                if "--two-logins" in sys.argv:
                    other = storage.create_session("Second sign-in")["id"]
                    answer = await send("Go to https://the-internet.herokuapp.com/secure and tell me the page title.", other)
                    side = sb.active_tab_id
                    assert "sign in" in answer.lower() and side != tab and sb.current_url == site+"/login"
                    assert sb.latest_mission.get("signin_return") and not attempts
                    with closing(storage.get_db_connection()) as db:
                        assert dict(db.execute("SELECT session_id,tab FROM chat_signin_wait")) == {sid:tab,other:side}
                    print("PASS two chats paused on distinct login tabs", flush=True)
                    if "--retry-first" in sys.argv:
                        assert "original tab" in await send("Continue")
                        assert sb.active_tab_id == side and not attempts
                    assert (await sb.manage_tabs("switch", target_id=tab))["success"]
                if "--second-task" in sys.argv:
                    other = storage.create_session("Independent browser task")["id"]
                    url, heading = (("https://docs.python.org/3.12/library/graphlib.html", "graphlib") if "--external" in sys.argv
                                    else (site + "/checkboxes", "checkboxes"))
                    other_started = asyncio.get_running_loop().time()
                    answer = await send(f"Go to {url} and tell me the main heading on the page.", other)
                    elapsed = asyncio.get_running_loop().time()-other_started
                    print("Second task seconds", round(elapsed,2), flush=True)
                    assert elapsed < 30, "Waited for the previous browser grant to expire"
                    assert heading in answer.lower() and sb.latest_mission["status"] == "completed", answer[:160]
                    assert sb.current_url == url and sb.latest_mission["verified_read"] == "labels"
                    assert sb.latest_mission["chat_owner"] == other and not attempts and not sb.claimed_tab_id
                    side = sb.active_tab_id
                    pages = (await sb.manage_tabs("list"))["tabs"]
                    assert side != tab and any(t["id"] == tab and t["url"] == site+"/login" for t in pages), "Second task replaced login tab"
                    assert (await sb.manage_tabs("switch", target_id=tab))["success"]
                    print("PASS second chat read live heading without replacing sign-in tab", flush=True)
                await fill_demo(sb)
                step=await run_browser_steps(sb,[dict(action="click",target="button[type=submit]",once=True,
                    expect={"url_contains":"/secure"})],owner="practice",max_recoveries=0)
                assert step["status"]=="completed" and sb.current_url==site+"/secure"
                if "--two-logins" in sys.argv:
                    try:
                        assert (await sb.manage_tabs("switch", target_id=side))["success"]
                        # The demo profile now has a session. Return the second
                        # login tab to the identical requested URL as well.
                        await sb.navigate(site+"/secure")
                        assert sb.current_url == site+"/secure"
                        expected = [(sid,tab,"secure area"), (other,side,"the internet")]
                        if "--reverse" in sys.argv:
                            expected.reverse()
                            assert (await sb.manage_tabs("switch", target_id=tab))["success"]
                        if "--cancel-one" in sys.argv:
                            cancelled, untouched, _ = expected.pop()
                            assert "cancel" in (await send("Don't continue", cancelled)).lower()
                            assert "cancel" in (await send("Continue", cancelled)).lower()
                            assert sb.active_tab_id == untouched and not attempts
                            with closing(storage.get_db_connection()) as db:
                                assert dict(db.execute("SELECT session_id,tab FROM chat_signin_wait")) == {
                                    expected[0][0]:expected[0][1]}
                            print("PASS cancellation preserved the other login", flush=True)
                        concurrent = "--simultaneous" in sys.argv
                        if concurrent:
                            started = asyncio.get_running_loop().time()
                            results = await asyncio.gather(*(send("I'm signed in now", k) for k,_,_ in expected))
                            elapsed = asyncio.get_running_loop().time()-started
                            print("Concurrent resumes", round(elapsed,2), flush=True)
                            assert elapsed < 30
                        for i, (owner, original_tab, label) in enumerate(expected):
                            result = results[i] if concurrent else await send("I'm signed in now", owner)
                            assert label in result.lower(), result[:150]
                            if not concurrent:
                                assert sb.active_tab_id == original_tab and sb.current_url == site+"/secure"
                            events = storage.get_session_messages(owner)[-1]["tool_events"]
                            report, = [e["data"] for e in events if e.get("type") == "tool_result" and e.get("name") == "browser_run_mission"]
                            assert report["chat_owner"] == owner and report["tab_id"] == original_tab
                            assert report["status"] == "completed" and report["verified_read"] == "labels"
                            assert not attempts and not sb.claimed_tab_id
                            with closing(storage.get_db_connection()) as db:
                                remaining = dict(db.execute("SELECT session_id,tab FROM chat_signin_wait"))
                                assert remaining == ({} if concurrent else {k:t for k,t,_ in expected[i+1:]})
                            print("PASS resumed only the requested chat and tab", label, flush=True)
                        pages = (await sb.manage_tabs("list"))["tabs"]
                        assert {t["id"]:t["url"] for t in pages if t["type"]=="page"} == {tab:site+"/secure",side:site+"/secure"}
                    finally:
                        assert (await sb.manage_tabs("switch", target_id=tab))["success"]
                        await verify_logout(sb,tab,site)
                    return
                if "--after-login" in sys.argv:
                    old=tab
                    tab=await restart_chrome(sb,folder,site+"/secure")
                    assert tab!=old
                if "--restart-chrome" in sys.argv or "--after-login" in sys.argv:
                    assert key in (await sb.evaluate_js("navigation.entries().map(e=>e.key)"))["result"]
                    print("PASS original navigation entry retained by Chrome",flush=True)
                changed = "--change" in sys.argv
                if restart and changed:
                    await sb.navigate(site+"/secure?different=1")
                if "--second-task" in sys.argv:
                    assert (await sb.manage_tabs("switch", target_id=side))["success"]
                else:
                    assert (await sb.manage_tabs("new",url="about:blank"))["success"]
                assert tab!=sb.active_tab_id
                if "--same-url" in sys.argv:
                    await sb.navigate(site+"/secure")
                    assert sb.current_url==site+"/secure" and sb.active_tab_id!=tab
                    assert key not in (await sb.evaluate_js("navigation.entries().map(e=>e.key)"))["result"]
                    print("PASS unrelated tab has the exact requested URL with a different history",flush=True)
                if "--superseded" in sys.argv or "--cancel-login" in sys.argv:
                    unrelated = sb.active_tab_id
                    try:
                        cancel = "--cancel-login" in sys.argv
                        response = await send("Never mind, cancel that" if cancel else "/engine status")
                        result = await send("Continue")
                        assert sb.active_tab_id == unrelated and sb.current_url == "about:blank", "Revived prior browser task"
                        assert not attempts and not sb.claimed_tab_id and "secure area" not in result.lower()
                        if cancel:
                            assert "cancel" in response.lower() and "cancel" in result.lower()
                            with closing(storage.get_db_connection()) as db:
                                assert not db.execute("SELECT 1 FROM chat_signin_wait WHERE session_id=?", (sid,)).fetchone()
                        print("PASS canceled or superseded login did not take over the browser", flush=True)
                    finally:
                        assert (await sb.manage_tabs("switch", target_id=tab))["success"]
                        await verify_logout(sb,tab,site)
                    return
                started=asyncio.get_running_loop().time()
                if restart:
                    payload = dict(sid=sid,root=os.environ["XOD_DATA_DIR"],tab=tab,folder=folder,
                                   port=sb.active_port(),decoy=sb.active_tab_id,changed=changed,
                                   interleaved="--other-chat" in sys.argv, terse="--terse" in sys.argv)
                    proc=await asyncio.create_subprocess_exec(sys.executable,"-B","-X","utf8",
                        str(Path(__file__).with_name("resume_signin.py")),stdin=asyncio.subprocess.PIPE)
                    try:
                        await asyncio.wait_for(proc.communicate(json.dumps(payload).encode()),100)
                    finally:
                        if proc.returncode is None:
                            proc.kill()
                            await proc.wait()
                        await sb.manage_tabs("switch",target_id=tab)
                        await verify_logout(sb,tab,site)
                        print("PASS signed out after restart trial")
                    assert proc.returncode==0
                    if not changed:
                        from app.services import browser_signin
                        assert not browser_signin._consume(sb._signin_return)
                        print("PASS original backend cannot replay used sign-in handoff")
                    return
                result=await send("Logged in!" if "--terse" in sys.argv else "I'm signed in now, continue")
                print("Resume elapsed",round(asyncio.get_running_loop().time()-started,2),flush=True)
                assert sb.active_tab_id==tab and sb.current_url==site+"/secure"
                assert "secure area" in result.lower() and sb.latest_mission["status"]=="completed"
                assert not attempts and not sb.claimed_tab_id
                if "--second-task" in sys.argv:
                    pages = (await sb.manage_tabs("list"))["tabs"]
                    assert {t["id"]:t["url"] for t in pages if t["type"]=="page"} == {tab:site+"/secure", side:url}
                print("PASS resumed exact tab after sign-in with unrelated active tab",planned,flush=True)
                with closing(storage.get_db_connection()) as db:
                    assert not db.execute("SELECT 1 FROM chat_signin_wait WHERE session_id=?", (sid,)).fetchone()
                await verify_logout(sb,tab,site)
                print("PASS logged out and lost protected access",flush=True)
        finally:
            await asyncio.to_thread(sb.close)
