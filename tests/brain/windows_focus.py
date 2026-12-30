"""Opt-in Windows focus probe. Only sends CDP input to its own temporary Edge page."""
import ctypes
from ctypes import wintypes
import json
import os
import subprocess
import tempfile
import threading
import time
from contextlib import contextmanager
from pathlib import Path
from urllib.request import urlopen

import psutil
import win32gui
import win32process
from websockets.sync.client import connect


def edge_page(profile, url, proc):
    for _ in range(120):
        if proc.poll() is not None:
            raise RuntimeError("Test Edge exited before opening the editor")
        try:
            port = int((profile / "DevToolsActivePort").read_text().splitlines()[0])
            with urlopen(f"http://127.0.0.1:{port}/json", timeout=.5) as res:
                for tab in json.load(res):
                    if tab["type"] == "page" and tab["url"] == url:
                        return tab["webSocketDebuggerUrl"]
        except (OSError, ValueError, IndexError):
            pass
        time.sleep(.1)
    raise RuntimeError("Disposable editor did not open")


class GuiThreadInfo(ctypes.Structure):
    _fields_ = [("cbSize",wintypes.DWORD),("flags",wintypes.DWORD),
                *((name,wintypes.HWND) for name in ("active","focus","capture","menu","move","caret")),
                ("caretRect",wintypes.RECT)]


def keyboard_in_editor(hwnd, control):
    """Check the foreground input queue, including child windows of the editor."""
    # A minimized Edge window can keep both foreground and queue handles
    # even after its document has blurred.
    if win32gui.IsIconic(hwnd) or not win32gui.IsWindowVisible(hwnd) or not win32gui.IsWindowEnabled(hwnd):
        return False
    info = GuiThreadInfo()
    info.cbSize = ctypes.sizeof(info)
    if not ctypes.windll.user32.GetGUIThreadInfo(0,ctypes.byref(info)):
        return None
    return info.active==hwnd and info.focus==control and (
        info.focus==hwnd or bool(win32gui.IsChild(hwnd,info.focus)))


def watch(hwnd, control, ready, done, stats, chrome_pid):
    user = ctypes.windll.user32
    start = time.monotonic()
    edge_pid = win32process.GetWindowThreadProcessId(hwnd)[1]
    callback = ctypes.WINFUNCTYPE(None, ctypes.c_void_p, ctypes.c_ulong, ctypes.c_void_p,
                                 ctypes.c_long, ctypes.c_long, ctypes.c_ulong, ctypes.c_ulong)

    @callback
    def changed(hook, event, window, obj, child, thread, millis):
        gui = keyboard_in_editor(hwnd, control)
        delay = (ctypes.windll.kernel32.GetTickCount()-millis) & 0xffffffff
        if event == 0x8005:
            if gui is not True:
                stats["focus_misses"] += 1
            return
        if window == hwnd:
            stats["returns"].append([round(time.monotonic()-start,3),millis])
        if window != hwnd:
            stats["departures"] += 1
            try:
                pid = win32process.GetWindowThreadProcessId(window)[1]
                kind = "Chrome" if pid==chrome_pid else "Edge" if pid==edge_pid else "other"
                if kind == "other" and pid:
                    kind = psutil.Process(pid).name()
            except Exception:
                kind = "unknown"
            try:
                details = dict(ms=millis,active=win32gui.GetForegroundWindow()==window,
                               editor_active=win32gui.GetForegroundWindow()==hwnd,
                               visible=bool(win32gui.IsWindowVisible(window)),
                               window_class=win32gui.GetClassName(window) if kind=="Chrome" else None)
                if kind == "Chrome":
                    left, top, right, bottom = win32gui.GetWindowRect(window)
                    details.update(size=[right-left, bottom-top],
                                   owned=bool(win32gui.GetWindow(window, 4)),
                                   object_id=obj, child_id=child,
                                   noactivate=bool(win32gui.GetWindowLong(window, -20) & 0x08000000))
            except Exception:
                details = dict(ms=millis)
            details.update(editor_keyboard=gui,callback_delay_ms=delay)
            stats["details"].append(details)
            stats["events"].append([round(time.monotonic()-start,3),kind])

    user.SetWinEventHook.restype = ctypes.c_void_p
    hook = user.SetWinEventHook(3, 3, None, changed, 0, 0, 0)  # EVENT_SYSTEM_FOREGROUND
    if not hook:
        return
    focus_hook = sink = atom = None
    try:
        # Independently record shell activation and taskbar flashes. Keep WinEvents
        # as a separate signal even when both the shell and keyboard stay put.
        events = stats["shell_events"] = []
        message = win32gui.RegisterWindowMessage("SHELLHOOK")
        def on_shell(window, msg, code, other):
            signal = {4:"activated", 0x8004:"rude-activated", 0x8006:"flash"}.get(code)
            if signal:
                try:
                    pid = win32process.GetWindowThreadProcessId(other)[1]
                    source = "Chrome" if pid == chrome_pid else "Edge" if pid == edge_pid else "other"
                except Exception:
                    source = "unknown"
                events.append([round(time.monotonic()-start,3), signal, source])
            return 0

        wc = win32gui.WNDCLASS()
        wc.lpszClassName = "XodFocusObserver" + str(time.monotonic_ns())
        wc.lpfnWndProc = {message:on_shell}
        atom = win32gui.RegisterClass(wc)
        sink = win32gui.CreateWindow(atom, "", 0, 0, 0, 0, 0, 0, 0, wc.hInstance, None)
        stats["shell_registered"] = bool(user.RegisterShellHookWindow(wintypes.HWND(sink)))
        focus_hook = user.SetWinEventHook(0x8005,0x8005,None,changed,0,0,0)  # EVENT_OBJECT_FOCUS
        if not focus_hook:
            return
        ready.set()
        while not done.is_set():
            # Wake for WinEvents immediately, even between regular samples.
            user.MsgWaitForMultipleObjects(0,None,False,10,0x04ff)
            win32gui.PumpWaitingMessages()
            stats["samples"] += 1
            if keyboard_in_editor(hwnd, control) is not True:
                stats["keyboard_away"] += 1
            if win32gui.GetForegroundWindow() != hwnd:
                stats["away"] += 1
        win32gui.PumpWaitingMessages()
        stats["monitor_completed"] = True
    finally:
        if sink:
            user.DeregisterShellHookWindow(wintypes.HWND(sink))
            win32gui.DestroyWindow(sink)
        if atom:
            win32gui.UnregisterClass(atom,wc.hInstance)
        if focus_hook:
            user.UnhookWinEvent(ctypes.c_void_p(focus_hook))
        user.UnhookWinEvent(ctypes.c_void_p(hook))


@contextmanager
def editor(stats, chrome_pid):
    exe = Path(os.environ["ProgramFiles(x86)"]) / "Microsoft/Edge/Application/msedge.exe"
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as root:
        profile = Path(root) / "profile"
        page = Path(root) / "editor.html"
        page.write_text("""<title>XOD focus test</title>
            <h2>Temporary Edge typing test</h2><p>This window closes automatically.</p>
            <textarea id="draft" rows="10" cols="55" autofocus></textarea>
            <script>window.losses=0; window.onblur=()=>losses++; draft.onblur=()=>losses++;</script>""")
        proc = subprocess.Popen([str(exe), "--user-data-dir="+str(profile), "--remote-debugging-port=0",
            "--guest", "--disable-sync", "--disable-background-networking",
            "--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE localhost",
            "--no-first-run", "--no-default-browser-check", "--disable-background-mode",
            "--window-size=560,440", "--app="+page.as_uri()], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        try:
            with connect(edge_page(profile,page.as_uri(),proc),open_timeout=3,close_timeout=1) as ws:
                seq = 0
                def send(method, **params):
                    nonlocal seq
                    seq += 1
                    ws.send(json.dumps(dict(id=seq,method=method,params=params)))
                    while True:
                        result = json.loads(ws.recv(timeout=3))
                        if result.get("id")==seq:
                            return result["result"]
                def read(js):
                    return send("Runtime.evaluate",expression=js,returnByValue=True)["result"]["value"]
                send("Page.bringToFront")
                stable = None
                for attempt in range(180):
                    hwnd = win32gui.GetForegroundWindow()
                    if (hwnd and win32process.GetWindowThreadProcessId(hwnd)[1] == proc.pid
                            and read("document.hasFocus()") and "[Guest]" in win32gui.GetWindowText(hwnd)):
                        if stable is None:
                            stable = time.monotonic()
                        elif time.monotonic()-stable >= 2:
                            break
                    else:
                        stable = None
                    if attempt==10 and stable is None:
                        print("Waiting for test editor",proc.pid,flush=True)
                        # Restore only our own temporary editor during setup.
                        # Never reactivate it after the focus monitor starts.
                        def restore(window, _):
                            if (win32process.GetWindowThreadProcessId(window)[1] == proc.pid
                                    and win32gui.GetWindowText(window) == "XOD focus test - [Guest]"):
                                win32gui.ShowWindow(window, 6)  # SW_MINIMIZE
                                win32gui.ShowWindow(window, 9)  # SW_RESTORE
                        win32gui.EnumWindows(restore,None)
                        send("Page.bringToFront")
                        read("window.focus();draft.focus();true")
                    if attempt in (18,48) and stable is None:
                        owned=bool(hwnd and win32process.GetWindowThreadProcessId(hwnd)[1]==proc.pid)
                        print("Editor setup",owned,read("[document.hasFocus(), document.visibilityState, document.activeElement===draft]"),
                              win32gui.GetWindowText(hwnd) if owned else "",flush=True)
                    time.sleep(.25)
                else:
                    raise RuntimeError("Edge test window did not receive foreground at launch")
                assert read("draft.focus();losses=0;document.hasFocus() && document.activeElement===draft")
                from app.services import desktop
                target = dict(hwnd=hwnd,pid=proc.pid)
                control = desktop._win_focus_handle(target)
                assert control, "Edge editor has no keyboard focus"
                done, ready = threading.Event(), threading.Event()
                stats.update(keyboard_away=0,focus_misses=0,samples=0,departures=0,away=0,events=[],returns=[],details=[])
                typed, errors = [], []
                def type_text():
                    try:
                        while not done.wait(.12):
                            char = str(len(typed)%10)
                            send("Input.insertText",text=char)
                            typed.append(char)
                    except Exception as exc:
                        errors.append(exc)
                observer = threading.Thread(target=watch,args=(hwnd,control,ready,done,stats,chrome_pid))
                writer = threading.Thread(target=type_text)
                observer.start()
                try:
                    assert ready.wait(3), "Windows foreground hook failed"
                    writer.start()
                    start = time.monotonic()
                    yield hwnd
                    stats["chat_seconds"] = round(time.monotonic()-start,2)
                finally:
                    done.set()
                    observer.join()
                    if writer.ident:
                        writer.join()
                if errors:
                    raise errors[0]
                focus, losses, text = read("[document.hasFocus() && document.activeElement===draft,losses,draft.value]")
                try:
                    stats["same_control"] = desktop._win_focus_handle(target)==control
                except desktop.DesktopError:
                    stats["same_control"] = False
                stats.update(chars=len(typed),exact=text=="".join(typed),focused=focus,blur=losses)
                # A Windows foreground event can be delivered for an inactive
                # Chrome window. Report keyboard evidence independently without
                # discarding even transient events from the strict check.
                stats["keyboard_intact"] = bool(
                    stats.get("monitor_completed") and stats["samples"] and len(typed)>=3
                    and stats["exact"] and focus and stats["same_control"]
                    and not (losses or stats["away"] or stats["keyboard_away"] or stats["focus_misses"])
                    and all(d.get("editor_keyboard") is True and d.get("editor_active") is True
                            and d.get("active") is False for d in stats["details"]))
                stats["ok"] = (stats["keyboard_intact"] and not stats["departures"]
                               and stats.get("shell_registered") is True and not any(
                                   signal != "flash" or source == "Chrome"
                                   for _, signal, source in stats["shell_events"]))
                ws.send(json.dumps(dict(id=seq+1,method="Browser.close")))
                proc.wait(timeout=6)
        finally:
            if proc.poll() is None:
                proc.terminate()
                proc.wait(timeout=6)


@contextmanager
def chrome_editor(stats, profile):
    """Type in an unsaved note while XOD uses a different tab of this Guest window."""
    from app.services import desktop
    source, = profile.tabs()
    inbox = source["id"]

    def evaluate(tab, js, **opts):
        return profile.call("Runtime.evaluate", target=tab, expression=js,
                            returnByValue=True, **opts)["result"].get("value")

    evaluate(inbox, "void window.open('about:blank','_blank')", userGesture=True)
    for _ in range(60):
        notes = [t["id"] for t in profile.tabs() if t["id"] != inbox and t["url"] == "about:blank"]
        if len(notes) == 1:
            break
        time.sleep(.05)
    note, = notes
    try:
        def window_id(tab):
            return profile.call("Browser.getWindowForTarget", target=tab)["windowId"]
        assert window_id(note) == window_id(inbox)
        profile.call("Page.bringToFront", target=note)
        evaluate(note, """document.title='XOD typing test';
            document.body.innerHTML='<h2>Temporary typing test</h2><textarea id="draft" rows="8" cols="45"></textarea>';
            draft.value='Unsaved note: ';draft.focus();draft.setSelectionRange(14,14);true""")
        for _ in range(80):
            hwnd = win32gui.GetForegroundWindow()
            if (hwnd and win32process.GetWindowThreadProcessId(hwnd)[1] == profile.proc.pid
                    and evaluate(note,"document.hasFocus() && !document.hidden && document.activeElement===draft")):
                break
            time.sleep(.05)
        else:
            raise AssertionError("Guest note did not receive keyboard focus")
        app = dict(pid=profile.proc.pid, hwnd=hwnd)
        control = desktop._win_focus_handle(app)
        assert control and evaluate(inbox, "document.hidden")
        assert evaluate(note, """window.losses=0;window.hides=0;
            window.onblur=()=>losses++; draft.onblur=()=>losses++;
            document.onvisibilitychange=()=>hides++; document.hasFocus() && !document.hidden""")
        stats.update(surface="Chrome sibling tab",keyboard_away=0,focus_misses=0,samples=0,
                     departures=0,away=0,events=[],returns=[],details=[])
        done, ready = threading.Event(), threading.Event()
        observer = threading.Thread(target=watch,args=(hwnd,control,ready,done,stats,profile.proc.pid))
        typed, errors = [], []
        def type_notes():
            try:
                while not done.wait(.16):
                    char = str(len(typed)%10)
                    profile.call("Input.insertText", target=note, text=char)
                    typed.append(char)
            except Exception as exc:
                errors.append(exc)
        writer = threading.Thread(target=type_notes)
        observer.start()
        try:
            assert ready.wait(3)
            writer.start()
            start=time.monotonic()
            yield hwnd
            stats["chat_seconds"]=round(time.monotonic()-start,2)
        finally:
            done.set()
            observer.join()
            if writer.ident:
                writer.join()
        if errors:
            raise errors[0]
        focused, blur, hides, text = evaluate(note, """[
            document.hasFocus() && !document.hidden && document.activeElement===draft,
            losses,hides,draft.value]""")
        stats.update(chars=len(typed),exact=text=="Unsaved note: "+"".join(typed),focused=focused,
                     blur=blur,visibility_changes=hides,same_control=keyboard_in_editor(hwnd,control) is True)
        stats["keyboard_intact"]=bool(stats.get("monitor_completed") and stats["samples"] and len(typed)>=3
            and stats["exact"] and focused and stats["same_control"] and not (
                blur or hides or stats["away"] or stats["keyboard_away"] or stats["focus_misses"]))
        stats["ok"]=stats["keyboard_intact"] and not stats["departures"]
    finally:
        profile.call("Target.closeTarget", target=inbox, targetId=note)
        for _ in range(80):
            if not any(t["id"]==note for t in profile.tabs()):
                break
            time.sleep(.05)


if __name__ == "__main__":
    # Positive control. Only minimize the disposable editor owned by this test.
    import sys
    # Invoke --check-startup PID immediately after starting the installed XOD.
    if len(sys.argv) == 3 and sys.argv[1] == "--check-startup":
        pid = int(sys.argv[2])
        assert psutil.Process(pid).name().casefold() == "xod.exe"
        sys.path.insert(0, os.environ.get("XOD_BENCH_BACKEND", str(Path(__file__).resolve().parents[2])))

        def main_visible():
            found = []
            def observe(hwnd, _):
                if (win32process.GetWindowThreadProcessId(hwnd)[1] == pid and
                        win32gui.GetClassName(hwnd) == "Chrome_WidgetWin_1" and win32gui.IsWindowVisible(hwnd)):
                    left, top, right, bottom = win32gui.GetWindowRect(hwnd)
                    if right-left >= 900 and bottom-top >= 600:
                        found.append(hwnd)
            win32gui.EnumWindows(observe, None)
            return bool(found)

        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as data:
            os.environ.update(XOD_DATA_DIR=data, XOD_NO_UPDATE_CHECK="1", XOD_SPEECH="off")
            outcome = {}
            with editor(outcome, None):
                assert not main_visible(), "Editor started too late to test startup"
                deadline = time.monotonic() + 45
                while not main_visible():
                    assert time.monotonic() < deadline, "XOD main window did not appear"
                    time.sleep(.08)
                time.sleep(2)
                assert main_visible()
            print(json.dumps(outcome))
            assert outcome["ok"] and not outcome["shell_events"], outcome
        raise SystemExit(0)
    if sys.argv[1:] != ["--check-loss"]:
        raise SystemExit("Pass --check-loss to briefly minimize a temporary Edge editor.")
    sys.path.insert(0,os.environ.get("XOD_BENCH_BACKEND",str(Path(__file__).resolve().parents[2])))
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as data:
        os.environ.update(XOD_DATA_DIR=data,XOD_NO_UPDATE_CHECK="1",XOD_SPEECH="off")
        outcome = {}
        with editor(outcome,None) as test_window:
            from app.services import desktop
            target = dict(hwnd=test_window,pid=win32process.GetWindowThreadProcessId(test_window)[1])
            time.sleep(.5)
            assert win32gui.GetForegroundWindow()==test_window
            win32gui.ShowWindow(test_window,6)
            try:
                time.sleep(.5)
                outcome["minimized"]=bool(win32gui.IsIconic(test_window))
                print("Minimize control",outcome["minimized"],"foreground",win32gui.GetForegroundWindow()==test_window,flush=True)
                assert outcome["minimized"], "Windows did not minimize the test editor"
                try:
                    desktop._win_focus_handle(target)
                except desktop.DesktopError:
                    outcome["stale_rejected"]=True
                else:
                    raise AssertionError("Minimized editor accepted as a keyboard destination")
            finally:
                win32gui.ShowWindow(test_window,9)
            time.sleep(.5)
        print(json.dumps(outcome))
        assert outcome["keyboard_away"] and outcome["blur"] and not outcome["ok"] and not outcome["keyboard_intact"]
        print("PASS deliberate keyboard focus loss detected and minimized window rejected")
