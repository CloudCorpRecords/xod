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

    def test_field_transition_ignores_other_changes(self):
        before = dict(id="detail", fields=[["Owner:", "Avery"]], body="First", text="Owner: Avery")
        for fields in ([], [["Owner", "AVERY"]], [["Owner", "Loading…"]],
                       [["Owner", "Morgan"], ["Owner", "Casey"]], [["Coowner", "Morgan"]]):
            with self.subTest(fields=fields):
                self.assertFalse(bs._fresh_pane_detail(
                    "Who is the owner?", dict(before, body="Second", fields=fields), before))
        self.assertTrue(bs._fresh_pane_detail(
            "Who is the owner?", dict(before, body="Second", fields=[["Owner", "Morgan"]]), before))

    def test_table_field_requires_consensus_when_unchanged(self):
        prior = dict(id="detail", fields=[["Assigned team", "Operations"]], text="Assigned team Operations")
        goal = "Open the third issue on page 2 and leave it open. What is its assigned team?"
        current = dict(prior, rowFields=[["Assigned Team:", "Operations"]])
        self.assertTrue(bs._fresh_pane_detail(goal, current, prior))
        self.assertEqual(bs._pane_fact(goal, current), "Operations")
        for fields in ([], [["Team", "Operations"]], [["Assigned team", "Support"]],
                       [["Assigned team", "Operations"], ["Assigned team", "Operations"]]):
            with self.subTest(fields=fields):
                self.assertFalse(bs._fresh_pane_detail(goal, dict(current, rowFields=fields), prior))

    def test_mixed_fields_and_placeholders_are_not_single_facts(self):
        goal = "Who is the owner?"
        for value in ("", "Loading...", "Please wait", "Refreshing…", "Pending update"):
            pane = dict(fields=[["Owner", value]], rowFields=[["Owner", value]])
            self.assertIsNone(bs._pane_agreement(goal, pane))
            self.assertIsNone(bs._pane_fact(goal, pane))
        pane = dict(fields=[["Owner", "Morgan"], ["Team", "East"]])
        self.assertIsNone(bs._pane_fact("Who is the owner and what is the team?", pane))

    def test_changed_detail_must_match_row(self):
        goal = "Who is the owner?"
        prior = dict(id="detail", text="Owner Avery", fields=[["Owner", "Avery"]])
        pane = dict(id="detail", text="Owner Casey", fields=[["Owner", "Casey"]],
                    rowFields=[["Owner", "Morgan"]], body="Latest values")
        self.assertFalse(bs._fresh_pane_detail(goal, pane, prior))
        self.assertIsNone(bs._pane_agreement(goal, pane))

    def test_partial_identifier_change_requires_one_new_code(self):
        prior = dict(id="detail", text="Code 101")
        for text in ("Loading", "Code 101 Updated", "Code 303 Code 101", "Code 303 Code 404"):
            self.assertFalse(bs._fresh_pane_detail("What is the code?", dict(prior, text=text), prior))

    async def test_pane_wait_aborts_when_ownership_changes(self):
        prior = dict(id="detail", text="Code 101")
        binding = self.sb._page_binding(), self.sb.current_url

        async def switched(**kwargs):
            self.sb.active_tab_id = "elsewhere"
            return {"ordered_pane": dict(prior, text="Code 303", position=[3, 5], page=2)}

        self.sb.observe = AsyncMock(side_effect=switched)
        self.assertIsNone(await self.sb._wait_for_pane_detail("What is the code?", (3, 2), prior, binding, {}))
        self.sb.observe.assert_awaited_once()

    async def test_pane_wait_preserves_cancellation(self):
        self.sb.observe = AsyncMock(side_effect=asyncio.CancelledError())
        binding = self.sb._page_binding(), self.sb.current_url
        with self.assertRaises(asyncio.CancelledError):
            await self.sb._wait_for_pane_detail("Who is the owner?", (3, 2), {}, binding, {})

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

    def test_canvas_handoff_requires_a_new_visible_control(self):
        old = {"source": "windows_ocr", "text": "Options"}
        help_button = {"tag": "button", "text": "Help", "is_in_viewport": True}
        next_button = dict(help_button, text="Details")
        before = [old, help_button]
        for extra in ([], [dict(next_button, is_disabled=True)], [dict(next_button, is_in_viewport=False)]):
            self.assertIsNone(bs._canvas_transition(before, [help_button, *extra]))
        self.assertTrue(bs._canvas_transition(before, [help_button, next_button]))
        self.assertIsNone(bs._canvas_transition(before, [old, next_button]))

    async def test_ready_requires_a_stable_canvas_after_empty_document(self):
        blank = {"result": {"s": "complete", "n": 0, "canvas": False}}
        canvas = {"result": {"s": "complete", "n": 0, "canvas": True}}
        readings = [blank] * 6 + [canvas] * 2 + [blank] + [canvas] * 5
        self.sb.evaluate_js = AsyncMock(side_effect=readings)
        with unittest.mock.patch.object(bs.asyncio, "sleep", AsyncMock()):
            await self.sb._wait_for_page_ready(timeout=1)
        self.assertEqual(self.sb.evaluate_js.await_count, len(readings))

    async def test_canvas_preview_keeps_observed_indexes(self):
        bs.background_chrome.set(None)
        self.sb._bind_scan("visual")
        self.sb._canvas_scans["visual"] = (float("inf"), (), {})
        await self.sb._mission_preview(hidden=False, wanted=True)
        self.sb.take_screenshot.assert_awaited_once_with(format="jpeg", quality=55, planner=True, overlay_som=False)

    async def test_hidden_visual_request_is_honored_without_overlay(self):
        result = await self.sb._mission_preview(hidden=True, wanted=True)
        self.assertEqual(result["screenshot_uri"], "fresh")
        self.sb.take_screenshot.assert_awaited_once_with(format="jpeg", quality=55, planner=True, overlay_som=False)

    async def test_visible_live_view_still_refreshes(self):
        await self.sb._mission_preview(hidden=False, wanted=False)
        self.sb.take_screenshot.assert_awaited_once_with(format="jpeg", quality=55, planner=True, overlay_som=False)

    async def test_foreground_sandbox_keeps_numbered_controls(self):
        bs.background_chrome.set(None)
        await self.sb._mission_preview(hidden=True, wanted=False)
        self.sb.take_screenshot.assert_awaited_once_with(format="jpeg", quality=55, planner=True, overlay_som=True)

    async def test_timeout_clears_old_frame(self):
        self.sb.take_screenshot.side_effect = TimeoutError
        self.assertEqual(await self.sb._mission_preview(hidden=True, wanted=True), {})
        self.assertIsNone(self.sb.latest_screenshot_uri)

    async def test_stop_is_not_swallowed(self):
        self.sb.take_screenshot.side_effect = asyncio.CancelledError
        with self.assertRaises(asyncio.CancelledError):
            await self.sb._mission_preview(hidden=True, wanted=True)
