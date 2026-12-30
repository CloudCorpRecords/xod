"""Native Windows tab discovery without accessing personal browser data or changing focus."""
import ctypes
import os
from pathlib import Path
import subprocess
import sys
import tempfile
from unittest.mock import AsyncMock, patch

if sys.platform != "win32":
    print("Windows native controls only")
    raise SystemExit(0)

import commctrl
import win32con as wc
import win32gui as gui


def native_tabs():
    # Standalone native controls, positioned off screen and never activated.
    class Item(ctypes.Structure):
        _fields_=[("mask",ctypes.c_uint),("state",ctypes.c_uint),("stateMask",ctypes.c_uint),
                  ("text",ctypes.c_wchar_p),("size",ctypes.c_int),("image",ctypes.c_int),("param",ctypes.c_void_p)]
    gui.InitCommonControls()
    window=gui.CreateWindowEx(wc.WS_EX_NOACTIVATE|wc.WS_EX_TOOLWINDOW,"Static","Tab test",
                              wc.WS_POPUP,-24000,-24000,1600,130,0,0,0,None)
    tabs=gui.CreateWindowEx(0,"SysTabControl32","",wc.WS_CHILD|wc.WS_VISIBLE,
                            0,0,1590,100,window,0,0,None)
    for i,title in enumerate(("Private topic - Outlook","Private "+"a"*90+" - Gmail","Unrelated")):
        item=Item(mask=commctrl.TCIF_TEXT,text=title)
        assert gui.SendMessage(tabs,commctrl.TCM_INSERTITEMW,i,ctypes.addressof(item))==i
    second=gui.CreateWindowEx(0,"SysTabControl32","",wc.WS_CHILD|wc.WS_VISIBLE,
                              0,55,1590,65,window,0,0,None)
    item=Item(mask=commctrl.TCIF_TEXT,text="Private - Gmail")
    assert gui.SendMessage(second,commctrl.TCM_INSERTITEMW,0,ctypes.addressof(item))==0
    gui.ShowWindow(window,wc.SW_SHOWNOACTIVATE)
    print(tabs,second,flush=True)
    gui.PumpMessages()


def check():
    sys.path.insert(0,os.environ.get("XOD_BENCH_BACKEND",str(Path(__file__).resolve().parents[2])))
    from app.services import desktop_task as dt,desktop
    app=dict(name="Google Chrome",pid=1,hwnd=2)
    seen=dict(app=app["name"],pid=1,hwnd=2)
    bindings=[(app,1,())]
    goal="Switch to my Gmail tab in Chrome"
    assert dt._direct_tab_switch(goal,seen,bindings)
    for request in ("Don't "+goal,goal+" and reply",goal+" tomorrow",goal.replace("Chrome","Edge"),
                    "Check my Gmail", "Select the Gmail tab in Chrome and delete this"):
        assert not dt._direct_tab_switch(request,seen,bindings)
    assert not dt._direct_tab_switch(goal,dict(seen,hwnd=3),bindings)
    assert not dt._direct_tab_switch(goal,seen,bindings*2)
    assert not dt._direct_tab_switch(goal,seen,[])
    front=gui.GetForegroundWindow()
    with subprocess.Popen([sys.executable,"-B",__file__,"--fixture"],stdout=subprocess.PIPE,
                          creationflags=subprocess.CREATE_NO_WINDOW,text=True) as proc:
        try:
            hwnd,second=map(int,proc.stdout.readline().split())
            rows,_=desktop._win_elements(tabs_hwnd=hwnd,budget=1.5)
            print("Native tabs",len(rows),[len(t["label"]) for t in rows],flush=True)
            assert len(rows)==3 and all(r["role"]=="TabItem" for r in rows)
            assert rows[1]["label"].endswith("Gmail")
            assert desktop.WIN_CONTROL_ROLES[50007]=="ListItem"
            assert desktop.WIN_CONTROL_ROLES[50005]=="Hyperlink"
            assert not {50017,50032,50037,50038}.intersection(desktop.WIN_CONTROL_ROLES)
            # Only the names of the host applications are simulated.
            windows=[{"app":"Firefox","_hwnd":hwnd},{"app":"Microsoft Edge","_hwnd":second}]
            scan=desktop._win_elements
            scanned=[]
            def read(*,tabs_hwnd,budget):
                scanned.append(tabs_hwnd)
                return scan(tabs_hwnd=tabs_hwnd,budget=budget)
            with patch.object(desktop,"_win_windows_raw",return_value=windows),patch.object(desktop,"_win_elements",read):
                def hint(goal):
                    scanned.clear()
                    result=dt._windows_tab_hint(goal)
                    print(goal,result.strip().split(". Respect")[0],len(scanned),flush=True)
                    assert "Private" not in result and "Unrelated" not in result
                    return result
                generic=hint("Search my email for the survey")
                chrome=hint("Go thru my email and find the survey using my Chrome browser")
                wrong=list(scanned)
                gmail=hint("Use my Firefox profile to find the survey in Gmail")
                assert "Firefox (2)" in generic and "Microsoft Edge (1)" in generic
                assert not chrome and not wrong
                assert "Firefox (1)" in gmail and scanned==[hwnd]
                assert "Firefox (1)" in hint("Use Firefox to check Outlook") and scanned==[hwnd]
                assert not hint("Find my email address in notes.txt") and not scanned
                with patch.object(dt,"_default_windows_browser",return_value="Microsoft Edge"):
                    assert "Microsoft Edge (1)" in hint("Use my default browser to search my email") and scanned==[second]
                # Exercise the actual desktop planner path. No real screenshot,
                # model request or desktop action leaves this test.
                import asyncio
                from app.services import llm, vision
                seen=dict(app="Notes",elements="",text="",terminal=False,windows=[],
                          size=[800,600],screenshot_uri="mock")
                chat=AsyncMock(side_effect=[dict(content='{"action":"done","summary":"checked"}'),
                                            dict(content='{"verified":true}')])
                with (patch.multiple(desktop,_state={},enabled=lambda:True,
                                     permissions=lambda:dict(screen=True,accessibility=True),_check_takeover=lambda:None),
                      patch.object(desktop,"look",AsyncMock(return_value=seen)),
                      patch.object(vision,"main_sees",AsyncMock(return_value=True)),
                      patch.object(dt,"_do",AsyncMock()) as action,
                      patch.object(llm.llm_service,"chat_completion",chat)):
                    result=asyncio.run(dt.run("Search my email for the survey"))
                    assert result["success"]
                    messages=str(chat.await_args_list[0].args[0])
                    assert "Firefox (2)" in messages and "Microsoft Edge (1)" in messages
                    assert "Private" not in messages and "Unrelated" not in messages
                    action.assert_not_awaited()
                    print("PASS desktop planner receives native browser counts without raw tab titles")
                for partial in ([],[dict(role="TabItem",label="Notes",set_size=2)],
                                [dict(role="TabItem",label="Gmail",incomplete=True)]):
                    with patch.object(desktop,"_win_elements",return_value=(partial,[])):
                        assert "incomplete" in hint("Search my email")
                print("PASS empty, short and interrupted scans warn against duplicate tabs")
            assert front==gui.GetForegroundWindow()
            print("PASS native tab discovery, browser scope, title privacy and foreground preservation")
        finally:
            proc.terminate()
            proc.wait(timeout=5)


if __name__=="__main__":
    if "--fixture" in sys.argv:
        native_tabs()
    else:
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as directory:
            os.environ.update(XOD_DATA_DIR=directory,XOD_SPEECH="off",XOD_NO_UPDATE_CHECK="1")
            check()
