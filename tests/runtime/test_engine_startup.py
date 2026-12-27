"""Local inference discovery, memory accounting and startup races."""
import asyncio
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import AsyncMock, patch

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
os.environ.update(XOD_DATA_DIR=tmp.name, HOME=tmp.name, XOD_NO_UPDATE_CHECK="1",
                  PYTHON_KEYRING_BACKEND="keyring.backends.null.Keyring")
from app.services import engine_probe, model_budget, storage, underkeel_engine as uk
from app.services.llm import llm_service

storage.init_db()


class Discovery(unittest.IsolatedAsyncioTestCase):
    def test_only_local_connect_changes(self):
        with patch.object(engine_probe.os, "name", "nt"):
            for addr in ("http://127.0.0.1:1", "http://[::1]:1", "http://localhost:1"):
                config = engine_probe.options(addr, 3)
                self.assertLess(config["timeout"].connect, 1)
                self.assertEqual(config["timeout"].read, 3)
                self.assertFalse(config["trust_env"])
            for addr in ("https://localhost:1", "http://localhost.test:1", "http://localhost@example.test"):
                self.assertEqual(engine_probe.options(addr, 3), {"timeout":3})
        with patch.object(engine_probe.os, "name", "posix"):
            self.assertEqual(engine_probe.options("http://localhost:1", 3), {"timeout":3})

    async def test_parallel_inventory_waits_for_all(self):
        started = set()
        all_started = asyncio.Event()

        async def arrive(name):
            started.add(name)
            if len(started) == 3:
                all_started.set()
            await asyncio.wait_for(all_started.wait(), 2)

        async def studio():
            await arrive("studio")
            return dict(online=True, models=[dict(key="active", size_gb=2, is_loaded=True),
                                             dict(key="idle", size_gb=4, is_loaded=False)])

        async def ollama(client, url):
            await arrive("ollama")
            return httpx.Response(200, json={"models":[{"name":"small", "size":model_budget.GB}]})

        async def underkeel(**kwargs):
            await arrive("underkeel")
            await asyncio.sleep(.03)
            return dict(online=True, loaded_model={"key":"local"}, weight_gb=3)

        with (patch.object(llm_service, "get_lmstudio_status", studio),
              patch.object(httpx.AsyncClient, "get", ollama),
              patch.object(llm_service, "get_underkeel_status", underkeel)):
            engines = (await model_budget._observe())["engines"]
        for key, weight in (("lm_studio",2), ("ollama",1), ("underkeel",3)):
            self.assertEqual([m["gb"] for m in engines[key]["models"]], [weight])

    async def test_one_failed_probe_keeps_other_engines(self):
        with (patch.object(llm_service, "get_lmstudio_status", AsyncMock(side_effect=ValueError())),
              patch.object(httpx.AsyncClient, "get", AsyncMock(side_effect=httpx.ConnectError("offline"))),
              patch.object(llm_service, "get_underkeel_status", AsyncMock(return_value={"online":True}))):
            engines = (await model_budget._observe())["engines"]
        self.assertTrue(engines["underkeel"]["running"])
        self.assertFalse(engines["ollama"]["running"])
        self.assertFalse(engines["lm_studio"]["running"])

    async def test_managed_service_started_during_budget_check(self):
        engine = uk.UnderkeelEngine()
        status = dict(engine="underkeel", loaded_model="test")
        with (patch.object(uk, "binary_path", return_value="fake"),
              patch.object(uk, "_estimate_gb", return_value=1),
              patch.object(uk, "_adoptable", return_value=True),
              patch.object(uk, "user_off", return_value=False),
              patch.object(engine, "probe", AsyncMock(return_value=status)),
              patch.object(model_budget.model_budget, "require_load", AsyncMock()) as gate,
              patch.object(uk.subprocess, "Popen") as launch):
            self.assertEqual(await engine._start_locked("test"), status)
            self.assertTrue(engine.adopted)
            gate.assert_awaited_once()
            launch.assert_not_called()

    async def test_disabled_during_startup(self):
        engine = uk.UnderkeelEngine()
        with (patch.object(uk, "binary_path", return_value="fake"),
              patch.object(uk, "user_off", return_value=True),
              patch.object(engine, "probe", AsyncMock(return_value=None)),
              patch.object(uk.subprocess, "Popen") as launch):
            with self.assertRaisesRegex(RuntimeError, "off"):
                await engine._start_locked()
            launch.assert_not_called()


if __name__ == "__main__":
    unittest.main()
