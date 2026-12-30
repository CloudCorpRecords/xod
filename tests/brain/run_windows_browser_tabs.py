"""Read real tab strips through XOD on a separate, never activated Windows desktop."""
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time

if sys.platform != "win32":
    raise SystemExit(0)


def desktop_name():
    import ctypes as ct
    user=ct.windll.user32
    user.GetThreadDesktop.restype=ct.c_void_p
    desktop=user.GetThreadDesktop(ct.windll.kernel32.GetCurrentThreadId())
    name=ct.create_unicode_buffer(256)
    assert user.GetUserObjectInformationW(ct.c_void_p(desktop),2,name,ct.sizeof(name),None)
    return name.value


def decide():
    """Opt-in live first decision only, using the installed configuration outside the fixture."""
    import httpx
    sys.path.insert(0,os.environ["XOD_BENCH_BACKEND"])
    from app.config import settings
    from app.services.desktop_task import SYSTEM,_parse
    model=os.environ["XOD_TEST_TAB_MODEL"]
    assert model in ("minimax-m3p1-flash","glm-5p3-flash")
    assert settings.llm_provider=="fireworks" and settings.fireworks_api_key and not settings.inference_paused
    prompt=sys.stdin.read()
    assert prompt.startswith(("GOAL: Use Google Chrome to check ","GOAL: Use Microsoft Edge to check "))
    assert "WINDOWS: []" in prompt and "Private" not in prompt and "mock" not in prompt
    response=httpx.post("https://api.fireworks.ai/inference/v1/chat/completions",
        headers={"Authorization":"Bearer "+settings.fireworks_api_key},
        json=dict(model="accounts/fireworks/models/"+model,temperature=.1,max_tokens=700,
                  messages=[dict(role="system",content=SYSTEM),dict(role="user",content=prompt)]),timeout=55)
    response.raise_for_status()
    chosen=(_parse(response.json()["choices"][0]["message"]["content"]) or {}).get("action")
    if chosen!="select_existing_tab":
        raise AssertionError("Unexpected first action: "+str(chosen)[:48])


def check():
    from urllib.parse import quote
    import socket
    from visible_profiles import profile
    backend=Path(os.environ.get("XOD_BENCH_BACKEND",Path(__file__).resolve().parents[2])).resolve()
    sys.path.insert(0,str(backend))
    from app.services import desktop as d,desktop_task as task
    assert Path(d.__file__).resolve().parents[2]==backend
    failures=[]
    for browser,exe in [("Google Chrome",Path(os.environ["ProgramFiles"])/"Google/Chrome/Application/chrome.exe"),
                        ("Microsoft Edge",Path(os.environ["ProgramFiles(x86)"])/"Microsoft/Edge/Application/msedge.exe")]:
        with socket.socket() as s:
            s.bind(("127.0.0.1",0))
            port=s.getsockname()[1]
        with profile(str(exe),port,regular=True) as p:
            page,=p.tabs()
            editor=page["id"]
            def url(title):
                return "data:text/html,"+quote("<title>"+title+"</title><textarea>unfinished</textarea>")
            p.call("Page.navigate",target=editor,url=url("Notes"))
            from run_inbox_choice import fixture
            wrong=bool(os.getenv("XOD_TEST_WRONG_SITE"))
            def new_page(title,site):
                key=p.call("Target.createTarget",target=editor,url="about:blank",background=True)["targetId"]
                fixture(p,"https://different.example.test/" if wrong else site,title,tab_id=key)
                return key
            import uuid
            unknown=bool(os.getenv("XOD_TEST_UNSEEN"))
            label="lab"+uuid.uuid4().hex[:10] if unknown else "Gmail"
            host=label+".test" if unknown else "mail.google.com"
            title="Sample - "+label
            other=new_page(title,"https://"+host+"/workspace")
            def js(tab,expr):
                return p.call("Runtime.evaluate",target=tab,expression=expr,returnByValue=True)["result"].get("value")
            for _ in range(60):
                if js(other,"document.title")==title and js(editor,"document.title")=="Notes":
                    break
                time.sleep(.1)
            assert js(other,"document.title")==title
            if os.environ.get("XOD_TEST_MANY_TABS"):
                for i in range(22):
                    p.call("Target.createTarget",target=editor,url="about:blank",background=True)
                long_title="Private "+"a"*110+" - Outlook"
                last=new_page(long_title,"https://outlook.office.com/mail/inbox")
                for _ in range(50):
                    if js(last,"document.title")==long_title:
                        break
                    time.sleep(.1)
                assert js(last,"document.title")==long_title
                assert js(editor,"document.body.insertAdjacentHTML('beforeend','<div role=tab>Decoy - Gmail</div>');true")
                assert len(p.tabs())==25
            assert js(editor,"document.visibilityState")== "visible"
            assert js(other,"document.hidden")
            assert js(editor,"document.querySelector('textarea').focus();window.losses=0;document.onvisibilitychange=()=>losses++;true")
            windows=[w for w in d._win_windows_raw() if w["app"]==browser]
            print(browser,"windows",len(windows),flush=True)
            for w in windows:
                controls,_=d._win_elements(tabs_hwnd=w["_hwnd"],budget=1.5)
                assert len(controls)==len(p.tabs())
                assert all("frame" not in e and "Decoy" not in e["label"] for e in controls)
                print("Tab count",len(controls),flush=True)
            with p.watch_pages() as events:
                start=time.monotonic() # native scan only
                hint=task._windows_tab_hint("Select the "+host+" tab" if unknown else "Search my email for a survey")
                print(browser,"hint",hint[:90],round(time.monotonic()-start,3),flush=True)
                if os.environ.get("XOD_TEST_MANY_TABS"):
                    assert "Private" not in hint
                    outlook=task._windows_tab_hint("Check my Outlook inbox")
                    gmail=task._windows_tab_hint("Check my Gmail inbox")
                    assert browser+" (1)" in outlook and browser+" (1)" in gmail
                    assert js(last,"document.hidden")
            assert not any(events.values()) and js(other,"document.hidden")
            assert js(editor,"!losses && document.activeElement.value==='unfinished'")
            from unittest.mock import patch
            app={"pid":w["_pid"],"hwnd":w["_hwnd"],"name":browser}
            selected=last if os.environ.get("XOD_TEST_MANY_TABS") else other
            with p.watch_pages() as changes, patch.object(d,"_ready"), patch.object(d,"_gate",return_value=None):
                binding=(app,len(controls)-1,d._win_tab_snapshot(controls))
                with patch.object(d,"front_app",return_value=dict(app,hwnd=-1)):
                    try:
                        d._win_select_tab(binding)
                    except d.DesktopError as exc:
                        assert "foreground window changed" in str(exc)
                    else:
                        raise AssertionError("Wrong window was accepted")
                assert js(selected,"document.hidden")
                from unittest.mock import AsyncMock
                import asyncio
                from app.services import llm,vision
                goal="Use "+browser+" to check "+("Outlook" if selected!=other else "Gmail")
                direct=bool(os.getenv("XOD_TEST_DIRECT_TAB"))
                if direct:
                    goal="Switch to the "+(host if unknown else "Outlook" if selected!=other else "Gmail")+" tab in "+browser
                seen=dict(app=browser,pid=app["pid"],hwnd=app["hwnd"],elements="Tab strip",text="",
                          terminal=False,windows=[],size=[800,600],screenshot_uri="mock")
                with patch.object(d,"front_app",return_value=app):
                    old=js(selected,"document.title")
                    js(selected,"document.title='Changed account'")
                    time.sleep(.25)
                    try:
                        d._win_select_tab(binding)
                    except d.DesktopError as exc:
                        assert "tabs changed" in str(exc)
                    else:
                        raise AssertionError("Changed title was accepted")
                    assert js(selected,"document.hidden")
                    import json
                    js(selected,"document.title="+json.dumps(old))
                    time.sleep(.25)
                print("PASS rejected wrong window and stale tab before selection")
                chat=AsyncMock(side_effect=[dict(content='{"action":"select_existing_tab"}'),
                                            dict(content='{"action":"done","summary":"selected"}'),
                                            dict(content='{"verified":true}')])
                if os.getenv("XOD_TEST_TAB_MODEL") and not direct:
                    async def decision(messages, **kwargs):
                        if chat.await_count==1:
                            prompt=messages[-1]["content"][0]["text"]
                            start=time.monotonic()
                            proc=subprocess.run([sys.executable,"-B","-X","utf8",__file__,"--decide"],
                                env={k:v for k,v in os.environ.items() if k!="XOD_DATA_DIR"},
                                input=prompt,text=True,capture_output=True,timeout=75,
                                creationflags=subprocess.CREATE_NO_WINDOW)
                            if proc.returncode:
                                raise AssertionError(proc.stderr.splitlines()[-1][:120])
                            print("PASS live first choice",os.environ["XOD_TEST_TAB_MODEL"],browser,
                                  "select_existing_tab",round(time.monotonic()-start,2))
                            return dict(content='{"action":"select_existing_tab"}')
                        if chat.await_count==2:
                            return dict(content='{"action":"done","summary":"selected"}')
                        return dict(content='{"verified":true}')
                    chat=AsyncMock(side_effect=decision)
                with (patch.object(d,"front_app",return_value=app),
                      patch.object(d,"permissions",return_value=dict(screen=True,accessibility=True)),
                      patch.object(d,"look",AsyncMock(return_value=seen)),
                      patch.object(vision,"main_sees",AsyncMock(return_value=True)),
                      patch.object(llm.llm_service,"chat_completion",chat)):
                    result=asyncio.run(task.run(goal))
                    if direct:
                        assert chat.await_count==0
                        print("PASS direct switch without planner calls")
                    else:
                        first=chat.await_args_list[0].args[0]
                        assert "select_existing_tab" in str(first[-1]) and "Private" not in str(first)
                    if not direct and os.getenv("XOD_TEST_TAB_PROMPTS"):
                        # Only the synthetic controls, never the mock screenshot or a real desktop.
                        text=first[-1]["content"]
                        if isinstance(text,list):
                            text=next(part["text"] for part in text if part["type"]=="text")
                        assert "mock" not in text and "Notes" not in text
                        with Path(os.environ["XOD_TEST_TAB_PROMPTS"]).open("a",encoding="utf8") as stream:
                            stream.write(json.dumps({"browser":browser,"prompt":text})+"\n")
                if wrong:
                    if result.get("success") or "address" not in result.get("error",""):
                        failures.append(browser+" accepted wrong address")
                    else:
                        assert chat.await_count==(0 if direct else 1)
                        print("PASS blocked wrong address before the next inference")
                else:
                    assert result["success"],result.get("error")
                assert js(selected,"document.visibilityState")=="visible"
                assert js(editor,"document.hidden && document.querySelector('textarea').value==='unfinished'")
            assert not any(changes.values())
            count=2 if os.environ.get("XOD_TEST_MANY_TABS") else 1
            if f"{browser} ({count})" not in hint:
                failures.append(browser)
            else:
                print("PASS",browser,"selected existing tab, preserved draft, no new pages",flush=True)
    assert not failures,failures


def run():
    import uuid,win32process,win32service,win32con,win32event,win32gui
    name="XodTabCheck"+uuid.uuid4().hex
    original=win32gui.GetForegroundWindow()
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        desk=win32service.CreateDesktop(name,0,win32con.GENERIC_ALL,None)
        try:
            info=win32process.STARTUPINFO()
            info.lpDesktop=name
            log=Path(tmp)/"check.txt"
            cmd=subprocess.list2cmdline([sys.executable,"-B","-X","utf8",str(Path(__file__).resolve()),name,str(log)])
            proc,thread,_,_=win32process.CreateProcess(None,cmd,None,None,False,subprocess.CREATE_NO_WINDOW,None,None,info)
            thread.Close()
            try:
                assert win32event.WaitForSingleObject(proc,200000 if os.getenv("XOD_TEST_TAB_MODEL") else 90000)==0
                print(log.read_text(encoding="utf8"))
                assert win32process.GetExitCodeProcess(proc)==0
            finally:
                proc.Close()
        finally:
            desk.CloseDesktop()
    assert original==win32gui.GetForegroundWindow()
    print("PASS Windows foreground preserved")


if __name__=="__main__":
    if sys.argv[1:]==["--decide"]:
        decide()
    elif len(sys.argv)==1:
        run()
    else:
        import traceback
        log=Path(sys.argv[2])
        with log.open("w",encoding="utf8") as out:
            sys.stdout=sys.stderr=out
            try:
                assert desktop_name()==sys.argv[1]
                os.environ.update(XOD_DATA_DIR=str(log.parent),XOD_NO_UPDATE_CHECK="1",XOD_SPEECH="off")
                check()
            except Exception:
                traceback.print_exc()
                sys.exit(1)
