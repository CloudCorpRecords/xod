"""Mouse takeover recovery through chat and tab isolation with disposable Chrome."""
import asyncio
import json
import os
from pathlib import Path
import socket
import sys
import tempfile
from unittest.mock import AsyncMock, patch

import httpx
import websockets

tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
os.environ.update(XOD_DATA_DIR=tmp.name, XOD_SPEECH="off", XOD_NO_UPDATE_CHECK="1",
                  PYTHON_KEYRING_BACKEND="keyring.backends.null.Keyring")
sys.path.insert(0,os.environ.get("XOD_BENCH_BACKEND",str(Path(__file__).resolve().parents[2])))
from app import paths
paths.DEV_ENV_PATH = Path(tmp.name)/"absent.env"
from app import main
from app.services import (storage, desktop_resume as dr, browser_choice as bc, desktop_task, desktop,
                          browser_sandbox as bs, run_mode, llm, capabilities, vision)

goal = "go thru my email , find this and go to the entire test thru my chrome browser"
img = "data:image/png;base64,QUJD"
content = [{"type":"text","text":goal},{"type":"image_url","image_url":{"url":img}}]
stop = dict(stopped=True,success=False,error=dr.TAKEOVER+" Say continue when you want it to carry on.",count=3)


async def check():
    storage.init_db()
    assert bc.background_site(goal,"your Chrome profile")=="mailbox"
    inbox = dict(id="mail",type="page",url="https://mail.google.com/mail/u/0/#inbox")
    other = dict(id="other",type="page",url="https://mail.google.com.example.org")
    assert bc.inbox_tab([inbox,other],[]) is inbox
    for tabs in ([other],[inbox,dict(inbox,id="mail2")]):
        try:
            bc.inbox_tab(tabs,[])
        except ValueError:
            continue
        raise AssertionError("ambiguous mailbox was selected")
    run_mode.desktop_state(True)
    capabilities._chat_model = AsyncMock(return_value={"model":"scripted","server":"test","tools":True})
    sid = storage.create_session()["id"]
    storage.add_message(sid,"user",json.dumps(content))
    events=[dict(type="tool_call",name="desktop_task",args={"goal":goal},id="surface_1"),
            dict(type="tool_result",name="desktop_task",data=stop,id="surface_1")]
    storage.add_message(sid,"assistant",stop["error"],tool_events=events)
    storage.add_message(sid,"user","continue")
    storage.add_message(sid,"assistant","Continuing what, though?")
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=main.app),base_url="http://127.0.0.1") as client:
        async def ask(sid,msg):
            r=await client.post("/api/chat",json=dict(session_id=sid,messages=[dict(role="user",content=msg)]))
            r.raise_for_status()
            return [json.loads(x[6:]) for x in r.text.splitlines() if x.startswith("data: {")]

        seen=[]
        async def select(site):
            seen.append((site,bc.background.get()))
            return {"success":False,"error":"Ambiguous inbox","next_tool":"desktop_task"}
        sb=bs.browser_sandbox_service
        with patch.object(vision,"needed",AsyncMock(return_value=False)), \
             patch.object(llm.llm_service,"chat_completion",AsyncMock(return_value={"content":"Reference 42"})) as model, \
             patch.object(sb,"find_or_open_site_tab",select), \
             patch.object(desktop_task,"run",AsyncMock(side_effect=AssertionError("unexpected desktop access"))) as mouse:
            result=await ask(sid,"continue")
            assert seen and seen[0][0]=="mailbox" and "Reference 42" in seen[0][1] and "recorded: 3" in seen[0][1],str(result)[:650]
            assert img in str(model.await_args_list)
            assert not mouse.called and bc.background.get() is None
            assert any(e.get("content")=="Ambiguous inbox" for e in result),str(result)[:600]
            print("PASS old interrupted image turn + failed clarification -> same goal and image, no desktop fallback")
        sid2=storage.create_session()["id"]
        turn=storage.add_message(sid2,"user","continue")["id"]
        assert not dr.lookup(sid2,turn,"continue")
        turn=storage.add_message(sid,"user","continue")["id"]
        assert not dr.lookup(sid,turn,"continue")
        assert not dr.lookup(sid,turn,"continue and submit")
        print("PASS cross-chat isolation, intervening response, no implicit submission")
        sid3=storage.create_session()["id"]
        request="Open my Firefox browser and check example.org"
        with patch.object(desktop,"status",return_value={"ready":True}), \
             patch.object(desktop_task,"run",AsyncMock(side_effect=[dict(stop,recent_actions=["click"]),stop,
                    {"success":True,"summary":"Recovered"}])) as runner:
            for text in (request,"continue","resume"):
                data=await ask(sid3,text)
                assert any(e.get("name")=="desktop_task" for e in data),str(data)[:400]
            assert runner.await_count==3 and all(c.args[0]==request for c in runner.await_args_list)
            assert "click" in runner.await_args_list[1].kwargs["context"]
            assert "recorded: 6" in runner.await_args_list[2].kwargs["context"]
            print("PASS two successive takeovers resume from server history with original goal and progress")


async def chrome():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1",0))
        port=sock.getsockname()[1]
    sb=bs.BrowserSandboxService(port=port,data_dir=tmp.name+"/chrome",fresh_profile=True)
    sb.headless=True
    try:
        await sb.ensure_browser_running()
        front=await sb.manage_tabs("new",url="about:blank")
        fid=front["tab"]["id"]
        pages=json.loads(await sb._devtools(f"http://127.0.0.1:{port}/json",2))
        front_ws=next(p["webSocketDebuggerUrl"] for p in pages if p["id"]==fid)
        async with websockets.connect(front_ws) as ws:
            async def foreground():
                res=await sb._send_cdp(ws,"Runtime.evaluate",{"expression":"document.visibilityState"})
                return res["result"]["value"]
            assert await foreground()=="visible"
            token=bc.background.set("test")
            try:
                back=await sb.manage_tabs("new",url="about:blank")
                assert back["success"],back
                bid=back["tab"]["id"]
                assert (await sb.manage_tabs("switch",target_id=bid))["success"]
                assert (await sb.claim_tab(bid,"bench"))["success"]
                assert not await sb._tabs_block()
                assert not (await sb._mission_tab_action("switch_tab",1))["success"]
                reader = AsyncMock(side_effect=[TimeoutError(),{"title":"ok"}])
                assert await sb._page_read(reader)=={"title":"ok"}
                assert reader.await_count==2
                await sb.evaluate_js("""document.body.innerHTML='<input id="entry"><button id="check" onclick="document.title=document.querySelector(\\'input\\').value">Check</button>'""")
                assert (await sb.type_text("#entry","Background"))["success"]
                assert (await sb.click("#check"))["success"]
                assert (await sb.evaluate_js("document.title"))["result"]=="Background"
                assert await foreground()=="visible"
                assert (await sb.evaluate_js("document.visibilityState"))["result"]=="hidden"
                await sb._devtools(f"http://127.0.0.1:{port}/json/close/{bid}",2)
                await asyncio.sleep(.25)
                try:
                    await sb._get_active_tab_ws_url()
                except RuntimeError:
                    pass
                else:
                    raise AssertionError("switched to unrelated tab")
                print("PASS real Chrome typed and clicked in a hidden tab, foreground visible, closed tab refused")
            finally:
                bc.background.reset(token)
    finally:
        await asyncio.to_thread(sb.close)


if __name__=="__main__":
    asyncio.run(check())
    asyncio.run(chrome())
