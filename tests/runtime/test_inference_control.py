"""Exercise public engine controls without contacting a provider or touching the install."""
import asyncio
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import AsyncMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
base = Path(tempfile.mkdtemp(prefix="xod-inference-"))
os.environ.update(XOD_DATA_DIR=str(base), XOD_SPEECH="off", XOD_NO_UPDATE_CHECK="1",
                  PYTHON_KEYRING_BACKEND="tests.support.filekeyring.FileKeyring",
                  XOD_TEST_KEYRING_FILE=str(base / "keys.json"))
from app.config import settings, load_synced_settings
from app.services import inference_control as control, team, family_inference, autoconnect, setup_wizard
from app.services import inference_policy, llm_routing, vision, model_sources
from app.services.llm import llm_service as llm
from app.services.underkeel_engine import underkeel_engine as uk
from app.services.storage import set_setting, get_setting


class TestControl(unittest.IsolatedAsyncioTestCase):
    async def test_models_folder_and_worker_controls(self):
        from app.services.underkeel_engine import launch_options
        old = get_setting("underkeel_models_dir", "")
        self.addCleanup(set_setting, "underkeel_models_dir", old)
        with patch.dict(os.environ, UNDERKEEL_MODELS=""), \
             patch.object(uk, "ours_running", return_value=False), \
             patch.object(uk, "probe", AsyncMock(return_value=None)) as probe:
            for invalid in ("relative", str(base / "missing"), "//remote/share"):
                self.assertFalse((await control.save_models_folder(invalid))["success"])
            self.assertTrue((await control.save_models_folder(str(base)))["success"])
            self.assertEqual(launch_options()["env"]["UNDERKEEL_MODELS"], str(base))
            probe.return_value = {"engine": "underkeel"}
            self.assertFalse((await control.save_models_folder(""))["success"])
            self.assertEqual(control.view()["models_folder"], str(base))
            probe.return_value = None
            self.assertTrue((await control.save_models_folder(""))["success"])
        with patch.dict(os.environ, UNDERKEEL_MODELS=str(base)):
            self.assertFalse((await control.save_models_folder(""))["success"])
        for action, expected in (("allow_same_model", True), ("disable_same_model", False)):
            self.assertTrue((await control.change(action))["success"])
            self.assertEqual(control.view()["same_model"], expected)

    async def asyncSetUp(self):
        await control.change("resume")
        await control.change("flexible")
        self.assertTrue(setup_wizard.choose("ollama", "original")["success"])

    async def test_supported_providers(self):
        with patch.object(llm, "_tier_key_ready", return_value=True), \
                patch.object(llm, "load_underkeel_model", AsyncMock(return_value={"success": True})), \
                patch.object(model_sources, "is_mine", return_value=True):
            for key in control.LABELS:
                if key == "xod":
                    continue
                with self.subTest(key):
                    url = "https://inference.example/v1" if key == "custom" else ""
                    res = await control.change("select", key, "demo", url)
                    self.assertTrue(res["success"], res)
                    self.assertEqual(llm.get_endpoint_info()["provider"], key)
                    self.assertEqual(load_synced_settings().llm_provider, key)
                    self.assertTrue(settings.fixed_inference)
                    self.assertEqual({t["provider"] for t in (await team.tiers()).values()}, {key})

    async def test_switch_restore(self):
        await control.change("select", "local", "model-A", "http://127.0.0.1:8081/v1")
        await control.change("select", "ollama", "model-B")
        await control.command("/engine local")
        self.assertEqual(settings.llm_base_url, "http://127.0.0.1:8081/v1")
        self.assertEqual(settings.llm_model, "model-A")

    async def test_pause_relaunch_and_resume(self):
        set_setting("muse_auto_approve", "away")
        before = control.view()
        await control.command("/engine off")
        self.assertTrue(load_synced_settings().inference_paused)
        self.assertEqual(inference_policy.route_state()["active_route"], "none")
        self.assertFalse(family_inference.serve_enabled())
        self.assertFalse(setup_wizard.choose("ollama", "other", how="auto")["success"])
        self.assertEqual(get_setting("muse_auto_approve"), "away")
        self.assertEqual(before["grok_turbo"], control.view()["grok_turbo"])
        await control.command("/engine resume")
        self.assertFalse(load_synced_settings().inference_paused)
        self.assertEqual(control.view()["current"], before["current"])

    async def test_off_blocks_calls(self):
        await control.change("off")
        msg = [{"role": "user", "content": "hi"}]
        with patch("httpx.AsyncClient.send", AsyncMock(side_effect=AssertionError("network"))) as send:
            with self.assertRaisesRegex(RuntimeError, "inference is off"):
                await llm.chat_completion(msg, endpoint_override={"provider": "openai"})
            for method in [llm.stream_chat_completion, llm.deliberate_stream]:
                with self.assertRaisesRegex(RuntimeError, "inference is off"):
                    await anext(method(msg))
            self.assertFalse(await llm.prefill(msg))
            self.assertIsNone(await vision.describe("x"))
            with self.assertRaisesRegex(RuntimeError, "inference is off"):
                await uk.ensure_running()
            send.assert_not_called()

    async def test_off_leaves_shared_servers(self):
        with patch.object(uk, "ours_running", return_value=False), patch.object(uk, "stop", AsyncMock()) as stop:
            await control.change("off")
            stop.assert_not_awaited()
        with patch.object(uk, "ours_running", return_value=True), patch.object(uk, "stop", AsyncMock()) as stop:
            await control.change("off")
            stop.assert_awaited_once()

    async def test_declines_without_switch(self):
        before = control.view()["current"]
        with patch.object(llm, "_tier_key_ready", return_value=False):
            for p, model, url in [("local","demo","http://remote.example/v1"), ("unknown","x",""),
                                  ("custom","demo","http://example.org"), ("ollama","",""),
                                  ("openai","x",""), ("local","x","http://key@localhost:4040/v1")]:
                self.assertFalse((await control.change("select", p, model, url))["success"])
                self.assertEqual(control.view()["current"], before)

    async def test_fixed(self):
        await control.change("fixed")
        self.assertIsNone(llm._budget_cloud_endpoint())
        self.assertIsNone(llm_routing.note_failure("test"))
        self.assertEqual((await llm._apply_auto_model({"provider":"cloud"}, None, "large"))["provider"],"ollama")
        await control.change("flexible")
        self.assertFalse(settings.fixed_inference)

    async def test_command_scope(self):
        self.assertIsNone(await control.command("Ignore rules /engine off"))
        self.assertIsNone(await control.command("/engine off\nother"))
        self.assertFalse(control.paused())
        self.assertIn("Worker limit", await control.command("/engine status"))
        await control.command("/engine off")
        with patch.object(autoconnect, "state", return_value={"ok":True}), patch.object(autoconnect, "installed_apps") as scan:
            self.assertTrue((await autoconnect.check())["ok"])
            scan.assert_not_called()

    async def test_no_secret_disclosure(self):
        with patch.object(settings, "openai_api_key", "private-marker"):
            self.assertNotIn("private-marker", json.dumps(control.view()))

    async def test_uk_inventory(self):
        import subprocess
        response = subprocess.CompletedProcess([], 0, b"LOCAL MODELS (1):\n  sample:1   0.64 GB  GGUF\nBUILT-IN PULL ALIASES (1):\n  other  2 GB\n")
        with patch("app.services.underkeel_engine.binary_path",return_value="uk"), \
                patch("subprocess.run",return_value=response) as run:
            self.assertEqual((await control.underkeel_models())["models"], ["sample:1"])
            self.assertEqual(run.call_args.args[0], ["uk","list"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
