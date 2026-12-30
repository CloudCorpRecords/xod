"""Browser previews must not reuse a previous page or block background DOM work."""
import asyncio
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import AsyncMock

sys.path.insert(0, os.environ.get("XOD_BENCH_BACKEND", str(Path(__file__).resolve().parents[2])))
tmp = tempfile.TemporaryDirectory()
os.environ.update(XOD_DATA_DIR=tmp.name, HOME=tmp.name, XOD_NO_UPDATE_CHECK="1",
                  PYTHON_KEYRING_BACKEND="keyring.backends.null.Keyring")
from app.services import browser_sandbox as bs


class Preview(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.sb = bs.BrowserSandboxService(port=0, data_dir=tmp.name + "/test")
        self.sb.latest_screenshot_uri = "stale"
        self.sb.take_screenshot = AsyncMock(return_value={"screenshot_uri": "fresh"})
        token = bs.background_chrome.set("")
        self.addCleanup(bs.background_chrome.reset, token)

    async def test_hidden_optional_skips_capture_and_drops_old_frame(self):
        self.assertEqual(await self.sb._mission_preview(hidden=True, wanted=False), {})
        self.sb.take_screenshot.assert_not_awaited()
        self.assertIsNone(self.sb.latest_screenshot_uri)

    def test_canvas_readback_ignores_index_churn_order_and_unrelated_dom(self):
        def visual(index, text):
            return {"source": "windows_ocr", "index": index, "text": text}
        before = bs._canvas_labels([visual(10001, "Blue"), visual(10002, "Green")])
        after = bs._canvas_labels([visual(10003, "Green"), {"text": "Time changed"}, visual(10004, "Blue")])
        self.assertEqual(before, after)
        self.assertNotEqual(before, bs._canvas_labels([visual(10005, "Finished")]))

    async def test_canvas_preview_keeps_observed_indexes(self):
        bs.background_chrome.set(None)
        self.sb._bind_scan("visual")
        self.sb._canvas_scans["visual"] = (float("inf"), (), {})
        await self.sb._mission_preview(hidden=False, wanted=True)
        self.sb.take_screenshot.assert_awaited_once_with(format="jpeg", quality=55, overlay_som=False)

    async def test_hidden_visual_request_is_honored_without_overlay(self):
        result = await self.sb._mission_preview(hidden=True, wanted=True)
        self.assertEqual(result["screenshot_uri"], "fresh")
        self.sb.take_screenshot.assert_awaited_once_with(format="jpeg", quality=55, overlay_som=False)

    async def test_visible_live_view_still_refreshes(self):
        await self.sb._mission_preview(hidden=False, wanted=False)
        self.sb.take_screenshot.assert_awaited_once_with(format="jpeg", quality=55, overlay_som=False)

    async def test_foreground_sandbox_keeps_numbered_controls(self):
        bs.background_chrome.set(None)
        await self.sb._mission_preview(hidden=True, wanted=False)
        self.sb.take_screenshot.assert_awaited_once_with(format="jpeg", quality=55, overlay_som=True)

    async def test_timeout_clears_old_frame(self):
        self.sb.take_screenshot.side_effect = TimeoutError
        self.assertEqual(await self.sb._mission_preview(hidden=True, wanted=True), {})
        self.assertIsNone(self.sb.latest_screenshot_uri)

    async def test_stop_is_not_swallowed(self):
        self.sb.take_screenshot.side_effect = asyncio.CancelledError
        with self.assertRaises(asyncio.CancelledError):
            await self.sb._mission_preview(hidden=True, wanted=True)
