"""
Xod at the real screen on Windows (services/desktop.py), with the session, windows and accessibility tree stood
in for, and the Win32 calls recorded at the _win_api() boundary (nothing is clicked on this computer):
  - the session is reported honestly: in the signed-in desktop session it can work; in session 0 (a service or an
    SSH shell) it says so and stops there
  - off until its add-on is on; the setup card works on Windows (no "Mac for now")
  - apps that hold passwords or the computer's settings are never used (Settings, the credential broker, password
    managers, by executable name); any other app needs your OK the first time
  - typing goes by paste (ctrl+v) with your clipboard put back; never into a password field; closing/locking
    shortcuts only when asked
  - the Win32 seams themselves: virtual-key codes (cmd means the Windows key), wheel deltas, mouse flags
  - terminal windows are listed from real window data; sending types into the named one; reading exact text says
    it isn't supported on Windows yet; a UIA failure degrades to no controls, never a crash
Runs on Windows only (the Windows CI job runs it; elsewhere it skips).
  python tests/smoke/run_windows_desktop_test.py
"""
import asyncio
import ctypes
import os
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
TMP = Path(tempfile.mkdtemp(prefix="xod-windesktop-"))
os.environ.setdefault("XOD_SPEECH", "off")
os.environ.update({"XOD_DATA_DIR": str(TMP / "data"), "PYTHON_KEYRING_BACKEND": "tests.support.filekeyring.FileKeyring",
                   "XOD_TEST_KEYRING_FILE": str(TMP / "keys.json"), "XOD_NO_UPDATE_CHECK": "1"})
(TMP / "data").mkdir(parents=True)
backend = Path(os.environ.get("XOD_BENCH_BACKEND", str(ROOT))).resolve()
sys.path[:0] = [str(backend), str(ROOT)]

results = []


def check(name, ok, detail=""):
    results.append((name, ok))
    print(f"  {'ok' if ok else 'FAIL'} {name}" + (f"  {detail}" if detail and not ok else ""), flush=True)


if sys.platform != "win32":
    print("skips: Windows only")
    raise SystemExit(0)


class FakeUser32:
    """The user32 half of _win_api(): records the calls the Windows backend makes."""
    def __init__(self):
        self.events = []
        self.cursor = (700.0, 300.0)

    def SetCursorPos(self, x, y):
        self.cursor = (float(x), float(y))
        self.events.append(("cursor", x, y))
        return True

    def GetCursorPos(self, ptr):
        p = ctypes.cast(ptr, ctypes.POINTER(ctypes.c_long))
        p[0], p[1] = int(self.cursor[0]), int(self.cursor[1])
        return True

    def mouse_event(self, flags, dx, dy, data, extra):
        self.events.append(("mouse_event", flags, data))

    def keybd_event(self, vk, scan, flags, extra):
        self.events.append(("keybd", vk, flags))

    def __getattr__(self, name):
        # Anything not faked here (window enumeration, titles, rects) goes to the real user32,
        # whose signatures _win_api() has already declared.
        return getattr(ctypes.windll.user32, name)

    def GetForegroundWindow(self):
        return 0

    def IsIconic(self, hwnd):
        return False

    def ShowWindow(self, hwnd, cmd):
        return True

    def SetForegroundWindow(self, hwnd):
        return True


class FakeWindows:
    """Stands in for the Windows desktop: session, front app, elements, clipboard, launches.
    The low-level seams (_press, _post_mouse, _post_scroll, _cursor) stay real and land on FakeUser32."""
    def __init__(self, d):
        self.d = d
        self.api = FakeUser32()
        self.session = {"session_id": 1, "console_session": 1, "input_desktop": True, "interactive": True}
        self.front = {"name": "Notepad", "bundle": "notepad.exe", "pid": 42}
        self.clipboard = "your own clipboard"
        self.password_focus = False
        self.launched = []
        d._win_native = {**d._win_api(), "user32": self.api}   # real structs/session DLLs, fake user32 boundary
        d._win_session = lambda: dict(self.session)
        d._display = lambda: {"x": -1920.0, "y": 0.0, "w": 1920.0, "h": 1080.0}   # a display left of the primary
        d.front_app = lambda: self.front
        d._app_at = lambda pt: self.front
        d._focused_is_password = lambda: self.password_focus
        d._user_active = lambda: False
        d._clipboard_get = lambda: self.clipboard
        d._clipboard_set = lambda t: setattr(self, "clipboard", t)
        self.sequence = 7
        self.api.GetClipboardSequenceNumber = lambda: self.sequence
        def copy(text, expected):
            assert self.sequence == expected
            self.clipboard = text
            self.sequence += 1
            return self.sequence
        d._win_clipboard_get = lambda: self.clipboard
        d._win_clipboard_set = copy
        d._win_clipboard_clear = lambda expected: copy("", expected)
        d._win_launch_app = lambda name: (self.launched.append(name),
                                          setattr(self, "front", {"name": name, "bundle": d._WIN_APP_EXES.get(name.lower(), ""), "pid": 43}),
                                          (True, ""))[2]

    def screenshot(self):
        from PIL import Image
        return Image.new("RGB", (1280, 720), (30, 30, 40)), 1.5   # _screenshot's contract: already scaled to SHOT_WIDTH

    def elements(self, app=None, budget=2.0):
        els = [{"n": 1, "role": "Button", "label": "Save", "password": False,
                "frame": (-1500.0, 100.0, 100.0, 40.0), "_el": None, "enabled": True},
               {"n": 2, "role": "Edit", "label": "Name", "password": False,
                "frame": (-1400.0, 200.0, 200.0, 30.0), "_el": None, "enabled": True}]
        return els, ["Some window text"]


async def main() -> None:
    from app.services import desktop, packs
    assert Path(desktop.__file__).resolve().parents[2] == backend
    print("Backend", desktop.__file__, flush=True)
    from app.services.desktop import DesktopError
    from app.agent import tools

    definitions = {t["function"]["name"]:t["function"] for t in tools.TOOL_DEFINITIONS}
    check("desktop tools describe Windows", all("Windows" in definitions[k]["description"]
          for k in ("desktop_task","desktop_look","desktop_click","desktop_open_app","terminal_list","terminal_send")))
    check("Windows background controls available to the model",
          {"windows_only","window_title","window_app"} <= definitions["desktop_look"]["parameters"]["properties"].keys()
          and {"background","expect"} <= definitions["desktop_click"]["parameters"]["properties"].keys())
    check("Windows schemas omit Mac-only options", "prefer_ax" not in definitions["desktop_click"]["parameters"]["properties"]
          and "app" not in definitions["terminal_send"]["parameters"]["properties"])
    print("W1 off until its add-on is on; the setup card speaks Windows")
    check("off by default", not desktop.enabled())
    check("supported on Windows", desktop.SUPPORTED and desktop.WIN and not desktop.MAC)
    card = tools._desktop_setup_card({})
    check("setup card doesn't say Mac-only", "Mac for now" not in str(card.get("error") or ""), str(card)[:200])
    packs.set_enabled("desktop-control", True)
    check("on: _screen_on follows SUPPORTED", tools._screen_on())

    note = {"app":"Notepad", "title":"Budget 2025 – Notepad", "_bundle":"notepad.exe"}
    web = {"app":"Google Chrome", "title":"Notepad - Google Chrome", "_bundle":"chrome.exe"}
    check("named app ignores a document named after it",
          desktop._window_candidates([web,note],"Notepad",natural=True)==[note]
          and not desktop._window_candidates([web],"Notepad",natural=True))
    check("natural window lookup requires a full segment or app",
          desktop._window_candidates([note],"budget 2025",natural=True)==[note]
          and not desktop._window_candidates([note],"Budget",natural=True)
          and not desktop._window_candidates([note],"Budget 2025"))

    fake = FakeWindows(desktop)
    desktop._screenshot = fake.screenshot
    real_win_elements = desktop._win_elements
    desktop._win_elements = fake.elements
    api = fake.api

    print("W2 the session, reported honestly")
    p = desktop.permissions()
    check("in the desktop session: supported and ready", p["supported"] and p["platform"] == "windows" and p["screen"] and p["accessibility"] and p["ready"], str(p))
    check("status carries the session", desktop.status()["session_id"] == 1)
    fake.session = {"session_id": 0, "console_session": 1, "input_desktop": False, "interactive": False}
    p = desktop.permissions()
    check("session 0: not ready, and it says which session", not p["screen"] and "session 0" in p["message"], p["message"])
    try:
        desktop._ready()
        check("session 0: _ready refuses", False)
    except DesktopError as e:
        check("session 0: _ready refuses", "session" in str(e), str(e))
    check("waiting can't fix a session", await desktop.wait_for_permissions(0.2) is False)
    fake.session = {"session_id": 1, "console_session": 1, "input_desktop": True, "interactive": True}

    print("W3 which apps")
    for name, bundle in (("Settings", "systemsettings.exe"), ("a password prompt", "credentialuibroker.exe"),
                         ("1Password", "1password.exe"), ("Bitwarden", "bitwarden.exe")):
        r = desktop.check_app({"name": name, "bundle": bundle})
        check(f"{name} is never used", r and r.get("refused"), str(r))
    r = desktop.check_app({"name": "Settings", "bundle": ""})
    check("Settings by name is never used either", r and r.get("refused"), str(r))
    r = desktop.check_app(fake.front)
    check("another app needs your OK the first time", r and r.get("needs_app_ok") and r.get("grant"), str(r))
    desktop.use_grant("not-a-real-token")
    check("a made-up approval key does nothing", "notepad.exe" not in desktop.allowed_apps())
    desktop.use_grant(r["grant"])
    check("the card's key allows exactly that app", "notepad.exe" in desktop.allowed_apps())
    desktop._allow("calc.exe")
    desktop._allow("windowsterminal.exe")

    print("W4 look: screenshot, controls, negative-origin display")
    seen = await desktop.look()
    check("look works", seen["success"] and seen["app"] == "Notepad" and seen["count"] == 2, str(seen)[:200])
    check("screenshot scaled to SHOT_WIDTH", seen["size"] == [1280, 720], str(seen["size"]))
    lines = desktop.element_lines(desktop._state["elements"], desktop._state["scale"])
    check("element centres are in screenshot pixels", "[1] Button \"Save\" at (313,80)" in lines, lines)

    from unittest.mock import patch
    original_front = fake.front
    try:
        first = dict(original_front, hwnd=441)
        second = dict(original_front, hwnd=442)
        fake.front = first
        with patch.object(desktop, "_win_focus_handle", return_value=0):
            _, observation = await desktop.task_look()
            from app.services.activity import origin
            outsider = origin.set("chat:another")
            try:
                for args in ((1,None,None),(None,100,100)):
                    try:
                        desktop._target(*args)
                    except desktop.DesktopError:
                        refused = True
                    else:
                        refused = False
                    check("another chat cannot reuse a screenshot "+str(args[0]), refused)
            finally:
                origin.reset(outsider)
            for scenario in ("sibling window", "relabel", "replaced", "disabled", "overlap"):
                fake.front = first
                await desktop.look()
                api.events.clear()
                desktop._state.update(stop=False, left_at=None)
                def later(app=None,budget=2.0):
                    rows, text = fake.elements()
                    if scenario=="relabel":
                        rows[0]["label"]="Delete"
                    if scenario=="replaced":
                        rows[0]["_runtime_id"]=(77,99)
                    if scenario=="disabled":
                        rows[0]["enabled"]=False
                    if scenario=="overlap":
                        rows[0]["frame"]=(-1200.0,100.0,100.0,40.0)
                    return rows,text
                with patch.object(desktop, "_win_elements", later):
                    if scenario=="sibling window":
                        fake.front = second
                    if scenario=="overlap":
                        await desktop.look()
                token = desktop._input_window.set({**first, **observation}) if scenario=="overlap" else None
                try:
                    with patch.object(desktop, "_win_elements", fake.elements if scenario=="overlap" else later):
                        try:
                            await desktop.click(element=1)
                        except desktop.DesktopError:
                            pass
                    hits = [e for e in api.events if e[0]=="mouse_event" and e[1]==2]
                    if scenario=="overlap":
                        check("concurrent look keeps original button coordinates", len(hits)==1 and
                              ("cursor",-1450,120) in api.events, str(api.events[-4:]))
                    else:
                        check("stale numbered control blocked "+scenario, not hits, str(hits))
                finally:
                    if token is not None:
                        desktop._input_window.reset(token)
    finally:
        fake.front = original_front
        desktop._state.update(stop=False, left_at=None)
        await desktop.look()

    print("W5 click, drag, scroll at the Win32 boundary")
    api.events.clear()
    r = await desktop.click(element=1)
    me = [e for e in api.events if e[0] == "mouse_event"]
    check("click posts left down/up at the element centre", r["success"] and ("mouse_event", 0x0002, 0) in me and ("mouse_event", 0x0004, 0) in me
          and ("cursor", -1450, 120) in api.events, str(api.events))
    api.events.clear()
    r = await desktop.drag(x1=0, y1=0, x2=10, y2=10)
    me = [e[1] for e in api.events if e[0] == "mouse_event"]
    check("drag is a down, moves, and an up", me[0] == 0x0002 and me[-1] == 0x0004, str(me))
    from unittest.mock import patch
    original = desktop._post_mouse
    for scenario in ("replacement", "takeover", "stop", "drag_error", "move_error", "drag_takeover", "control", "normal_double"):
        api.events.clear()
        desktop._state.update(stop=False, left_at=None)
        target = dict(fake.front, hwnd=41, control=50)
        current = dict(target)
        def post(kind, pt, *args):
            if scenario=="drag_error" and kind=="drag":
                raise desktop.DesktopError("injected drag error")
            original(kind,pt,*args)
            if scenario=="replacement" and kind=="up":
                current["hwnd"]=42
            if scenario=="control" and kind=="up":
                current["control"]=51
            if (scenario=="takeover" and kind=="move") or (scenario=="drag_takeover" and kind=="drag"):
                api.cursor=(555.0,666.0)
            if scenario=="stop" and kind=="drag":
                desktop._state["stop"]=True
        stopped = False
        with (patch.object(desktop,"_post_mouse",post),
              patch.object(desktop,"_app_at",lambda pt:dict(current)),
              patch.object(api,"SetCursorPos", (lambda x,y:False) if scenario=="move_error" else api.SetCursorPos)):
            try:
                if scenario in ("drag_error","drag_takeover","stop"):
                    await desktop.drag(x1=0,y1=0,x2=100,y2=100)
                else:
                    await desktop.click(x=30,y=40,clicks=2)
            except desktop.DesktopError:
                stopped = True
            finally:
                desktop._state.update(stop=False,left_at=None)
        flags = [e[1] for e in api.events if e[0]=="mouse_event"]
        expected = [] if scenario in ("takeover","move_error") else [2,4]* (2 if scenario=="normal_double" else 1)
        ok = flags==expected and stopped==(scenario!="normal_double")
        if scenario in ("takeover","drag_takeover"):
            ok = ok and api.cursor==(555.0,666.0)
        if scenario=="stop":
            ok = ok and api.cursor!=(-1770.0,150.0)
        check("pointer "+scenario,ok,str((flags,stopped,api.cursor)))
    # Pause in a real worker thread with a fake button held. Cancellation must
    # release that button before the coroutine returns, without finishing the drag.
    import threading
    started = asyncio.Event()
    release = threading.Event()
    loop = asyncio.get_running_loop()
    def paused(kind, pt, *args):
        original(kind,pt,*args)
        if kind=="drag" and not release.is_set():
            loop.call_soon_threadsafe(started.set)
            release.wait(3)
    api.events.clear()
    with patch.object(desktop,"_post_mouse",paused):
        drag = asyncio.create_task(desktop.drag(x1=0,y1=0,x2=100,y2=100))
        try:
            await asyncio.wait_for(started.wait(),2)
            try:
                await desktop.click(x=50,y=50)
            except desktop.DesktopError as err:
                check("concurrent pointer input rejected", "another operation" in str(err))
            else:
                check("concurrent pointer input rejected",False)
            drag.cancel()
            await asyncio.sleep(0)
        finally:
            release.set()
            await asyncio.gather(drag,return_exceptions=True)
        flags = [e[1] for e in api.events if e[0]=="mouse_event"]
        check("cancelled worker releases before returning",drag.cancelled() and flags==[2,4]
              and api.cursor!=(-1770.0,150.0),str((flags,api.cursor)))
    desktop._state.update(stop=False,left_at=None)
    api.events.clear()
    r = await desktop.scroll(direction="down", amount=5)
    me = [e for e in api.events if e[0] == "mouse_event"]
    check("scroll down is a negative wheel delta, 120 a line", me == [("mouse_event", 0x0800, (-600) & 0xFFFFFFFF)], str(me))

    print("W6 typing: by paste, clipboard put back, never into a password")
    api.events.clear()
    r = await desktop.type_text("hello windows")
    kb = [e for e in api.events if e[0] == "keybd"]
    check("typed by paste", r["success"] and "by paste" in r["did"], str(r))
    check("paste is ctrl+v: VK_CONTROL and VK_V go down and up", ("keybd", 0x11, 0) in kb and ("keybd", 0x56, 0) in kb and ("keybd", 0x56, 2) in kb, str(kb))
    check("your clipboard is put back", fake.clipboard == "your own clipboard", fake.clipboard)
    real_press = desktop._press
    def user_copy(keys, **kwargs):
        real_press(keys, **kwargs)
        desktop._win_clipboard_set("new copy", fake.sequence)
    desktop._press = user_copy
    await desktop.type_text("second paste")
    check("a new copy during paste survives", fake.clipboard == "new copy")
    def failed_press(keys, **kwargs):
        raise DesktopError("synthetic input error")
    desktop._press = failed_press
    try:
        await desktop.type_text("failed paste")
    except DesktopError:
        check("original text restored on key failure", fake.clipboard == "new copy")
    else:
        check("original text restored on key failure", False)
    desktop._press = real_press
    real_set = desktop._win_clipboard_set
    real_key = api.keybd_event
    for mode in ("copy", "late_copy", "focus", "stop", "error", "malformed", "normal"):
        api.events.clear()
        saved_front = fake.front
        fake.clipboard = "original"
        def dispatch(vk, scan, flags, extra):
            if mode=="error" and vk==0x56 and not flags:
                raise DesktopError("injected key failure")
            real_key(vk, scan, flags, extra)
            if vk==0x11 and not flags:
                if mode=="focus":
                    fake.front = dict(saved_front,pid=99)
                if mode=="stop":
                    desktop._state["stop"]=True
            if vk==0x56 and flags and mode=="copy":
                real_set("user copy",fake.sequence)
        def restore(text, expected):
            seq = real_set(text, expected)
            if mode=="late_copy" and text=="original":
                real_set("user copy",seq)
            return seq
        stopped = False
        try:
            with patch.object(api,"keybd_event",dispatch),patch.object(desktop,"_win_clipboard_set",restore):
                if mode=="malformed":
                    await desktop.key("unsupported+v")
                else:
                    await desktop.type_text("example",enter=True)
        except DesktopError:
            stopped = True
        finally:
            fake.front = saved_front
            desktop._state.update(stop=False,left_at=None)
        keys = [(e[1],e[2]) for e in api.events if e[0]=="keybd"]
        expected = [(17,0),(86,0),(86,2),(17,2)]
        if mode=="normal":
            expected += [(13,0),(13,2)]
        elif mode in ("focus","stop","error"):
            expected = [(17,0),(17,2)]
        elif mode=="malformed":
            expected = []
        check("keyboard "+mode, stopped==(mode!="normal") and keys==expected and
              fake.clipboard==("user copy" if mode in ("copy","late_copy") else "original"),
              str((stopped,keys,fake.clipboard)))
    for shortcut in ("ctrl++v", "ctrl+control+v", "ctrl+"):
        api.events.clear()
        try:
            await desktop.key(shortcut)
        except DesktopError:
            check("no partial shortcut "+shortcut,not any(e[0]=="keybd" for e in api.events))
        else:
            check("no partial shortcut "+shortcut,False)
    pending = asyncio.Event()
    wait_for_return = desktop._wait_for_return
    def notify_pending():
        loop.call_soon_threadsafe(pending.set)
        wait_for_return()
    api.events.clear()
    with patch.object(desktop,"_wait_for_return", notify_pending):
        typing = asyncio.create_task(desktop.type_text("draft",enter=True))
        try:
            await asyncio.wait_for(pending.wait(), 3)
            try:
                await desktop.key("tab")
            except DesktopError as err:
                check("other shortcut blocked while Enter pending", "another operation" in str(err))
            else:
                check("other shortcut blocked while Enter pending",False)
        finally:
            typing.cancel()
            await asyncio.gather(typing,return_exceptions=True)
    keys = [(e[1],e[2]) for e in api.events if e[0]=="keybd"]
    check("cancelling after paste skips Enter and restores clipboard",typing.cancelled()
          and keys==[(17,0),(86,0),(86,2),(17,2)] and fake.clipboard=="original",str(keys))

    def changed_before_paste(text, expected):
        seq = real_set(text, expected)
        real_set("copied before paste", seq)
        return seq
    desktop._win_clipboard_set = changed_before_paste
    api.events.clear()
    try:
        await desktop.type_text("private", enter=True)
    except DesktopError:
        check("clipboard race prevents paste and Enter",
              not any(e[0] == "keybd" for e in api.events) and fake.clipboard == "copied before paste")
    else:
        check("clipboard race prevents paste and Enter", False)
    desktop._win_clipboard_set = real_set
    fake.password_focus = True
    r = await desktop.type_text("hunter2")
    check("a password field is refused", r.get("refused") is True, str(r))
    fake.password_focus = False

    print("W7 keys: dangerous ones only when asked; cmd is the Windows key")
    r = await desktop.key("alt+f4")
    check("alt+f4 without asking is refused", r.get("refused") is True, str(r))
    api.events.clear()
    r = await desktop.key("alt+f4", asked="close this app")
    kb = [e for e in api.events if e[0] == "keybd"]
    check("alt+f4 when asked for close posts VK_MENU + VK_F4", r["success"] and ("keybd", 0x12, 0) in kb and ("keybd", 0x73, 0) in kb, str(kb))
    r = await desktop.key("win+l")
    check("win+l without asking is refused", r.get("refused") is True, str(r))
    api.events.clear()
    await desktop.key("cmd+t")
    kb = [e for e in api.events if e[0] == "keybd"]
    check("cmd posts the left Windows key", ("keybd", 0x5B, 0) in kb, str(kb))
    pt = desktop._cursor()
    check("cursor reads back through GetCursorPos", pt == api.cursor, str(pt))

    print("W8 open_app")
    r = await desktop.open_app("Settings")
    check("Settings never opens", r.get("refused") is True, str(r))
    r = await desktop.open_app("Calculator")
    check("a new app is launched by name and comes to the front", r["success"] and "Calculator" in fake.launched, str(r) + str(fake.launched))
    fake.front = {"name": "Notepad", "bundle": "notepad.exe", "pid": 42}

    print("W9 terminals on Windows")
    wins = [{"app": "Windows Terminal", "title": "PowerShell", "x": 0, "y": 0, "w": 900, "h": 600,
             "_hwnd": 555, "_pid": 77, "_bundle": "windowsterminal.exe"},
            {"app": "Google Chrome", "title": "Example", "x": 0, "y": 0, "w": 900, "h": 600,
             "_hwnd": 556, "_pid": 78, "_bundle": "chrome.exe"}]
    desktop._win_windows_raw = lambda: wins
    ts = desktop.terminals()
    check("only the terminal window is listed, by its handle", len(ts["terminals"]) == 1 and ts["terminals"][0]["window"] == 555 and ts["terminals"][0]["tab"] == 1, str(ts))
    try:
        desktop.terminal_read()
        check("reading exact text says not supported yet", False)
    except DesktopError as e:
        check("reading exact text says not supported yet", "desktop_look" in str(e), str(e))
    sent = []
    desktop._type_now = lambda text, enter, app=None: sent.append((text, enter))
    desktop._win_focus_handle = lambda app: 42
    focused = []
    def focus(hwnd):
        focused.append(hwnd)
        fake.front = dict(name="Windows Terminal", bundle="windowsterminal.exe", pid=77, hwnd=hwnd)
        return True
    desktop._win_focus_window = focus
    wins.append(dict(wins[0], _hwnd=559))
    r = await desktop.terminal_send("echo hello", window=555)
    check("send types into the named window", r["success"] and sent == [("echo hello", True)], str(r) + str(sent))

    check("send focused the exact HWND among two terminals", focused == [555], str(focused))
    desktop._win_focus_window = lambda hwnd: focus(559)
    try:
        await desktop.terminal_send("echo wrong", window=555)
    except DesktopError as exc:
        check("wrong terminal window prevents sending", "window changed" in str(exc) and len(sent)==1)
    else:
        check("wrong terminal window prevents sending", False)

    print("W10 UIA failure degrades to no controls, never a crash")
    desktop._win_elements = real_win_elements
    desktop._win_hwnd_for_app = lambda app=None: 123

    def boom():
        raise RuntimeError("no UIA")
    desktop._win_uia_open = boom
    got = desktop._win_elements({"name": "X", "bundle": "x.exe", "pid": 1})
    check("elements degrade", got == ([], []), repr(got))


asyncio.run(main())
failed = [n for n, ok in results if not ok]
print(f"\n{len(results) - len(failed)}/{len(results)} checks passed" + (f"; FAILED: {failed}" if failed else ""))
raise SystemExit(1 if failed else 0)
