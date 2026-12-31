"""Compare duplicate Win32 buttons behind the foreground. No mouse or keyboard input."""
import asyncio
from unittest.mock import patch
import ctypes
from ctypes import wintypes as wt
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time


SUFFIX = " - Payroll " + "Q4 report " * 29 + "final"


def fixture():
    api = ctypes.WinDLL("user32", use_last_error=True)
    api.CreateWindowExW.argtypes = [wt.DWORD, wt.LPCWSTR, wt.LPCWSTR, wt.DWORD, ctypes.c_int,
        ctypes.c_int, ctypes.c_int, ctypes.c_int, wt.HWND, wt.HMENU, wt.HINSTANCE, ctypes.c_void_p]
    api.CreateWindowExW.restype = wt.HWND
    api.SetWindowPos.argtypes = [wt.HWND,wt.HWND,ctypes.c_int,ctypes.c_int,ctypes.c_int,ctypes.c_int,wt.UINT]
    windows = []
    hits = [0,0]
    boxes = []
    toggles = [0,0]
    controls = ctypes.WinDLL("comctl32")
    args = [wt.HWND,wt.UINT,wt.WPARAM,wt.LPARAM]
    callback = ctypes.WINFUNCTYPE(ctypes.c_ssize_t,*args,ctypes.c_size_t,ctypes.c_size_t)
    controls.SetWindowSubclass.argtypes = [wt.HWND,callback,ctypes.c_size_t,ctypes.c_size_t]
    controls.DefSubclassProc.argtypes = args
    controls.DefSubclassProc.restype = ctypes.c_ssize_t

    def add_duplicate():
        handle=api.CreateWindowExW(0,"BUTTON","Show labels",0x50000003,4,25,150,22,
                                   windows[1][0],None,None,None)
        assert handle
        return handle

    duplicate_on_click=False
    @callback
    def count(hwnd, msg, wp, lp, ident, index):
        if msg==0x111 and wp>>16==0 and lp==boxes[index]:
            toggles[index]+=1
            if duplicate_on_click and index==1:
                add_duplicate()
        if msg==0x111 and wp>>16==0 and lp==windows[index][1]:  # WM_COMMAND, BN_CLICKED
            hits[index]+=1
            api.SetWindowTextW(wt.HWND(windows[index][2]),"Reviewed" if hits[index]==1 else "Archived")
        return controls.DefSubclassProc(hwnd,msg,wp,lp)
    for n in range(2):
        # WS_EX_NOACTIVATE | WS_EX_TOOLWINDOW, WS_POPUP
        window = api.CreateWindowExW(0x08000080, "STATIC", f"XOD test {os.getpid()} {n}", 0x80000000, 24, 24+n*90, 170, 80,
                                     None, None, None, None)
        button = api.CreateWindowExW(0, "BUTTON", f"Review {os.getpid()}", 0x50000000, 4, 2, 130, 22, window, None, None, None)
        status = api.CreateWindowExW(0, "STATIC", "Pending", 0x50000000, 4, 25, 130, 20, window,None,None,None)
        boxes.append(api.CreateWindowExW(0,"BUTTON","Show labels",0x50000003,4,48,150,23,window,None,None,None))
        assert status and boxes[-1]
        assert window and button and api.SetWindowPos(window,1,0,0,0,0,0x53)
        windows.append([window,button,status])
        assert controls.SetWindowSubclass(window,count,1,n)
    print(json.dumps(windows),flush=True)
    msg = wt.MSG()
    while api.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
        if msg.message in (0x8005,0x8006,0x8007):
            name = f"Queue {os.getpid()}"
            if msg.message == 0x8005:
                api.SetWindowTextW(wt.HWND(windows[1][0]), name + SUFFIX)
            else:
                title = name + " - Backup" if msg.message == 0x8006 else f"XOD test {os.getpid()} 0"
                api.SetWindowTextW(wt.HWND(windows[0][0]), title)
            print("changed",flush=True)
            continue
        if msg.message in (0x8003,0x8004):
            api.SetWindowTextW(wt.HWND(windows[1][0]), f"XOD test {os.getpid()} {int(msg.message==0x8004)}")
            print("changed",flush=True)
            continue
        if msg.message == 0x800a:
            duplicate=add_duplicate()
            print("changed",flush=True)
            continue
        if msg.message == 0x800b:
            assert api.DestroyWindow(wt.HWND(duplicate))
            duplicate_on_click=True
            print("changed",flush=True)
            continue
        if msg.message == 0x8009:
            api.SendMessageW(wt.HWND(boxes[1]),0x00f1,int(msg.wParam),0)
            print("state",flush=True)
            continue
        if msg.message == 0x8008:
            print(json.dumps([toggles,[api.SendMessageW(wt.HWND(h),0x00f0,0,0) for h in boxes]]),flush=True)
            continue
        if msg.message == 0x8002:
            print(json.dumps(hits),flush=True)
            continue
        if msg.message == 0x8001:
            api.SetWindowTextW(wt.HWND(windows[0][1]),"Replaced")
            print("renamed",flush=True)
            continue
        api.TranslateMessage(ctypes.byref(msg))
        api.DispatchMessageW(ctypes.byref(msg))


def run(d):
    api = d._win_api()["user32"]
    prior = api.GetForegroundWindow()
    with subprocess.Popen([sys.executable,"-B",__file__,"--fixture"], stdout=subprocess.PIPE,
                          text=True,creationflags=subprocess.CREATE_NO_WINDOW) as child:
        thread = None
        try:
            (a,_,_),(b,_,_) = json.loads(child.stdout.readline())
            thread = api.GetWindowThreadProcessId(a,None)
            first = dict(pid=child.pid, hwnd=a)
            second = dict(pid=child.pid, hwnd=b)
            assert d._win_hwnd_for_app(first)==a and d._win_hwnd_for_app(second)==b
            assert not d._win_hwnd_for_app(dict(pid=os.getpid(),hwnd=a))
            def button(app):
                rows,_ = d._win_elements(app)
                hits = [row for row in rows if row["label"]==f"Review {child.pid}"]
                assert len(hits)==1, rows
                return dict(hits[0],_window=(app["pid"],app["hwnd"]))
            x, y = button(first),button(second)
            assert x["_runtime_id"] and x["_runtime_id"] != y["_runtime_id"]
            start = time.monotonic()
            d._check_numbered_control(first,x)
            d._check_numbered_control(second,y)
            print("PASS two distinct UIA buttons verified in",round(1000*(time.monotonic()-start)),"ms")
            def counts():
                assert api.PostThreadMessageW(thread,0x8002,0,0)
                return json.loads(child.stdout.readline())
            def box_state():
                assert api.PostThreadMessageW(thread,0x8008,0,0)
                return json.loads(child.stdout.readline())
            def forbidden(*args,**kwargs):
                raise AssertionError("Unexpected pointer or keyboard input")
            actual = dict(d._win_app_of_pid(child.pid),hwnd=a)
            from app.services import activity
            from app.services import packs,storage,sentinel
            from app.agent import tools
            storage.init_db()
            packs.set_enabled("desktop-control",True)
            title_a,title_b = [f"XOD test {child.pid} {i}" for i in range(2)]
            def inspect(title):
                return asyncio.run(tools._desktop("desktop_look",dict(window_title=title)))
            def request_for(title):
                view = inspect(title)
                assert view.get("success") and view["background"],view
                button, = [c for c in view["controls"] if c["label"]==f"Review {child.pid}"]
                return dict(element=button["element"],background=True,expect="Reviewed")
            def reject(req):
                assert not asyncio.run(tools._desktop("desktop_click",dict(req)))["success"]
                assert counts()==[0,0]
            with patch.object(d,"_post_mouse",forbidden), patch.object(d,"_press",forbidden), patch.object(d,"_screenshot",forbidden):
                inventory=asyncio.run(tools._desktop("desktop_look",dict(windows_only=True)))
                assert {title_a,title_b} <= {w["title"] for w in inventory["windows"]}
                with patch.object(d,"allowed_apps",return_value=[]),patch.object(sentinel,"permissionless_mode",return_value=False):
                    held = asyncio.run(d.look_window(title_a))
                    assert held.get("needs_app_ok") and "controls" not in held and counts()==[0,0]
                approved=asyncio.run(tools._desktop("desktop_look",dict(window_title=title_a,_grant=held["grant"])))
                assert approved["success"],approved
                print("PASS window discovery and approval without screenshots")
                def checkbox(title):
                    matches = [e for e in inspect(title)["controls"] if e["label"] == "Show labels"]
                    assert len(matches)==1, matches
                    return matches[0]
                box = checkbox(title_b)
                assert box["role"] == "CheckBox" and box["checked"] is False
                req = dict(element=box["element"], background=True, checked=True)
                result = asyncio.run(tools._desktop("desktop_click",req.copy()))
                assert result.get("outcome_verified") and result.get("checked") is True, result
                assert box_state()==[[0,1],[0,1]],box_state()
                assert not asyncio.run(tools._desktop("desktop_click",req.copy()))["success"]
                assert api.GetForegroundWindow()==prior
                print("PASS background checkbox changed only in the requested window")
                stale=request_for(title_b)
                request=request_for(title_a)
                reject(stale)
                token=activity.origin.set("chat:other")
                try:
                    reject(request)
                finally:
                    activity.origin.reset(token)
                d._window_views[d._window_owner()]["expires"]=0
                reject(request)
                print("PASS refreshed, cross-chat and expired references rejected")
                stale=request_for(title_b)
                assert api.PostThreadMessageW(thread,0x8003,0,0)
                assert child.stdout.readline().strip()=="changed"
                reject(stale)
                assert not inspect(title_a)["success"]
                assert api.PostThreadMessageW(thread,0x8004,0,0)
                assert child.stdout.readline().strip()=="changed"
                print("PASS renamed and duplicate windows rejected")
                request=request_for(title_a)
                existing = asyncio.run(tools._desktop("desktop_click",dict(request,expect="Pending")))
                assert not existing["success"] and counts()==[0,0],existing
                request=request_for(title_a)
                receipt = asyncio.run(tools._desktop("desktop_click",dict(request)))
                assert receipt.get("method")=="uia_invoke" and receipt["outcome_verified"],receipt
                print("PASS fresh status verified twice, pre-existing status blocked before pressing")
                for _ in range(20):
                    time.sleep(.05)
                    if counts()[0]: break
                assert counts()==[1,0], counts()
                print("PASS real UIA invocation delivered one click to the original window")
                for args in [request,dict(x=10,y=10,background=True),dict(request,background="false"),
                             dict(request,clicks=2),dict(request,button="right")]:
                    result=asyncio.run(tools._desktop("desktop_click",dict(args)))
                    assert not result["success"], result
                assert counts()==[1,0]
                print("PASS stale and unsupported calls never dispatch pointer input")
                request=request_for(title_a)
            for case, app in (("sibling",second),("rename",first)):
                if case=="rename":
                    assert api.PostThreadMessageW(thread,0x8001,0,0)
                    assert child.stdout.readline().strip()=="renamed"
                try:
                    d._check_numbered_control(app,x)
                except d.DesktopError:
                    print("PASS blocked",case)
                else:
                    raise AssertionError(case)
            d._check_numbered_control(second,y)
            with patch.object(d,"allowed_apps",return_value=[actual["bundle"]]),patch.object(d,"_post_mouse",forbidden):
                try:
                    asyncio.run(d.click(**request))
                except d.DesktopError:
                    pass
                else:
                    raise AssertionError("renamed button invoked")
            assert counts()==[1,0], counts()
            # A successful invocation alone must never verify a missing result.
            assert "Reviewed" in inspect(title_a)["text"] and "Pending" in inspect(title_b)["text"]
            request=request_for(title_b)
            with patch.object(d,"_post_mouse",forbidden),patch.object(d,"_press",forbidden):
                wrong=asyncio.run(tools._desktop("desktop_click",dict(request,
                                                                    expect="Unexpected approval")))
            assert not wrong["success"] and not wrong["outcome_verified"] and not wrong["retryable"],wrong
            assert counts()==[1,1]
            print("PASS unmatched result remains unverified and never retries")
            from app.agent.researcher import AgenticResearcher
            from app.services import desktop_task
            async def chat(query):
                agent = AgenticResearcher()
                events = [ev async for ev in agent.run_research_stream([{"role":"user","content":query}])]
                assert events[-1]["type"]=="done"
                return next(ev["data"] for ev in events if ev["type"]=="tool_result")
            assert desktop_task.background_press('In the background, click "Sign in now" in "Demo"') == {
                "label":"Sign in now", "title":"Demo", "expect":None}
            assert not desktop_task.background_press("How can I click Review in Queue in the background?")
            assert not desktop_task.background_press("Don't press Review in Queue in the background")
            assert not desktop_task.background_press("Click Review in Queue in the background and close it")
            with patch.object(d,"_post_mouse",forbidden),patch.object(d,"_press",forbidden),patch.object(d,"_screenshot",forbidden):
                assert not desktop_task.background_press("Check my mail in Queue in the background")
                assert not desktop_task.background_press("Don't check the Show labels checkbox in Queue in the background")
                check=f'In the background, check the Show labels checkbox in "{title_b}"'
                undo=f'Uncheck the "Show labels" checkbox in "{title_b}" without taking focus'
                for query,changed,n,state in [(check,False,1,1),(undo,True,2,0),(undo,False,2,0)]:
                    assert desktop_task.background_press(query)
                    result=asyncio.run(chat(query))
                    assert result.get("outcome_verified") and result.get("changed") is changed,result
                    assert box_state()==[[0,n],[0,state]]
                print("PASS repeated chat checkbox requests verify state without toggling again")
                stale=checkbox(title_b)
                assert api.PostThreadMessageW(thread,0x8009,1,0)
                assert child.stdout.readline().strip()=="state"
                failed=asyncio.run(tools._desktop("desktop_click",dict(element=stale["element"],background=True,checked=False)))
                assert not failed["success"] and box_state()==[[0,2],[0,1]],failed
                print("PASS external checkbox change stops stale request")
                missing=asyncio.run(chat(f"Click Review in {title_b} in the background"))
                assert not missing["success"] and counts()==[1,1],missing
                rows=d._win_elements
                def partial(*args,**kwargs):
                    data=rows(*args,**kwargs)
                    kwargs["text_probe"]["complete"]=False
                    return data
                with patch.object(d,"_win_elements",partial):
                    uncertain=asyncio.run(chat(f"In the background, press Replaced in {title_a}"))
                    assert not uncertain["success"] and counts()==[1,1],uncertain
                print("PASS partial accessibility scan stops before pressing")
                result=asyncio.run(chat(f'Can you click "Replaced" in "{title_a}" without switching windows?'))
                assert result.get("method")=="uia_invoke" and not result["outcome_verified"],result
                assert "unverified" in result["summary"] and counts()==[2,1]
                print("PASS ordinary chat finds a changed button and distinguishes acceptance from verification")
                def rename(code):
                    assert api.PostThreadMessageW(thread,code,0,0)
                    assert child.stdout.readline().strip()=="changed"
                rename(0x8005)
                short = f"Queue {child.pid}"
                title_b = short + SUFFIX
                inventory=asyncio.run(tools._desktop("desktop_look",dict(windows_only=True)))
                assert len(title_b)>256 and title_b in {w["title"] for w in inventory["windows"]}
                assert inspect(title_b)["success"] and not inspect(title_b[:120])["success"]
                print("PASS long titles survive discovery and inspection without accepting a clipped title")
                query = f"In the background, click the Review {child.pid} button in {short} and verify it says Archived."
                for name in ("Queue",f'"{short}"'):
                    miss=asyncio.run(chat(query.replace(short,name)))
                    assert not miss["success"] and counts()==[2,1],miss
                print("PASS arbitrary substrings and shortened literal titles never match")
                invoke = d._win_invoke_button
                def collide(*args):
                    rename(0x8006)
                    return invoke(*args)
                with patch.object(d,"_win_invoke_button",collide):
                    race=asyncio.run(chat(query))
                    assert not race["success"] and counts()==[2,1],race
                ambiguous=asyncio.run(chat(query))
                assert not ambiguous["success"] and counts()==[2,1],ambiguous
                rename(0x8007)
                print("PASS ambiguity blocked both at discovery and after reading the button")
                verified=asyncio.run(chat(query))
                assert title_b in verified.get("summary",""),verified
                print("PASS background chat resolved a document and button without the full title")
                assert verified["success"] and verified["outcome_verified"] and counts()==[2,2],verified
                assert "Archived" in verified["summary"]
                replay=asyncio.run(chat(f'Press Review {child.pid} in {title_b} without taking focus and check it shows Archived'))
                assert not replay["success"] and counts()==[2,2],replay
                print("PASS chat verifies a new status and stops before replaying the same request")
                def duplicate_box(*args,**kwargs):
                    rename(0x800a)
                    return invoke(*args,**kwargs)
                query=f'Uncheck the "Show labels" checkbox in "{title_b}" without taking focus'
                with patch.object(d,"_win_invoke_button",duplicate_box):
                    race=asyncio.run(chat(query))
                assert not race["success"] and box_state()==[[0,2],[0,1]],(race,box_state())
                ambiguous=asyncio.run(chat(query))
                assert not ambiguous["success"] and box_state()==[[0,2],[0,1]],ambiguous
                print("PASS same-window duplicate checkbox blocked before and after discovery")
                rename(0x800b)
                changed=asyncio.run(chat(query))
                assert not changed["success"] and not changed["outcome_verified"] and not changed["retryable"],changed
                assert box_state()==[[0,3],[0,0]],box_state()
                print("PASS duplicate appearing on click leaves outcome unverified without replay")
            assert api.GetForegroundWindow()==prior, "Foreground changed during test"
            print("PASS unaffected sibling and foreground preserved")
        finally:
            if thread:
                api.PostThreadMessageW(thread,0x12,0,0)
            try:
                child.wait(timeout=2)
            except subprocess.TimeoutExpired:
                child.terminate()
                child.wait(timeout=3)


if __name__=="__main__" and sys.platform=="win32":
    if "--fixture" in sys.argv:
        fixture()
    else:
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as temp:
            os.environ.update(XOD_DATA_DIR=temp, XOD_NO_UPDATE_CHECK="1",XOD_SPEECH="off",
                              PYTHON_KEYRING_BACKEND="keyring.backends.null.Keyring")
            sys.path.insert(0,os.environ.get("XOD_BENCH_BACKEND",str(Path(__file__).resolve().parents[2])))
            from app.services import desktop
            run(desktop)
