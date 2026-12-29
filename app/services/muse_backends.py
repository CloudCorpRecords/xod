"""
Platform backends for the Muse approval-card watcher.

muse_app.py is the platform-neutral core: which card counts, which button
may be pressed (and which never), one-row-ever logging, the re-press cap,
the 8 AM summary. Everything that touches a real window lives here:

  mac_ax   macOS Accessibility in-process (pyobjc ApplicationServices):
           walk the Muse app's AX tree, AXPress the button, and an
           AXObserver that says the moment a window changes.
  win_uia  Windows UI Automation (comtypes over UIAutomationCore): find
           Muse's window by process, walk its UIA tree, Invoke the
           button with InvokePattern; structure-changed events when the
           handler can be registered, the core's 30s backstop otherwise.

Both backends hand the core the same tiny surface (trusted / create_app /
attr / perform over opaque elements, pid(), and an observer factory), so
the core and its tests run against a fake tree on either OS.
"""
import logging
import subprocess
import sys
import threading
import time
from typing import Any, Callable, List, Optional

from app.services.objc_pool import autorelease_pool, pooled

logger = logging.getLogger("xod.muse_backends")


# ------------------------------------------------------------------ macOS (Accessibility)

# Text attributes are copied WITHOUT PyObjC, and the copy is released.
#
# Why (2026-12-10 leak round 3, measured on the real Muse tree):
# AXUIElementCopyAttributeValue hands the caller a +1 CoreFoundation object
# (the Copy rule). Through PyObjC, elements and arrays come back wrapped and
# owned -- a children/role walk of the 787-element tree measured exactly
# flat, 200 walks running -- but a CFString comes back as a Python unicode
# and the +1 original is never released. Reading the tree's labels alone
# (about 63,000 characters) leaked 0.124 MB a walk, linear, no plateau, and
# malloc pressure relief returned nothing: live strings, not fragmentation.
# The controlled proof: 500 copies of one 2,079-character AXValue leaked
# 2.515 MB through PyObjC and 2.515 MB through ctypes with the release
# deliberately omitted, and stayed flat through ctypes with CFRelease. An
# autorelease pool cannot fix this -- a +1 copy was never autoreleased --
# which is why rounds 1 and 2 (pools, one walk, pacing) shrank the leak in
# proportion to the text read but never flattened it.
#
# So a text attribute is copied with ctypes, decoded, and CFReleased in the
# same breath. Anything that is not a CFString (a slider's numeric AXValue,
# a checkbox's number) is released and re-read through PyObjC exactly as
# before, so no caller sees a different type. If the ctypes route is
# unavailable for any reason, PyObjC answers as it always did: a watcher
# that leaks slowly still beats a watcher that cannot read.
AX_TEXT_ATTRS = frozenset({
    "AXRole", "AXSubrole", "AXTitle", "AXDescription", "AXValue",
    "AXPlaceholderValue", "AXHelp", "AXStyle", "AXIdentifier", "AXLabel",
})
_cf_ax = None          # (CoreFoundation, ApplicationServices) or False
_cf_ax_lock = threading.Lock()
_cf_attr_names = {}    # attr name -> CFString kept for the process (a handful)


def _cf_ax_libs():
    global _cf_ax
    if _cf_ax is None:
        with _cf_ax_lock:
            if _cf_ax is None:
                try:
                    import ctypes
                    cf = ctypes.CDLL("/System/Library/Frameworks/CoreFoundation.framework/CoreFoundation")
                    svc = ctypes.CDLL("/System/Library/Frameworks/ApplicationServices.framework/ApplicationServices")
                    cf.CFRelease.argtypes = [ctypes.c_void_p]
                    cf.CFGetTypeID.restype = ctypes.c_ulong
                    cf.CFGetTypeID.argtypes = [ctypes.c_void_p]
                    cf.CFStringGetTypeID.restype = ctypes.c_ulong
                    cf.CFStringGetLength.restype = ctypes.c_long
                    cf.CFStringGetLength.argtypes = [ctypes.c_void_p]
                    cf.CFStringCreateWithCString.restype = ctypes.c_void_p
                    cf.CFStringCreateWithCString.argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_uint32]
                    svc.AXUIElementCopyAttributeValue.restype = ctypes.c_int
                    svc.AXUIElementCopyAttributeValue.argtypes = [
                        ctypes.c_void_p, ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p)]
                    _cf_ax = (cf, svc)
                except Exception:
                    _cf_ax = False
    return _cf_ax or None


def ax_copy_text(el, name):
    """(handled, value) for one text attribute of a real AX element.

    handled=True means the answer is final: the string, or None when the
    element has no such attribute. handled=False means the caller should
    ask PyObjC (the value is not text, or this route is unavailable)."""
    libs = _cf_ax_libs()
    if libs is None or sys.platform != "darwin":
        return False, None
    cf, svc = libs
    try:
        import ctypes

        import objc
        ptr = objc.pyobjc_id(el)
    except Exception:
        return False, None
    with _cf_ax_lock:
        cf_name = _cf_attr_names.get(name)
        if cf_name is None:
            cf_name = cf.CFStringCreateWithCString(None, name.encode(), 0x08000100)  # UTF-8
            _cf_attr_names[name] = cf_name
    out = ctypes.c_void_p()
    err = svc.AXUIElementCopyAttributeValue(ptr, cf_name, ctypes.byref(out))
    if err != 0 or not out.value:
        return True, None
    try:
        if cf.CFGetTypeID(out) != cf.CFStringGetTypeID():
            return False, None     # a number, a bool, a value object: PyObjC's job
        n = cf.CFStringGetLength(out)
        if n <= 0:
            return True, ""

        class _CFRange(ctypes.Structure):
            _fields_ = [("location", ctypes.c_long), ("length", ctypes.c_long)]
        cf.CFStringGetCharacters.argtypes = [ctypes.c_void_p, _CFRange, ctypes.c_void_p]
        buf = ctypes.create_string_buffer(n * 2)
        cf.CFStringGetCharacters(out, _CFRange(0, n), buf)
        return True, buf.raw.decode("utf-16-le", "replace")
    finally:
        cf.CFRelease(out)          # the +1 copy, released in the same breath


class MacAX:
    """The slice of ApplicationServices used here, so tests can stand in a fake tree."""

    def __init__(self):
        from ApplicationServices import (AXIsProcessTrusted, AXUIElementCopyAttributeValue,
                                         AXUIElementCreateApplication, AXUIElementPerformAction,
                                         AXUIElementSetMessagingTimeout)
        self._trusted, self._copy = AXIsProcessTrusted, AXUIElementCopyAttributeValue
        self._create, self._perform = AXUIElementCreateApplication, AXUIElementPerformAction
        self._set_timeout = AXUIElementSetMessagingTimeout

    def trusted(self) -> bool:
        return bool(self._trusted())

    def create_app(self, pid: int):
        app = self._create(pid)
        try:
            self._set_timeout(app, 3.0)  # one stuck element must not hang the whole scan
        except Exception:
            pass
        return app

    def attr(self, el, name):
        if name in AX_TEXT_ATTRS:
            handled, value = ax_copy_text(el, name)
            if handled:
                return value
        err, value = self._copy(el, name, None)
        return value if err == 0 else None

    def perform(self, el, action) -> int:
        return int(self._perform(el, action))

    @pooled
    def element_at(self, x: float, y: float):
        """The element under a screen point (iPhone Mirroring taps), or None."""
        try:
            from ApplicationServices import AXUIElementCopyElementAtPosition, AXUIElementCreateSystemWide
            err, el = AXUIElementCopyElementAtPosition(AXUIElementCreateSystemWide(), float(x), float(y), None)
            return el if err == 0 else None
        except Exception:
            return None


PID_CACHE_SEC = 5.0
_mac_pid_cache: dict = {"at": 0.0, "pid": None}


def _mac_pid() -> Optional[int]:
    """Muse's pid, cached a few seconds: the watcher tick asks every second
    and each ask was a pgrep subprocess (~16 ms wall). A restarted Muse is
    found within the cache window, well inside the 30 s backstop; a pid that
    died inside the window fails its scan gracefully, as a dead pid always did."""
    now = time.monotonic()
    if now - _mac_pid_cache["at"] < PID_CACHE_SEC:
        return _mac_pid_cache["pid"]
    r = subprocess.run(["pgrep", "-x", "Muse"], capture_output=True, text=True, timeout=5)
    pids = (r.stdout or "").split()
    _mac_pid_cache.update(at=now, pid=int(pids[0]) if pids else None)
    return _mac_pid_cache["pid"]


class MacObserver:
    """An AXObserver on Muse's pid, in its own thread with a CFRunLoop. Listen-only: it never
    presses; it just calls on_event, and the scan that follows does the pressing."""

    NOTIFICATIONS = ("AXCreated", "AXUIElementDestroyed", "AXLayoutChanged", "AXValueChanged",
                     "AXTitleChanged", "AXFocusedUIElementChanged", "AXFocusedWindowChanged", "AXWindowCreated")

    def __init__(self, pid: int, on_event: Callable[[], None]):
        self.pid, self._stop = pid, threading.Event()
        self._failed = False
        self._thread = threading.Thread(target=self._run, args=(on_event,), daemon=True, name="xod-muse-observer")
        self._thread.start()

    def alive(self) -> bool:
        return (not self._failed) and (not self._stop.is_set()) and self._thread.is_alive()

    def _run(self, on_event) -> None:
        try:
            import objc
            from ApplicationServices import (AXObserverAddNotification, AXObserverCreate,
                                             AXObserverGetRunLoopSource, AXUIElementCreateApplication)
            from CoreFoundation import (CFRunLoopAddSource, CFRunLoopGetCurrent, CFRunLoopRunInMode,
                                        kCFRunLoopDefaultMode)

            watched = []

            def subscribe(el):
                try:
                    if any(el is w for w in watched):
                        return
                    watched.append(el)
                    for name in self.NOTIFICATIONS:
                        AXObserverAddNotification(obs, el, name, None)
                except Exception:
                    pass

            @objc.callbackFor(AXObserverCreate)
            def cb(observer, element, notification, refcon):
                if str(notification) == "AXWindowCreated":
                    subscribe(element)
                on_event()

            err, obs = AXObserverCreate(self.pid, cb, None)
            if err != 0:
                self._failed = True
                logger.warning(f"couldn't watch the Muse app (AXObserver {err}); the backstop scan still runs")
                return
            app = AXUIElementCreateApplication(self.pid)
            subscribe(app)
            try:
                from ApplicationServices import AXUIElementCopyAttributeValue
                err2, windows = AXUIElementCopyAttributeValue(app, "AXWindows", None)
                for w in (windows if err2 == 0 and windows else []):
                    subscribe(w)
            except Exception:
                pass
            CFRunLoopAddSource(CFRunLoopGetCurrent(), AXObserverGetRunLoopSource(obs), kCFRunLoopDefaultMode)
            while not self._stop.is_set():
                # One pool per run-loop turn: every notification the turn
                # delivers autoreleases elements and strings, and this
                # thread lives as long as the watcher does (objc_pool.py).
                with autorelease_pool():
                    CFRunLoopRunInMode(kCFRunLoopDefaultMode, 0.25, False)
        except Exception as e:
            self._failed = True
            logger.warning(f"Muse app observer stopped ({e}); the backstop scan still runs")

    def stop(self) -> None:
        self._stop.set()


class MacBackend:
    name = "mac_ax"

    def pid(self) -> Optional[int]:
        return _mac_pid()

    def ax_api(self):
        return MacAX()

    def observer(self, pid: int, on_event: Callable[[], None]):
        return MacObserver(pid, on_event)

    @pooled
    def bring_forward(self, pid: int) -> Optional[int]:
        """Puts Muse in front (unhidden, its window unminimized), for a card it only answers there. Returns the
        pid of the app that was in front, for put_back; None when Muse already was, or it can't be done."""
        try:
            import AppKit
            front = AppKit.NSWorkspace.sharedWorkspace().frontmostApplication()
            prev = int(front.processIdentifier()) if front is not None else None
            if prev == pid:
                return None
            from ApplicationServices import AXUIElementSetAttributeValue
            ax = MacAX()
            for w in ax.attr(ax.create_app(pid), "AXWindows") or []:
                if ax.attr(w, "AXMinimized"):
                    AXUIElementSetAttributeValue(w, "AXMinimized", False)
            app = AppKit.NSRunningApplication.runningApplicationWithProcessIdentifier_(pid)
            if app is None:
                return None
            app.unhide()
            app.activateWithOptions_(AppKit.NSApplicationActivateIgnoringOtherApps)
            return prev
        except Exception:
            return None

    @pooled
    def put_back(self, prev: Optional[int]) -> None:
        """The app that was in front before bring_forward goes back in front."""
        if not prev:
            return
        try:
            import AppKit
            app = AppKit.NSRunningApplication.runningApplicationWithProcessIdentifier_(prev)
            if app is not None:
                app.activateWithOptions_(AppKit.NSApplicationActivateIgnoringOtherApps)
        except Exception:
            pass


# ------------------------------------------------------------------ Windows (UI Automation)

# UIA control types -> the AX roles the core walks by.
_UIA_ROLES = {50000: "AXButton", 50026: "AXGroup", 50020: "AXStaticText", 50032: "AXWindow",
              50033: "AXWindow", 50004: "AXStaticText", 50008: "AXGroup", 50009: "AXGroup",
              50011: "AXGroup", 50037: "AXApplication", 50030: "AXDocument"}
UIA_InvokePattern = 10000
UIA_LegacyIAccessiblePattern = 10018
UIA_ValuePattern = 10002
UIA_ProcessIdProperty = 30002

_uia_mod_cache = None
_uia_mod_lock = threading.Lock()


def _uia_module():
    """Return comtypes.gen.UIAutomationClient, generating it from UIAutomationCore.dll on demand."""
    global _uia_mod_cache
    if _uia_mod_cache is not None:
        return _uia_mod_cache
    with _uia_mod_lock:
        if _uia_mod_cache is not None:
            return _uia_mod_cache
        import comtypes
        import comtypes.client
        try:
            comtypes.CoInitialize()
        except Exception:
            pass
        _uia_mod_cache = comtypes.client.GetModule("UIAutomationCore.dll")
        return _uia_mod_cache


class _WinEl:
    """One UIA element wrapped to look like the AX elements the core walks."""

    def __init__(self, ax: "WinAX", raw):
        self._ax, self.raw = ax, raw

    def role(self) -> str:
        try:
            return _UIA_ROLES.get(int(self.raw.CurrentControlType), "AXGroup")
        except Exception:
            return "AXGroup"

    def label(self) -> str:
        try:
            return str(self.raw.CurrentName or "")
        except Exception:
            return ""

    def class_name(self) -> str:
        try:
            return str(self.raw.CurrentClassName or "")
        except Exception:
            return ""

    def rect(self):
        """(left, top, right, bottom) in screen pixels, or None when UIA can't say."""
        try:
            r = self.raw.CurrentBoundingRectangle
            return (int(r.left), int(r.top), int(r.right), int(r.bottom))
        except Exception:
            return None

    def children(self) -> List["_WinEl"]:
        return self._ax.children_of(self)

    def parent(self) -> Optional["_WinEl"]:
        return self._ax.parent_of(self)


class _EmptyWinEl:
    """Placeholder root when Muse is open with no active approval cards (avoids walking huge UIA trees)."""

    def role(self) -> str:
        return "AXApplication"

    def label(self) -> str:
        return ""

    def class_name(self) -> str:
        return ""

    def rect(self):
        return None

    def children(self) -> List["_WinEl"]:
        return []

    def parent(self):
        return None


class WinAX:
    """UI Automation with the same surface as MacAX. `automation`/`walker` can be
    injected (tests use a fake tree); otherwise comtypes' CUIAutomation is made lazily."""

    def __init__(self, automation=None, walker=None, app_root=None):
        self._automation, self._walker, self._app_root = automation, walker, app_root

    def _uia(self):
        if self._automation is None:
            self._automation = self._create_automation()
            self._walker = self._automation.ControlViewWalker
        return self._automation

    @staticmethod
    def _create_automation():
        import comtypes
        import comtypes.client
        try:
            comtypes.CoInitialize()
        except Exception:
            pass
        mod = _uia_module()
        return comtypes.client.CreateObject(mod.CUIAutomation, interface=mod.IUIAutomation)

    def trusted(self) -> bool:
        return True  # UIA has no Accessibility grant; a higher-integrity Muse may still refuse (attr -> None)

    def find_window(self, pid: int):
        uia = self._uia()
        root = uia.GetRootElement()
        cond = uia.CreatePropertyCondition(UIA_ProcessIdProperty, pid)
        found = root.FindFirst(2, cond)  # TreeScope_Children
        if not found:
            raise RuntimeError(f"No Muse window found for pid {pid}")
        return found

    def create_app(self, pid: int):
        if self._app_root is not None:
            return self._app_root if isinstance(self._app_root, _WinEl) else _WinEl(self, self._app_root)
        uia = self._uia()
        found = self.find_window(pid)
        # WinUI3/WebView2 Muse on Windows has a cyclic/repeating outer wrapper tree,
        # while the inner WebView2 Document (ControlType=50030) is a clean single DOM
        # (~0.04s to query vs 10s+ timeout walking the outer window).
        try:
            doc = found.FindFirst(7, uia.CreatePropertyCondition(30003, 50030))  # UIA_DocumentControlTypeId
            scope = doc if doc else found
            c_nr = uia.CreateAndCondition(
                uia.CreatePropertyCondition(30005, "Needs review"),   # UIA_NamePropertyId
                uia.CreatePropertyCondition(30003, 50026),            # UIA_GroupControlTypeId
            )
            nr = scope.FindFirst(7, c_nr)
            if nr:
                return _WinEl(self, nr)
            if doc:
                # No "Needs review" panel: check for an inline chat approval button inside the document.
                # The names are the primary buttons muse_app._pick_button knows how to press.
                # "Send" and "Always allow for this conversation" are the buttons on Muse's
                # send-a-message action cards (issue #98): without them here, that card type
                # was invisible to the Windows watcher and sat unpressed with no explanation.
                c_btn = uia.CreateAndCondition(
                    uia.CreatePropertyCondition(30003, 50000),        # UIA_ButtonControlTypeId
                    uia.CreateOrCondition(
                        uia.CreatePropertyCondition(30005, "Allow"),
                        uia.CreateOrCondition(
                            uia.CreatePropertyCondition(30005, "Allow once"),
                            uia.CreateOrCondition(
                                uia.CreatePropertyCondition(30005, "Allow for this task"),
                                uia.CreateOrCondition(
                                    uia.CreatePropertyCondition(30005, "Send"),
                                    uia.CreatePropertyCondition(30005, "Always allow for this conversation"),
                                ),
                            ),
                        ),
                    ),
                )
                btn = doc.FindFirst(7, c_btn)
                if btn:
                    # Climb up to the surrounding card group so card_info() sees title, text, and buttons.
                    cur = btn
                    for _ in range(3):
                        par = self._walker.GetParentElement(cur)
                        if not par:
                            break
                        cur = par
                        try:
                            if "approval request" in str(cur.CurrentName or "").lower():
                                break
                        except Exception:
                            pass
                    return _WinEl(self, cur)
                # Idle Muse with no approval cards open: return empty root cleanly (~0.2s total).
                return _EmptyWinEl()
        except Exception:
            pass
        return _WinEl(self, found)

    def children_of(self, el: _WinEl) -> List[_WinEl]:
        self._uia()
        out, child = [], None
        try:
            child = self._walker.GetFirstChildElement(el.raw)
            while child is not None:
                out.append(_WinEl(self, child))
                child = self._walker.GetNextSiblingElement(child)
        except Exception:
            pass
        return out

    def parent_of(self, el: _WinEl) -> Optional[_WinEl]:
        self._uia()
        try:
            raw = self._walker.GetParentElement(el.raw)
            return _WinEl(self, raw) if raw is not None else None
        except Exception:
            return None

    def attr(self, el, name):
        if not isinstance(el, (_WinEl, _EmptyWinEl)):
            return None
        if name == "AXRole":
            return el.role()
        if name in ("AXTitle", "AXDescription", "AXValue"):
            return el.label()
        if name == "AXChildren":
            return el.children()
        if name == "AXParent":
            return el.parent()
        if name == "UIAClassName":
            return el.class_name()
        if name == "UIABoundingRectangle":
            return el.rect()
        return None

    def perform(self, el, action) -> int:
        if action != "AXPress" or not isinstance(el, _WinEl):
            return -1
        for pattern_id, iface_name, method in (
                (UIA_InvokePattern, "IUIAutomationInvokePattern", "Invoke"),
                (UIA_LegacyIAccessiblePattern, "IUIAutomationLegacyIAccessiblePattern", "DoDefaultAction")):
            try:
                pat = el.raw.GetCurrentPattern(pattern_id)
                if pat is None:
                    continue
                fn = getattr(pat, method, None)
                if fn is None:  # a raw comtypes pattern pointer: ask it for the typed interface
                    mod = _uia_module()
                    fn = getattr(pat.QueryInterface(getattr(mod, iface_name)), method)
                fn()
                return 0
            except Exception:
                continue
        return -1


def _windows_image_pid(*images: str) -> Optional[int]:
    """One native snapshot, without launching tasklist on every watcher tick."""
    try:
        import os
        import win32ts
        session = win32ts.ProcessIdToSessionId(os.getpid())
        names = {}
        for sid, pid, name, _ in win32ts.WTSEnumerateProcesses(None, 1, 0):
            if sid == session and pid and name:
                names.setdefault(name.casefold(), pid)
        return next((names[n.casefold()] for n in images if n.casefold() in names), None)
    except Exception:
        # The optional pywin32 package may be absent in source installs.
        for image in images:
            try:
                r = subprocess.run(
                    ["tasklist", "/FI", f"IMAGENAME eq {image}", "/FO", "CSV", "/NH"],
                    capture_output=True, text=True, timeout=5,
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                )
                for line in (r.stdout or "").splitlines():
                    parts = [part.strip('"') for part in line.split('","')]
                    if len(parts)>=2 and parts[0].casefold()==image.casefold() and parts[1].isdigit():
                        return int(parts[1])
            except (OSError, ValueError, subprocess.SubprocessError):
                continue
        return None


_win_pid_cache: dict = {"at": 0.0, "pid": None}


def _win_pid() -> Optional[int]:
    """Muse's pid on Windows (Muse.Root.exe or Muse.exe), cached a few seconds."""
    now = time.monotonic()
    if now - _win_pid_cache["at"] < PID_CACHE_SEC:
        return _win_pid_cache["pid"]
    pid = _windows_image_pid("Muse.Root.exe", "Muse.exe")
    _win_pid_cache["at"], _win_pid_cache["pid"] = now, pid
    return pid


class WinObserver:
    """Structure-changed events on Muse's window, best effort: if the comtypes
    handler can't be registered, the core's 30s backstop scan still runs."""

    TreeScope_Subtree = 7

    def __init__(self, pid: int, on_event: Callable[[], None]):
        self.pid, self.failed = pid, False
        self._automation, self._element, self._handler = None, None, None
        try:
            ax = WinAX()
            self._element = _WinEl(ax, ax.find_window(pid))
            self._automation = ax._uia()
            handler = _make_structure_handler(on_event)
            self._handler = handler
            self._automation.AddStructureChangedEventHandler(
                self._element.raw, self.TreeScope_Subtree, None, handler)
        except Exception as e:
            self.failed = True
            logger.warning(f"couldn't watch the Muse app on Windows ({e}); the backstop scan still runs")

    def stop(self) -> None:
        try:
            if self._automation is not None and self._element is not None:
                self._automation.RemoveStructureChangedEventHandler(self._element.raw, None, self._handler)
        except Exception:
            pass


def _make_structure_handler(on_event):
    import comtypes
    mod = _uia_module()

    class Handler(comtypes.COMObject):
        _com_interfaces_ = [mod.IUIAutomationStructureChangedEventHandler]

        def StructureChanged(self, sender, changeType):
            on_event()

    return Handler()


def _win_find_hwnd(pid: int) -> Optional[int]:
    try:
        import ctypes
        from ctypes import wintypes
        user32 = ctypes.windll.user32
        found = []

        @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
        def _cb(hwnd, _lp):
            if not user32.IsWindowVisible(hwnd):
                return True
            wpid = wintypes.DWORD()
            user32.GetWindowThreadProcessId(hwnd, ctypes.byref(wpid))
            if wpid.value == pid:
                found.append(int(hwnd))
                return False
            return True

        user32.EnumWindows(_cb, 0)
        return found[0] if found else None
    except Exception:
        return None


class WinBackend:
    name = "win_uia"

    def pid(self) -> Optional[int]:
        return _win_pid()

    def ax_api(self):
        return WinAX()

    def observer(self, pid: int, on_event: Callable[[], None]):
        obs = WinObserver(pid, on_event)
        return None if obs.failed else obs

    def bring_forward(self, pid: int) -> Optional[int]:
        """Bring Muse's top-level window to the foreground; returns previous HWND for put_back."""
        try:
            import ctypes
            user32 = ctypes.windll.user32
            prev = int(user32.GetForegroundWindow() or 0)
            hwnd = _win_find_hwnd(pid)
            if not hwnd or hwnd == prev:
                return None
            if user32.IsIconic(hwnd):
                user32.ShowWindow(hwnd, 9)  # SW_RESTORE
            user32.SetForegroundWindow(hwnd)
            return prev or None
        except Exception:
            return None

    def put_back(self, prev: Optional[int]) -> None:
        if not prev:
            return
        try:
            import ctypes
            ctypes.windll.user32.SetForegroundWindow(int(prev))
        except Exception:
            pass


# ------------------------------------------------------------------ picking one

def backend(platform: Optional[str] = None):
    """The backend for this OS, or None where Xod can't watch cards (Linux)."""
    platform = platform if platform is not None else sys.platform
    if platform == "darwin":
        return MacBackend()
    if platform == "win32":
        return WinBackend()
    return None
