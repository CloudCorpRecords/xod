"""Regression tests with simulated Windows input and scripted model replies."""
import asyncio
import json
import os
import sys
import tempfile
from pathlib import Path
from unittest.mock import patch

checkout = Path(__file__).resolve().parents[2]
backend = Path(os.environ.get("XOD_BENCH_BACKEND", str(checkout))).resolve()
sys.path[:0] = [str(backend), str(checkout)]
root = tempfile.mkdtemp(prefix="xod_choice_")
os.environ.update(XOD_DATA_DIR=root, XOD_NO_UPDATE_CHECK="1", XOD_SPEECH="off",
                  PYTHON_KEYRING_BACKEND="tests.support.filekeyring.FileKeyring",
                  XOD_TEST_KEYRING_FILE=root + "/keys.json")
from unittest.mock import AsyncMock
from app.services import desktop as d, desktop_task as task, llm, vision
from app.services.browser_sandbox import _match_element, _element_sig


async def main():
    assert Path(d.__file__).resolve().parents[2] == backend
    print("Backend", d.__file__)
    link = dict(tag="a", text="Open", href="/a", index=1)
    other = dict(link, href="/b")
    assert _match_element([other, dict(link, index=2)], _element_sig(link), 1)["index"] == 2
    assert _match_element([link, dict(link, index=2)], _element_sig(link), 1) is None
    front = dict(name="Notes", pid=32, hwnd=57, bundle="notes")
    seen = dict(front, app="Notes", elements="Body", text="Draft", terminal=False,
                windows=[], size=[800, 600], screenshot_uri="mock")
    done = dict(content='{"action":"done","summary":"saved"}')
    yes = dict(content='{"verified":true}')
    with (patch.multiple(d, WIN=True, SUPPORTED=True, _state={}, enabled=lambda: True,
                         permissions=lambda: dict(screen=True, accessibility=True), _check_takeover=lambda: None),
          patch.object(task, "_default_windows_browser", return_value=""),
          patch.object(task, "_windows_tab_hint", return_value=""),
          patch.object(vision, "main_sees", AsyncMock(return_value=True)) as sees,
          patch.object(d, "look", AsyncMock(return_value=seen)) as look,
          patch.object(d, "front_app", return_value=front) as current,
          patch.object(task, "_do", AsyncMock(return_value=dict(success=True))) as do,
          patch.object(llm.llm_service, "chat_completion", AsyncMock()) as chat):
        for invalid in ('{"verified":"true"}', 'not json', '{}', '{"verified":true,"missing":"nothing saved"}'):
            chat.side_effect = [done, dict(content=invalid), dict(content=invalid)]
            result = await task.run("Save draft")
            assert not result["success"] and result["unverified"], result
        chat.side_effect = [done, yes]
        look.side_effect = [seen, RuntimeError("screen lost"), RuntimeError("screen lost")]
        assert (await task.run("Save draft"))["unverified"]
        look.side_effect = None
        chat.side_effect = [done, dict(content="bad"), yes]
        assert (await task.run("Save draft"))["success"]
        chat.side_effect = [done, dict(content='{"verified":false}'), done, yes]
        assert len((await task.run("Save draft"))["steps"]) == 1
        print("PASS failed reads, malformed and contradictory verdicts, retry and recovery")
        current.return_value = dict(front, hwnd=99)
        for act in ("type", "click", "double_click", "right_click", "drag", "key", "scroll"):
            chat.side_effect = [dict(content=json.dumps(dict(action=act)))]
            result = await task.run("Edit draft")
            assert result["stopped"] and "window changed" in result["error"], result
        do.assert_not_awaited()
        current.return_value = front
        chat.side_effect = [dict(content='{"action":"key","keys":"a"}'), done, yes]
        assert (await task.run("Edit draft"))["success"]
        do.assert_awaited_once()
        assert d._input_window.get() is None
        sees.side_effect = asyncio.CancelledError()
        try:
            await task.run("Edit draft")
        except asyncio.CancelledError:
            pass
        assert not d._state["task"]["running"]
        print("PASS same-process window switch blocks seven actions, stable focus works, cancellation releases task")
        with (patch.object(d, "_ready"), patch.object(d, "_gate", return_value=None),
              patch.object(d, "_target", return_value=(10, 20, None)),
              patch.object(d, "_app_at", side_effect=[front, dict(front, hwnd=100)]),
              patch.object(d, "_glide"), patch.object(d, "_post_mouse") as mouse):
            try:
                await d.click(x=10, y=20)
            except d.DesktopError as exc:
                assert "pointer changed" in str(exc)
            mouse.assert_not_called()
            print("PASS window replacement during pointer motion")


asyncio.run(main())
