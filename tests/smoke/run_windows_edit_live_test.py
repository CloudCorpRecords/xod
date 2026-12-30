"""Real Win32 editing in a separate hidden test process. Never takes desktop focus."""
import asyncio
import ctypes
from ctypes import wintypes as wt
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
from unittest.mock import patch

if sys.platform != "win32":
    raise SystemExit("Requires Windows")


def fixture():
    api = ctypes.WinDLL("user32", use_last_error=True)
    api.CreateWindowExW.argtypes = [
        wt.DWORD, wt.LPCWSTR, wt.LPCWSTR, wt.DWORD, ctypes.c_int, ctypes.c_int, ctypes.c_int,
        ctypes.c_int, wt.HWND, wt.HMENU, wt.HINSTANCE, ctypes.c_void_p]
    api.CreateWindowExW.restype = wt.HWND
    api.DestroyWindow.argtypes = [wt.HWND]

    def make(kind, style=0, parent=None):
        handle = api.CreateWindowExW(0, kind, "", style, 0, 0, 320, 100, parent, None, None, None)
        if not handle:
            raise ctypes.WinError(ctypes.get_last_error())
        return handle

    window = make("STATIC")
    controls = [make("EDIT", 0x40000000 | flags, window) for flags in (0, 0, 0x20, 0x800, 4)]
    # Load the system control classes in the fixture process only.
    rich_libraries = [ctypes.WinDLL(name) for name in ("Msftedit.dll", "Riched20.dll")]
    rich = [[make(kind, 0x40000000 | flags, window) for flags in (4, 0, 0x20, 0x800)]
            for kind in ("RICHEDIT50W", "RichEdit20W")]
    other = make("STATIC")
    other_edit = make("EDIT", 0x40000000, other)
    print(json.dumps([window, *controls, other, other_edit, rich]), flush=True)
    msg = wt.MSG()
    while api.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
        if msg.message==0x8001 and msg.wParam in (0xCC,0xCF):
            api.SendMessageW(wt.HWND(controls[0]),msg.wParam,msg.lParam,0)
            print("updated",flush=True)
            continue
        api.TranslateMessage(ctypes.byref(msg))
        api.DispatchMessageW(ctypes.byref(msg))
    api.DestroyWindow(window)


if "--fixture" in sys.argv:
    fixture()
    sys.exit(0)


async def test(d, child, handles):
    window, first, second, password, readonly, multiline, other, other_edit, rich = handles
    app = dict(name="Fixture", hwnd=window, bundle="fixture.exe", pid=child.pid)
    send = d._win_edit_message
    focus = [first]

    def read(hwnd):
        buf = ctypes.create_unicode_buffer(2048)
        send(hwnd, 0xD, len(buf), ctypes.addressof(buf))
        return buf.value

    def forbidden(*args, **kwargs):
        raise AssertionError("Unexpected clipboard or keyboard operation")

    # Simulate Windows switching input queues between front_app and dispatch.
    # The windows, controls, process IDs and parent relationships are real.
    native = d._win_api()
    class Queues:
        active, selected = window, first
        foreground, iconic, visible, enabled = window, False, True, True
        def GetForegroundWindow(self):
            return self.foreground
        def IsIconic(self, hwnd):
            return self.iconic
        def IsWindowVisible(self, hwnd):
            return self.visible
        def IsWindowEnabled(self, hwnd):
            return self.enabled
        def GetGUIThreadInfo(self, thread, result):
            info = result._obj
            info.hwndActive = window if thread else self.active
            info.hwndFocus = first if thread else self.selected
            return True
        def __getattr__(self, name):
            return getattr(native["user32"],name)
    queues = Queues()
    with patch.object(d, "_win_api", return_value=dict(native,user32=queues)):
        assert d._win_focus_handle(app)==first
        for attribute, value in (("iconic",True),("visible",False),("enabled",False),("foreground",other)):
            with patch.object(queues, attribute, value):
                try:
                    d._win_focus_handle(app)
                except d.DesktopError:
                    pass
                else:
                    raise AssertionError(f"Accepted stale queue with {attribute}={value}")
        print("PASS minimized, hidden, disabled and displaced input windows rejected")
        for queues.active, queues.selected in ((other,other_edit),(window,other_edit)):
            try:
                d._win_focus_handle(app)
            except d.DesktopError:
                pass
            else:
                raise AssertionError("Accepted stale keyboard focus across sibling windows")
        print("PASS stale thread focus and sibling-window controls are rejected")
    with patch.multiple(d, front_app=lambda: dict(app), _win_focus_handle=lambda target: focus[0],
                        _ready=lambda **kwargs: None, _gate=lambda target: None,
                        _user_active=lambda: False, _check_takeover=lambda: None,
                        _focused_is_password=lambda: False, _mark_left=lambda: None,
                        _clipboard_get=forbidden, _clipboard_set=forbidden, _press=forbidden,
                        _type_now=forbidden):
        result = await d.type_text("A\U0001f600BC")
        assert result["verified"] == "read-back" and read(first) == "A\U0001f600BC"
        send(first, 0xB1, 3, 4)  # EM_SETSEL after the surrogate pair
        await d.type_text("caf\u00e9")
        assert read(first) == "A\U0001f600caf\u00e9C" and read(second) == ""
        print("PASS cross-process Unicode selection replacement with no clipboard or key events")
        focus[0] = multiline
        await d.type_text("one\ntwo")
        assert read(multiline) == "one\r\ntwo"
        print("PASS multiline edit and exact read-back")
        for control in (password, readonly):
            focus[0] = control
            try:
                with patch.object(d, "_win_edit_message", wraps=send) as messages:
                    await d.type_text("forbidden")
            except d.DesktopError as exc:
                assert "protected" in str(exc)
            else:
                raise AssertionError("Should have rejected protected field")
            assert not messages.called, "No reads or writes to protected native fields"
        print("PASS native protected and read-only fields receive no reads or writes")
        focus[0] = second
        send(second, 0xC5, 3)  # EM_SETLIMITTEXT
        async def reject_before_write(value, reason="limit"):
            original = read(second), send(second, 0xB0)
            with patch.object(d, "_win_edit_message", wraps=send) as calls:
                try:
                    await d.type_text(value, enter=True)
                except d.DesktopError as exc:
                    assert reason in str(exc), exc
                else:
                    raise AssertionError("Ignored field limit")
            assert not any(call.args[1] == 0xC2 for call in calls.call_args_list)
            assert original == (read(second), send(second, 0xB0))

        await reject_before_write("abcdef")
        await d.type_text("abc")
        send(second, 0xB1, 1, 2)
        await reject_before_write("\U0001f600")
        send(second, 0xB1, 1, 3)
        await d.type_text("\U0001f600")
        assert read(second) == "a\U0001f600"
        send(second, 0xB1, 2, 3)
        assert send(second, 0xB0) == 2 | (3 << 16)
        await reject_before_write("x", "Unicode")
        send(second, 0xB1, 1, 3)
        await d.type_text("bc")
        assert read(second) == "abc"
        print("PASS field limits checked before writing, including UTF-16 replacement at capacity")

        # The receiving app may lower the limit after preflight. Never replay or press Enter.
        def lower_limit(hwnd, message, *args):
            if message == 0xC2:
                send(second, 0xC5, 2)
            return send(hwnd, message, *args)

        send(second, 0xB1, 0, 3)
        with patch.object(d, "_win_edit_message", side_effect=lower_limit):
            try:
                await d.type_text("xyz", enter=True)
            except d.DesktopError as exc:
                assert "did not retain" in str(exc)
            else:
                raise AssertionError("Ignored late truncation")
        assert read(second) == "xy"
        send(second, 0xC5, 3)
        send(second, 0xB1, 0, 2)
        await d.type_text("abc")
        print("PASS late truncation never pastes again or sends Enter")
        focus[0] = first

        async def change_focus():
            focus[0] = second

        with patch.object(d, "_wait_for_quiet", change_focus):
            try:
                await d.type_text("unexpected")
            except d.DesktopError as exc:
                assert "focused control changed" in str(exc)
            else:
                raise AssertionError("Focus moved to another field")
        assert read(first) == "A\U0001f600caf\u00e9C" and read(second) == "abc"
        print("PASS same-window focus change stops input")
        focus[0] = first
        def update_field():
            value = ctypes.create_unicode_buffer("hand edited")
            send(first, 0xC, 0, ctypes.addressof(value))
        with patch.object(d, "_wait_for_return", update_field):
            try:
                await d.type_text(" end", enter=True)
            except d.DesktopError as exc:
                assert "did not retain" in str(exc)
            else:
                raise AssertionError("Enter followed an unrelated edit")
        assert read(first) == "hand edited"
        print("PASS intervening change in the same field prevents Enter")
        with patch.object(d, "_win_edit_message", wraps=send) as calls:
            token = d._input_window.set(dict(app, focus=second))
            try:
                try:
                    await d.type_text("wrong field")
                except d.DesktopError as exc:
                    assert "focused control changed" in str(exc)
                else:
                    raise AssertionError("Stale observation allowed typing")
            finally:
                d._input_window.reset(token)
            assert not any(call.args[1] == 0xC2 for call in calls.call_args_list)
        print("PASS stale focus from planning blocks the actual write")

        async def switch_window():
            app["hwnd"] = other
            focus[0] = other_edit

        with patch.object(d, "_wait_for_quiet", switch_window):
            try:
                await d.type_text("wrong window")
            except d.DesktopError as exc:
                assert "window changed" in str(exc)
            else:
                raise AssertionError("Switched to a different document")
        assert read(other_edit) == "" and read(first) == "hand edited"
        print("PASS two windows in one process, no edits after foreground switch")
        app["hwnd"] = window
        focus[0] = first

        async def replace_document():
            value = ctypes.create_unicode_buffer("replacement")
            send(first, 0xC, 0, ctypes.addressof(value))

        async def move_caret():
            send(first, 0xB1, 0, 4)

        for change in (replace_document, move_caret):
            send(first, 0xB1, 0, 0)
            with patch.object(d, "_wait_for_quiet", change), patch.object(d, "_win_edit_message", wraps=send) as calls:
                try:
                    await d.type_text("STALE")
                except d.DesktopError as exc:
                    assert "changed" in str(exc)
                else:
                    raise AssertionError(f"Edited after {change.__name__}: {read(first)}")
                assert not any(c.args[1] == 0xC2 for c in calls.call_args_list)
            assert read(first) == "replacement"
            print("PASS no stale write after", change.__name__)


        from types import SimpleNamespace
        with patch.multiple(d, _screenshot=lambda: (SimpleNamespace(width=100, height=50), 1),
                            permissions=lambda: {"accessibility": False}, windows=lambda: [],
                            _uri=lambda *args: "", check_app=lambda target: None):
            seen, observation = await d.task_look()
            assert observation["edit_stamp"] and "edit_stamp" not in seen
            assert "edit_stamp" not in d._state["app"] and d._edit_observer.get() is None
            token = d._input_window.set(dict(app, focus=seen["focus"], **observation))
            try:
                send(first, 0xB1, 1, 1)
                for action in (d.key("backspace"), d.type_text("STALE")):
                    try:
                        await action
                    except d.DesktopError as exc:
                        assert "selection changed" in str(exc)
                    else:
                        raise AssertionError("Used the old selection after planning")
            finally:
                d._input_window.reset(token)
            assert read(first) == "replacement"
            print("PASS private observation prevents stale key and type after planning")

        def select_before_enter():
            send(first, 0xB1, 0, 4)

        with patch.object(d, "_wait_for_return", select_before_enter):
            try:
                await d.type_text("!", enter=True)
            except d.DesktopError as exc:
                assert "selection changed" in str(exc)
            else:
                raise AssertionError("Enter followed a changed selection")
        assert read(first) == "r!eplacement"
        print("PASS selection change alone prevents delayed Enter")

        # The focused control can become protected after a successful write.
        # Change real Win32 state in the gap before Enter and count any later reads.
        def set_control(message,value):
            api = ctypes.windll.user32
            thread = api.GetWindowThreadProcessId(wt.HWND(window),None)
            assert api.PostThreadMessageW(thread,0x8001,message,value)
            assert child.stdout.readline().strip()=="updated"
        for trigger in (0xE, 0xD5):  # after WM_GETTEXTLENGTH or EM_GETLIMITTEXT
            protected = []
            def protect_during_check(hwnd, msg, *args):
                if protected and msg in (0xD, 0xC2):
                    raise AssertionError("Accessed text after the control became protected")
                result = send(hwnd,msg,*args)
                if msg==trigger and not protected:
                    set_control(0xCC,ord("*"))
                    protected.append(True)
                return result
            try:
                with patch.object(d, "_win_edit_message", side_effect=protect_during_check):
                    try:
                        await d.type_text("private")
                    except d.DesktopError as exc:
                        assert protected and "protected" in str(exc), exc
                    else:
                        raise AssertionError("Missed newly protected text")
            finally:
                set_control(0xCC,0)
            assert read(first)=="r!eplacement"
        print("PASS masking during length or limit checks stops native text access")
        send(first, 0xB1, 0, 0)
        for message, value in ((0xCC, ord("*")), (0xCF, 1)):  # EM_SETPASSWORDCHAR, EM_SETREADONLY
            protected = []
            reads = []
            def change_style():
                set_control(message,value)
                protected.append(True)
            def observe(hwnd, msg, *args):
                if protected and msg in (0xD, 0xE, 0xB0, 0xC2):
                    reads.append(msg)
                return send(hwnd, msg, *args)
            try:
                with (patch.object(d, "_win_edit_message", side_effect=observe),
                      patch.object(d, "_wait_for_return", change_style),
                      patch.object(d, "_press") as keys):
                    try:
                        await d.type_text("x", enter=True)
                    except d.DesktopError as exc:
                        assert "protected" in str(exc), exc
                    assert protected and not reads and not keys.called, (reads, keys.call_count)
            finally:
                set_control(message,0)
        print("PASS late password and read-only changes prevent read-back and Enter")

        with patch.object(d, "_press") as keys:
            result = await d.type_text("ok", enter=True)
            assert keys.call_count==1 and keys.call_args.args[0]==["return"]
            assert result["verified"]=="read-back" and "directly" in result["did"]
            assert read(first)=="xxokr!eplacement"
        print("PASS native verified input reports direct editing and one Enter")

        for kind, fields in zip(("RICHEDIT50W", "RichEdit20W"), rich):
            multi, single, masked, locked = fields
            focus[0] = multi
            result = await d.type_text("A\U0001f600\nbeta\r\nend")
            assert result["verified"]=="read-back"
            assert read(multi)=="A\U0001f600\r\nbeta\r\nend"
            # Rich Edit counts a paragraph as one UTF-16 unit even though
            # WM_GETTEXT returns two. Replace the word on the second line.
            send(multi, 0xB1, 4, 8)
            result = await d.type_text("two\nthree")
            assert result["verified"]=="read-back"
            assert read(multi)=="A\U0001f600\r\ntwo\r\nthree\r\nend"
            assert send(multi,0xB0)==13 | (13<<16)
            print("PASS",kind,"multiline Unicode replacement and caret")

            # An edit should be undoable in the receiving application, and
            # stale selection state must be rejected even if text is identical.
            assert send(multi,0xC7)  # EM_UNDO
            assert read(multi)=="A\U0001f600\r\nbeta\r\nend"
            send(multi,0xB1,4,8)
            binding = dict(app,focus=multi)
            stamp = d._win_edit_snapshot(binding)
            assert stamp is not None
            token = d._input_window.set(dict(binding,edit_stamp=stamp))
            try:
                send(multi,0xB1,9,12)
                try:
                    await d.type_text("stale",enter=True)
                except d.DesktopError as exc:
                    assert "selection changed" in str(exc), exc
                else:
                    raise AssertionError("Replaced a different Rich Edit selection")
            finally:
                d._input_window.reset(token)
            assert read(multi)=="A\U0001f600\r\nbeta\r\nend"
            print("PASS",kind,"undo and stale selection rejection")
            with patch.object(d,"_win_edit_message",wraps=send) as calls:
                try:
                    await d.type_text("\ufffc")
                except d.DesktopError:
                    pass
                else:
                    raise AssertionError("Accepted embedded object marker")
                assert not any(c.args[1]==0xC2 for c in calls.call_args_list)
            print("PASS",kind,"embedded object marker refused before writing")

            focus[0] = single
            send(single,0xC5,4)
            result = await d.type_text("A\U0001f600B")
            assert result["verified"]=="read-back" and read(single)=="A\U0001f600B"
            for invalid in ("x", "\n"):
                try:
                    await d.type_text(invalid)
                except d.DesktopError:
                    pass
                else:
                    raise AssertionError("Invalid single-line edit")
                assert read(single)=="A\U0001f600B"
            print("PASS",kind,"single-line checks and UTF-16 limit")

            for control in (masked, locked):
                focus[0] = control
                with patch.object(d,"_win_edit_message",wraps=send) as calls:
                    try:
                        await d.type_text("blocked")
                    except d.DesktopError as exc:
                        assert "protected" in str(exc), exc
                    else:
                        raise AssertionError("Protected Rich Edit control")
                    assert not any(c.args[1] in (0xD,0xE,0xC2) for c in calls.call_args_list)
            print("PASS",kind,"protected controls left untouched")


def main():
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        os.environ.update(XOD_DATA_DIR=tmp, XOD_SPEECH="off", XOD_NO_UPDATE_CHECK="1",
                          PYTHON_KEYRING_BACKEND="keyring.backends.null.Keyring")
        sys.path.insert(0, os.environ.get("XOD_BENCH_BACKEND", str(Path(__file__).resolve().parents[2])))
        from app.services import desktop
        print("Backend", desktop.__file__, flush=True)
        with subprocess.Popen([sys.executable, "-B", __file__, "--fixture"], stdout=subprocess.PIPE,
                              text=True, creationflags=subprocess.CREATE_NO_WINDOW) as child:
            handles = []
            try:
                handles = json.loads(child.stdout.readline())
                asyncio.run(test(desktop, child, handles))
            finally:
                if child.poll() is None:
                    if handles:
                        ctypes.windll.user32.PostThreadMessageW(
                            ctypes.windll.user32.GetWindowThreadProcessId(wt.HWND(handles[0]), None), 0x12, 0, 0)
                    try:
                        child.wait(timeout=3)
                    except subprocess.TimeoutExpired:
                        child.terminate()
                        child.wait(timeout=3)


if __name__ == "__main__":
    main()
