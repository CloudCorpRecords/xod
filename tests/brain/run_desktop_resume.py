"""Mouse takeover recovery through chat and tab isolation with disposable Chrome."""
import asyncio
import json
import os
from pathlib import Path
import socket
import subprocess
from contextlib import closing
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
            image_sid=storage.create_session()["id"]
            storage.add_message(image_sid,"user",json.dumps(content))
            storage.add_message(image_sid,"assistant",stop["error"],tool_events=events)
            seen.clear()
            model.reset_mock()
            model.return_value={"content":""}
            failed=await ask(image_sid,"continue")
            assert not seen and not mouse.called and any("retry the paused task" in e.get("content","") for e in failed)
            assert img in str(model.await_args_list)
            model.reset_mock()
            model.return_value={"content":"Reference 43"}
            await ask(image_sid,"okay, resume")
            assert img in str(model.await_args_list) and not mouse.called
            assert len(seen)==1 and seen[0][0]=="mailbox" and "Reference 43" in seen[0][1]
            print("PASS reference retry retained original image and resumed mailbox selection without mouse fallback")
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
        sid4=storage.create_session()["id"]
        with patch.object(desktop,"status",return_value={"ready":True}) as status, \
             patch.object(desktop_task,"run",AsyncMock(side_effect=[dict(stop,recent_actions=["click"]),
                    {"success":True,"summary":"Recovered"}])) as runner:
            await ask(sid4,request)
            status.return_value={"ready":False,"enabled":False}
            for _ in range(6):
                events=await ask(sid4,"continue")
                assert runner.await_count==1
                assert any("desktop-control pack is off" in e.get("content","") for e in events), str(events)[:360]
                assert not any(e.get("type")=="desktop_retry" for e in events)
                with closing(storage.get_db_connection()) as db:
                    raw=db.execute("SELECT tool_events FROM messages WHERE session_id=? AND role='assistant' ORDER BY rowid DESC LIMIT 1",(sid4,)).fetchone()[0]
                assert json.loads(raw or "[]") and json.loads(raw)[0]["type"]=="desktop_retry" and request not in raw, "retry pointer missing"
            child = """
import sys
sys.path.insert(0,sys.argv[1])
from app.services import storage,desktop_resume as dr
sid=sys.argv[2]
turn=storage.add_message(sid,"user","continue")["id"]
saved=dr.lookup(sid,turn,"continue")
assert saved and saved["goal"]==sys.argv[3] and saved["count"]==3 and saved["actions"]==["click"]
storage.add_message(sid,"assistant","Not ready",tool_events=[dr.retry(saved,turn)])
"""
            backend=str(Path(storage.__file__).resolve().parents[2])
            subprocess.run([sys.executable,"-B","-c",child,backend,sid4,request],check=True,timeout=20)
            print("PASS fresh backend interpreter recovered the saved task without prior process state")
            status.return_value={"ready":True}
            await ask(sid4,[{"type":"text","text":"Okay, keep going please!"}])
            assert runner.await_count==2 and runner.await_args.args[0]==request
            assert "recorded: 3" in runner.await_args.kwargs["context"] and "click" in runner.await_args.kwargs["context"]
            print("PASS six unavailable desktop retries and structured chat text preserve original takeover progress")
        sid5=storage.create_session()["id"]
        storage.add_message(sid5,"user",request)
        storage.add_message(sid5,"assistant",stop["error"],tool_events=[
            dict(type="tool_call",name="desktop_task",args={"goal":request},id="surface_1"),
            dict(type="tool_result",name="desktop_task",data=stop,id="surface_1")])
        def interrupt():
            storage.add_message(sid5,"user","stop")
            return {"ready":True}
        with patch.object(desktop,"status",side_effect=interrupt),patch.object(desktop_task,"run",AsyncMock()) as runner:
            answer=await ask(sid5,"continue")
            assert not runner.called and any("newer message" in e.get("content","") for e in answer),str(answer)[:350]
        assert not dr.command([{"type":"text","text":"continue"},content[1]])
        assert not dr.command("okay, continue and submit")
        print("PASS newer stop during readiness check prevented desktop execution")
        await mailbox_choice(ask)


async def mailbox_choice(ask):
    accounts = {
        9251: [dict(type="page",id="personal",title="Outlook survey - Gmail",url="https://mail.google.com/mail/u/0/#inbox")],
        9252: [dict(type="page",id="work",title="Gmail survey - Outlook",url="https://outlook.office.com/mail/inbox")],
    }
    sb=bs.BrowserSandboxService()
    async def identify(port):
        return dict(kind="user_chrome",exe="chrome.exe",pid=port,browser_instance=f"app-{port}")
    async def inventory(url,*args):
        return json.dumps(accounts[int(url.split(":")[2].split("/")[0])])
    adopted=[]
    async def attach(port,expected_instance):
        assert expected_instance==f"app-{port}"
        adopted.append(port)
        sb.browser_mode="user_chrome"
        sb.attached_identity=await identify(port)
        return {"success":True}
    async def tabs(action,**kwargs):
        live=accounts[adopted[-1]]
        if action=="list":
            return dict(success=True,tabs=live)
        assert action=="switch" and kwargs["target_id"]=="work"
        sb.active_tab_id,sb.current_url,sb.current_title="work",live[0]["url"],live[0]["title"]
        return dict(success=True)
    selected=[]
    async def mission(**kwargs):
        selected.append((kwargs["goal"],sb.active_tab_id,bc.background.get()))
        return dict(status="needs_input",final_answer="Stopped at the test mailbox")
    with patch.object(bs,"browser_sandbox_service",sb),patch.object(bc,"ports",return_value=list(accounts)), \
         patch.dict(os.environ,XOD_USER_CHROME_PORT="9251"),patch.object(sb,"identify_chrome",identify), \
         patch.object(sb,"_devtools",inventory),patch.object(sb,"adopt_user_chrome",attach), \
         patch.object(sb,"manage_tabs",tabs),patch.object(sb,"active_port",lambda:adopted[-1] if adopted else None), \
         patch.object(sb,"run_browser_mission",mission),patch.object(vision,"needed",AsyncMock(return_value=False)), \
         patch.object(llm.llm_service,"chat_completion",AsyncMock(return_value={"content":"Reference 54"})), \
         patch.object(desktop_task,"run",AsyncMock(side_effect=AssertionError("unexpected desktop access"))) as mouse:
        sid=storage.create_session()["id"]
        storage.add_message(sid,"user",json.dumps(content))
        storage.add_message(sid,"assistant",stop["error"],tool_events=[
            dict(type="tool_call",name="desktop_task",args={"goal":goal},id="surface_1"),
            dict(type="tool_result",name="desktop_task",data=stop,id="surface_1")])
        result=await ask(sid,"continue")
        assert not adopted and any("Which inbox" in e.get("content","") for e in result),str(result)[-600:]
        result=await ask(sid,"continue")
        assert not adopted and any("which tab" in e.get("content","") for e in result),str(result)[-600:]
        result=await ask(sid,"Outlook")
        assert not mouse.called and adopted==[9252] and len(selected)==1,str(result)[-650:]
        assert selected[0][:2]==(goal,"work") and "Reference 54" in selected[0][2] and "recorded: 3" in selected[0][2]
        print("PASS ambiguous cross-profile inbox after takeover kept image, progress and original goal through reprompt")
        personal=accounts[9251][0]
        accounts[9251].append(dict(personal,id="second",title="Other Gmail",url="https://mail.google.com/mail/u/1/#inbox"))
        token=bc.background.set("Choose a mailbox")
        try:
            result=await sb.find_tab("gmail")
            assert not result["success"] and len(result["tab_options"])==2
            choice=dict(options=result["tab_options"],text="Gmail")
            again=await sb.find_tab("gmail",tab_pick=choice)
            assert not again["success"] and again["tab_unresolved"] and adopted==[9252]
            accounts[9251].pop()
            changed=await sb.find_tab("gmail",tab_pick=choice)
            assert not changed["success"] and "changed" in changed["error"] and adopted==[9252]
        finally:
            bc.background.reset(token)
        print("PASS two Gmail tabs require a unique clue, closing one does not authorize the other")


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
