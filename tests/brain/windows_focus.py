"""Opt-in Windows focus probe. Only sends CDP input to its own temporary Edge page."""
import ctypes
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


def watch(hwnd, ready, done, stats, chrome_pid):
    user = ctypes.windll.user32
    start = time.monotonic()
    edge_pid = win32process.GetWindowThreadProcessId(hwnd)[1]
    callback = ctypes.WINFUNCTYPE(None, ctypes.c_void_p, ctypes.c_ulong, ctypes.c_void_p,
                                 ctypes.c_long, ctypes.c_long, ctypes.c_ulong, ctypes.c_ulong)

    @callback
    def changed(hook, event, window, obj, child, thread, millis):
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
            except Exception:
                details = dict(ms=millis)
            stats["details"].append(details)
            stats["events"].append([round(time.monotonic()-start,3),kind])

    user.SetWinEventHook.restype = ctypes.c_void_p
    hook = user.SetWinEventHook(3, 3, None, changed, 0, 0, 0)  # EVENT_SYSTEM_FOREGROUND
    if not hook:
        return
    try:
        ready.set()
        while not done.wait(.01):
            win32gui.PumpWaitingMessages()
            stats["samples"] += 1
            if win32gui.GetForegroundWindow() != hwnd:
                stats["away"] += 1
        win32gui.PumpWaitingMessages()
    finally:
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
                    if attempt==10:
                        print("Waiting for test editor",proc.pid,flush=True)
                    time.sleep(.25)
                else:
                    raise RuntimeError("Edge test window did not receive foreground at launch")
                assert read("draft.focus();losses=0;document.hasFocus() && document.activeElement===draft")
                done, ready = threading.Event(), threading.Event()
                stats.update(samples=0,departures=0,away=0,events=[],returns=[],details=[])
                typed, errors = [], []
                def type_text():
                    try:
                        while not done.wait(.12):
                            char = str(len(typed)%10)
                            send("Input.insertText",text=char)
                            typed.append(char)
                    except Exception as exc:
                        errors.append(exc)
                observer = threading.Thread(target=watch,args=(hwnd,ready,done,stats,chrome_pid))
                writer = threading.Thread(target=type_text)
                observer.start()
                try:
                    assert ready.wait(3), "Windows foreground hook failed"
                    writer.start()
                    start = time.monotonic()
                    yield
                    stats["chat_seconds"] = round(time.monotonic()-start,2)
                finally:
                    done.set()
                    observer.join()
                    if writer.ident:
                        writer.join()
                if errors:
                    raise errors[0]
                focus, losses, text = read("[document.hasFocus() && document.activeElement===draft,losses,draft.value]")
                stats.update(chars=len(typed),exact=text=="".join(typed),focused=focus,blur=losses)
                stats["ok"] = bool(stats["samples"] and len(typed)>=3 and stats["exact"] and focus
                                   and not (losses or stats["departures"] or stats["away"]))
                ws.send(json.dumps(dict(id=seq+1,method="Browser.close")))
                proc.wait(timeout=6)
        finally:
            if proc.poll() is None:
                proc.terminate()
                proc.wait(timeout=6)
