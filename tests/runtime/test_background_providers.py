"""Deterministic failure paths. No external traffic or changes to desktop preferences."""
import asyncio
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import AsyncMock, patch

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
base = Path(tempfile.mkdtemp(prefix="xod-background-tests-"))
os.environ.update(XOD_DATA_DIR=str(base), XOD_NO_UPDATE_CHECK="1", XOD_SPEECH="off",
                  PYTHON_KEYRING_BACKEND="keyring.backends.null.Keyring")
from app.config import settings
from app.services import inference_control, run_mode, runtime_limits
from app.services.llm import LLMService, ProviderAccountError, _retry_delay

MSG = [{"role": "user", "content": "test"}]
CLOUD = dict(provider="openai", model="fixture", base_url="https://fixture.invalid/v1", api_key="fixture")


class BackgroundTests(unittest.IsolatedAsyncioTestCase):
    @unittest.skipUnless(os.name == "nt", "Windows CUDA server")
    def test_prefill_setting_only_applies_to_affected_child(self):
        from app.services.underkeel_engine import launch_options
        binary = "underkeel-0.4.2-windows-x64-cuda.exe"
        with patch.dict(os.environ, UNDERKEEL_MODELS=str(base)):
            os.environ.pop("LLM_PREFILL_BATCH", None)
            self.assertEqual(launch_options(binary)["env"]["LLM_PREFILL_BATCH"], "2")
            self.assertNotIn("LLM_PREFILL_BATCH", launch_options()["env"])
            self.assertNotIn("LLM_PREFILL_BATCH", launch_options("underkeel.exe")["env"])
            self.assertNotIn("LLM_PREFILL_BATCH", os.environ)
            os.environ["LLM_PREFILL_BATCH"] = "16"
            self.assertEqual(launch_options(binary)["env"]["LLM_PREFILL_BATCH"], "16")

    async def test_router_skips_suspended_turns(self):
        from app.services import warmup
        with patch.object(warmup, "warm") as start:
            for status in ("needs_input", "needs_confirmation", "needs_steer"):
                warmup.after_turn([{"type": "tool_result", "name": "browser_run_mission", "data": {"status": status}}])
            warmup.after_turn([{"type":"lookup_clarification"}])
            start.assert_not_called()
            warmup.after_turn([{"type":"tool_result", "name":"browser_run_mission", "data":{"status":"completed"}}], spoken=True)
            start.assert_called_once_with(spoken=True, after_answer=True)

    async def test_export_verification_does_not_queue_router_before_ledger(self):
        from app.services import warmup
        event = {"type":"tool_result", "name":"computer_read_file", "id":"draft_read_1", "data":{"success":True}}
        with patch.object(warmup, "_suspended", {}):
            with patch.object(warmup, "warm") as start:
                for key in ("draft_read", "draft_read_1", "draft_read_2"):
                    warmup.after_turn([dict(event, id=key)], session_id=key)
                start.assert_not_called()
                for other in (dict(event, id="ordinary"), dict(event, data={"success":False})):
                    warmup.after_turn([other], session_id="other")
                self.assertEqual(start.call_count, 2)
            self.assertFalse(warmup.warm(session_id="draft_read_1")["warmed"])

    async def test_suspension_is_short_lived_and_chat_scoped(self):
        from app.services import warmup
        with (patch.object(warmup, "_suspended", {}),
              patch.object(warmup, "skip_reason", return_value="ordinary checks")):
            paused = [{"type":"lookup_clarification"}]
            warmup.after_turn(paused, session_id="A")
            self.assertEqual(warmup.warm(session_id="A")["reason"], "task awaiting reply")
            for other in (None, "B"):
                self.assertEqual(warmup.warm(session_id=other)["reason"], "ordinary checks")
            warmup.after_turn([], session_id="A")
            self.assertEqual(warmup.warm(session_id="A")["reason"], "ordinary checks")
            warmup.after_turn(paused, session_id="A")
            warmup._suspended["A"] -= warmup.EVERY + 1
            self.assertEqual(warmup.warm(session_id="A")["reason"], "ordinary checks")
            warmup.after_turn([], session_id="B")
            self.assertEqual(warmup._suspended, {})

    async def test_router_yields_to_foreground_turn_and_worker(self):
        from app.services import warmup, web_reader, soul
        from app.services.llm import llm_service
        with (patch.object(llm_service, "get_endpoint_info", return_value={"provider":"underkeel"}),
              patch.object(llm_service, "prefill", AsyncMock()) as prefill,
              patch.object(web_reader, "warm", AsyncMock()) as browser,
              patch.object(warmup, "_task", None), patch.object(warmup, "_last", 0),
              patch.object(warmup, "_dirty", True), patch.object(soul, "_busy", 0),
              patch.object(run_mode, "_started_light", False), patch.object(run_mode, "_quiet_until", 0)):
            self.assertTrue(warmup.warm(after_answer=True)["warmed"])
            soul._busy = 1
            await warmup._task
            self.assertEqual(warmup.warm()["reason"], "foreground work")
            soul._busy = 0
            async with runtime_limits.slot("local-inference", 1):
                self.assertEqual(warmup.warm()["reason"], "foreground work")
            prefill.assert_not_awaited()
            browser.assert_not_awaited()
            self.assertTrue(warmup.warm()["warmed"])
            await warmup._task
            prefill.assert_awaited_once()

    async def test_warmup_is_foreground_only(self):
        from app.services import warmup, web_reader
        from app.services.llm import llm_service
        from app.services.browser_sandbox import browser_sandbox_service
        with patch.object(llm_service, "get_endpoint_info", return_value={"provider": "underkeel"}), \
             patch.object(llm_service, "prefill", AsyncMock()) as prefill, \
             patch.object(browser_sandbox_service, "ensure_browser_running", AsyncMock()) as launch, \
             patch.object(warmup, "_task", None), patch.object(warmup, "_last", 0), \
             patch.object(run_mode, "_started_light", False), patch.object(web_reader, "_launch_lock", None):
            self.assertTrue(warmup.warm(after_answer=True)["warmed"])
            run_mode.desktop_state(True)
            await warmup._task
            self.assertFalse(warmup.warm()["warmed"])
            self.assertFalse(await web_reader.warm())
            run_mode.desktop_state(False)
            with patch.object(settings, "inference_paused", True):
                self.assertFalse(warmup.warm()["warmed"])
            with patch.object(run_mode, "_started_light", True):
                self.assertFalse(warmup.warm()["warmed"])
            launch.assert_not_awaited()
            prefill.assert_not_awaited()
            self.assertTrue(warmup.warm()["warmed"])
            await warmup._task
            await asyncio.sleep(0)
            prefill.assert_awaited_once()
            launch.assert_awaited_once()

    async def test_underkeel_readiness_skips_unrelated_servers(self):
        from app.services import capabilities, autoconnect, inference_policy, underkeel_engine
        from app.services.llm import llm_service
        with patch.object(settings, "llm_provider", "underkeel"), patch.object(settings, "llm_model", "llama3.2:3b"), \
             patch.object(autoconnect, "discover", AsyncMock()) as scan, \
             patch.object(underkeel_engine, "user_off", return_value=False), \
             patch.object(inference_policy, "allowed", return_value=True), \
             patch.object(underkeel_engine, "binary_path", return_value="fixture.exe") as binary, \
             patch.object(llm_service, "get_underkeel_status", AsyncMock(return_value={"online": False})) as probe:
            self.assertIsNone((await capabilities._chat_model())["problem"])
            binary.return_value = None
            self.assertTrue((await capabilities._chat_model())["problem"])
            probe.return_value = {"online": True, "loaded_model": {"key": "other"}}
            self.assertIsNone((await capabilities._chat_model())["problem"])
            with patch.object(settings, "inference_paused", True):
                self.assertTrue((await capabilities._chat_model())["problem"])
            scan.assert_not_awaited()

    async def test_recovery_only_for_dead_owned_child_before_output(self):
        from unittest.mock import Mock
        from app.services import underkeel_engine as uk, inference_policy
        from app.services.llm import _recover_underkeel
        info = dict(provider="underkeel", model="fixture", base_url="http://127.0.0.1:11435/v1")
        child = Mock()
        child.poll.return_value = 1
        engine = uk.UnderkeelEngine()
        engine.started_at, engine.proc = 10, child
        async def start(model):
            engine.started_at = 20
            child.poll.return_value = None
            return dict(engine="underkeel", loaded_model=model)
        engine.ensure_running = AsyncMock(side_effect=start)
        with patch.object(uk, "underkeel_engine", engine), patch.object(uk, "user_off", return_value=False), \
             patch.object(uk, "native_base", return_value="http://127.0.0.1:11435"), \
             patch.object(inference_policy, "allowed", return_value=True), \
             patch.object(settings, "llm_provider", "underkeel"), patch.object(settings, "llm_model", "fixture"):
            for flag in ("adopted", "inference_paused"):
                with patch.object(engine if flag == "adopted" else settings, flag, True):
                    self.assertFalse(await _recover_underkeel(info, 10, attempted=False, partial=False))
            self.assertFalse(await _recover_underkeel(info, 10, attempted=True, partial=False))
            self.assertFalse(await _recover_underkeel(info, 10, attempted=False, partial=True))
            self.assertFalse(await _recover_underkeel(info, None, attempted=False, partial=False))
            engine.ensure_running.assert_not_awaited()
            self.assertTrue(await _recover_underkeel(info, 10, attempted=False, partial=False))
            engine.ensure_running.assert_awaited_once_with("fixture")

    def setUp(self):
        settings.inference_paused = False
        self.service = LLMService()
        self.addCleanup(run_mode.desktop_state, False)

    def test_preferences_roundtrip(self):
        run_mode.PREFS.write_text(json.dumps({"other": "untouched", "lightweight": False}))
        run_mode.set(background=True, light_background=True)
        run_mode.set(headless=True)
        run_mode.set(told_background=True)
        self.assertTrue(run_mode.get()["light_background"])
        saved = json.loads(run_mode.PREFS.read_text())
        self.assertEqual(saved["other"], "untouched")
        self.assertTrue(saved["toldBackground"])
        run_mode.set(background=False, light_background=False)
        self.assertFalse(run_mode.get()["background"])

    async def test_autoconnect_resumes_after_open(self):
        from app.services import autoconnect
        waits = []

        async def sleep(seconds):
            waits.append(seconds)
            if len(waits) == 2:
                check.assert_not_awaited()
                run_mode.desktop_state(False)
            if len(waits) == 3:
                raise asyncio.CancelledError

        run_mode.desktop_state(True)
        with patch.dict(os.environ, XOD_AUTOCONNECT="on"), \
             patch.object(autoconnect, "check", new_callable=AsyncMock) as check, \
             patch.object(asyncio, "sleep", sleep):
            with self.assertRaises(asyncio.CancelledError):
                await autoconnect.loop()
            check.assert_awaited_once()

    def test_lease_and_approvals(self):
        with patch.object(run_mode, "_started_light", False):
            with patch("time.monotonic", return_value=20):
                run_mode.desktop_state(True)
                self.assertTrue(run_mode.background_active())
                for key in ("partner_watchdog", "muse_app"):
                    self.assertFalse(run_mode.skip(key))
                self.assertIn("autoconnect", run_mode.server_status()["skipped_now"])
            with patch("time.monotonic", return_value=86):
                self.assertFalse(run_mode.background_active())
                self.assertFalse(run_mode.server_status()["skipped_now"])

    async def test_cancel_paused_queue(self):
        async def queued():
            async with runtime_limits.inference({"provider": "underkeel"}):
                self.fail("admitted paused request")
        async with runtime_limits.slot("local-inference", 1):
            task = asyncio.create_task(queued())
            await asyncio.sleep(0)
            self.assertFalse(task.done())
            settings.inference_paused = True
        with self.assertRaisesRegex(RuntimeError, "inference is off"):
            await task
        settings.inference_paused = False

    async def test_merge_status_burst_and_force_read(self):
        async def reply(*args, **kwargs):
            await asyncio.sleep(.01)
            return httpx.Response(200, json={"engine": "underkeel", "loaded_model": "sample"})
        with patch.object(httpx.AsyncClient, "get", AsyncMock(side_effect=reply)) as get:
            read = self.service._underkeel_status_json
            values = await asyncio.gather(*(read("http://localhost") for _ in range(12)))
            self.assertEqual(get.await_count, 1)
            self.assertTrue(all(v["loaded_model"] == "sample" for v in values))
            await read("http://localhost", force=True)
            self.assertEqual(get.await_count, 2)

    async def test_delayed_poll_uses_answer_received_while_queued(self):
        root = "http://localhost"
        read = self.service._underkeel_status_json
        async with runtime_limits.slot("underkeel-status", 1):
            queued = asyncio.create_task(read(root))
            await asyncio.sleep(0)
            self.assertFalse(queued.done())
            old = {"engine":"underkeel", "loaded_model":"prior"}
            self.service._uk_status_cache = (root, 0, old)
        with patch.object(httpx.AsyncClient, "get", AsyncMock(return_value=httpx.Response(
                200, json={"engine":"underkeel", "loaded_model":"current"}))) as get:
            self.assertEqual(await queued, old)
            get.assert_not_awaited()
            self.assertEqual((await read(root))["loaded_model"], "current")
            get.assert_awaited_once()

    async def test_paused_load_and_adopted_catalog(self):
        with patch("app.services.underkeel_engine.binary_path", return_value=None), \
             patch("app.services.llm.llm_service.get_underkeel_status", AsyncMock(return_value={
                 "models": [{"key": "same"}, {"key": "same"}, {"key": "b"}, {}]})):
            self.assertEqual((await inference_control.underkeel_models())["models"], ["same", "b"])
        settings.inference_paused = True
        with self.assertRaisesRegex(RuntimeError, "inference is off"):
            await self.service.load_underkeel_model("x")
        settings.inference_paused = False

    def test_server_backoff(self):
        for raw, expected in [("5", 5), ("0", .25), ("nan", 1.5), ("bad", 1.5), ("60", None)]:
            self.assertEqual(_retry_delay(httpx.Response(429, headers={"Retry-After": raw}), 1), expected)

    async def test_inactive_billing_is_terminal(self):
        for method in (self.service.chat_completion, self.service.stream_chat_completion,
                       self.service.deliberate_stream):
            response = httpx.Response(429, json={"error": {"code": "billing_not_active"}})
            with patch.object(httpx.AsyncClient, "send", AsyncMock(return_value=response)) as send:
                if method == self.service.chat_completion:
                    with self.assertRaisesRegex(ProviderAccountError, "inactive API billing"):
                        await method(MSG, endpoint_override=CLOUD)
                else:
                    events = [v async for v in method(MSG, endpoint_override=CLOUD)]
                    self.assertIn("inactive API billing", events[-1]["content"])
                self.assertEqual(send.await_count, 1)

    async def test_rate_limit_and_same_provider(self):
        seen = []
        async def send(client, request, **kwargs):
            seen.append(request.url.host)
            if len(seen) == 1:
                return httpx.Response(429, headers={"Retry-After": "2"}, request=request)
            return httpx.Response(200, json={"choices": [{"message": {"content": "done"}}]}, request=request)
        with patch.object(httpx.AsyncClient, "send", send), patch("asyncio.sleep", AsyncMock()) as sleep:
            msg = await self.service.chat_completion(MSG, endpoint_override=CLOUD)
            self.assertEqual(msg["content"], "done")
            self.assertEqual(seen, ["fixture.invalid"] * 2)
            sleep.assert_any_await(2.0)

    async def test_stream_retries_release_worker_and_do_not_silently_end(self):
        for method in (self.service.stream_chat_completion, self.service.deliberate_stream):
            waits = []
            async def pause(delay):
                self.assertEqual(runtime_limits._gate("remote-inference")["active"], 0)
                waits.append(delay)
            async def send(client, request, **kwargs):
                return httpx.Response(429, headers={"Retry-After": "4"}, request=request)
            with patch.object(httpx.AsyncClient, "send", send), patch("asyncio.sleep", pause):
                events = [v async for v in method(MSG, endpoint_override=CLOUD)]
                self.assertEqual(waits, [4, 4])
                self.assertEqual(events[-1]["type"], "error")

if __name__ == "__main__":
    unittest.main(verbosity=2)
