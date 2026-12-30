"""Compare duplicate Win32 buttons behind the foreground. No mouse or keyboard input."""
import ctypes
from ctypes import wintypes as wt
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time


def fixture():
    api = ctypes.WinDLL("user32", use_last_error=True)
    api.CreateWindowExW.argtypes = [wt.DWORD, wt.LPCWSTR, wt.LPCWSTR, wt.DWORD, ctypes.c_int,
        ctypes.c_int, ctypes.c_int, ctypes.c_int, wt.HWND, wt.HMENU, wt.HINSTANCE, ctypes.c_void_p]
    api.CreateWindowExW.restype = wt.HWND
    api.SetWindowPos.argtypes = [wt.HWND,wt.HWND,ctypes.c_int,ctypes.c_int,ctypes.c_int,ctypes.c_int,wt.UINT]
    windows = []
    for n in range(2):
        # WS_EX_NOACTIVATE | WS_EX_TOOLWINDOW, WS_POPUP
        window = api.CreateWindowExW(0x08000080, "STATIC", "", 0x80000000, 24, 24+n*60, 150, 50,
                                     None, None, None, None)
        button = api.CreateWindowExW(0, "BUTTON", "Review", 0x50000000, 4, 4, 130, 40, window, None, None, None)
        assert window and button and api.SetWindowPos(window,1,0,0,0,0,0x53)
        windows.append([window,button])
    print(json.dumps(windows),flush=True)
    msg = wt.MSG()
    while api.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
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
            (a,_),(b,_) = json.loads(child.stdout.readline())
            thread = api.GetWindowThreadProcessId(a,None)
            first = dict(pid=child.pid, hwnd=a)
            second = dict(pid=child.pid, hwnd=b)
            assert d._win_hwnd_for_app(first)==a and d._win_hwnd_for_app(second)==b
            assert not d._win_hwnd_for_app(dict(pid=os.getpid(),hwnd=a))
            def button(app):
                rows,_ = d._win_elements(app)
                hits = [row for row in rows if row["label"]=="Review"]
                assert len(hits)==1, rows
                return dict(hits[0],_window=(app["pid"],app["hwnd"]))
            x, y = button(first),button(second)
            assert x["_runtime_id"] and x["_runtime_id"] != y["_runtime_id"]
            start = time.monotonic()
            d._check_numbered_control(first,x)
            d._check_numbered_control(second,y)
            print("PASS two distinct UIA buttons verified in",round(1000*(time.monotonic()-start)),"ms")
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
