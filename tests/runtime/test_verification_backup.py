"""Real verifier and HTTP retry logic, isolated settings, no external requests."""
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
os.environ.update(XOD_DATA_DIR=tmp.name, HOME=tmp.name, XOD_NO_UPDATE_CHECK="1",
                  PYTHON_KEYRING_BACKEND="keyring.backends.null.Keyring")
from app.config import settings
from app.agent import worker
from app.services import inference_control as control, inference_policy, storage, verification_backup as backup
from app.services.llm import llm_service

storage.init_db()
GOAL = ("Have three workers read tickets.csv, leads.csv and contact.csv in parallel. "
        "Give only the extension for ticket 14. Read only.")


class Backup(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        settings.llm_provider = "fireworks"
        settings.llm_model = "test-primary"
        settings.llm_base_url = "https://api.fireworks.ai/inference/v1"
        settings.fixed_inference = False
        settings.inference_paused = False
        settings.fireworks_api_key = "synthetic-cloud-secret"
        inference_policy.set_allowed(True)
        self.saved = dict(provider="local", base_url="http://127.0.0.1:50991/v1", model="llama3.2:1b")
        self.save()
        backup.configure("off")
        self.log = []
        for name, data in {"tickets.csv":"id,team\n14,Blue\n15,Red",
                           "leads.csv":"team,lead\nRed,Bob\nBlue,Ana",
                           "contact.csv":"lead,ext\nBob,237\nAna,009"}.items():
            self.log.append(dict(name="team_delegate", args={}, out="", failed=False))
            self.log.append(dict(name="computer_read_file", args={"filepath":name}, out=data,
                                 failed=False, delegated_by=name))
        self.calls = []

    def save(self):
        storage.set_setting("inference_last_local", json.dumps(self.saved))

    async def check(self, code=503, answer="009", disable=False):
        async def send(client, request, **kw):
            self.calls.append(request.url.host)
            if request.url.host == "api.fireworks.ai":
                if disable and len(self.calls) == 3:
                    backup.configure("off")
                if code == 429 and len(self.calls) == 3:
                    return httpx.Response(429, json={"error":{"code":"insufficient_quota"}}, request=request)
                if code == 0:
                    raise httpx.ConnectError("offline", request=request)
                if code != 200:
                    return httpx.Response(code, text="unavailable", headers={"Retry-After":"0.25"}, request=request)
            else:
                self.assertEqual(str(request.url), self.saved["base_url"]+"/chat/completions")
                self.assertNotIn("synthetic-cloud-secret", str(request.headers.raw))
                self.assertNotIn("tools", json.loads(request.content))
                self.assertNotIn("237", str(request.content))
            return httpx.Response(200, request=request, json={"choices":[{"finish_reason":"stop",
                                  "message":{"role":"assistant","content":answer}}]})
        with patch.object(httpx.AsyncClient, "send", send):
            return await worker.done_check(GOAL, self.log, "009")

    async def test_default_and_commands(self):
        self.assertFalse(backup.status()["active"])
        self.assertNotIn("verification_backup", await self.check())
        self.assertEqual(len(self.calls), 3)
        self.assertIn("local", await control.command("/engine backup local"))
        self.assertTrue(backup.status()["active"])
        await control.command("/engine backup off")
        self.assertFalse(backup.status()["active"])

    async def test_exhaustion_then_exact_match(self):
        self.assertTrue(backup.configure("local")["success"])
        result = await self.check()
        self.assertTrue(result.get("done"), result)
        self.assertEqual(result["verification_backup"], {"provider":"local", "model":"llama3.2:1b"})
        self.assertEqual(self.calls, ["api.fireworks.ai"]*3 + ["127.0.0.1"])
        self.assertEqual(settings.llm_provider, "fireworks")

    async def test_quota_on_final_attempt(self):
        backup.configure("local")
        self.assertFalse((await self.check(code=429))["done"])
        self.assertEqual(self.calls, ["api.fireworks.ai"]*3)

    async def test_transport_failure(self):
        backup.configure("local")
        result = await self.check(code=0)
        self.assertTrue(result["done"], result)
        self.assertEqual(self.calls, ["api.fireworks.ai"]*3 + ["127.0.0.1"])

    async def test_backup_mismatch_fails_closed(self):
        backup.configure("local")
        result = await self.check(answer="9")
        self.assertFalse(result["done"])
        self.assertTrue(result["checker_error"])
        self.assertFalse(result.get("retry_format"))
        self.assertEqual(len(self.calls), 4)

    async def test_auth_refusal_and_malformed_content_do_not_switch(self):
        backup.configure("local")
        for code in (401, 403, 400, 200):
            self.calls.clear()
            verdict = await self.check(code=code, answer="not a verdict")
            self.assertFalse(verdict["done"])
            self.assertNotIn("127.0.0.1", self.calls)

    async def test_revoked_before_last_attempt(self):
        backup.configure("local")
        self.assertFalse((await self.check(disable=True))["done"])
        self.assertEqual(len(self.calls), 3)

    def test_limits(self):
        self.assertFalse(backup.configure("fireworks")["success"])
        self.assertTrue(backup.configure("local")["success"])
        for key, value in (("fixed_inference", True), ("inference_paused", True),
                           ("llm_provider", "ollama"), ("llm_model", "other")):
            with patch.object(settings, key, value):
                self.assertFalse(backup.status()["active"])
        inference_policy.set_allowed(False)
        self.assertFalse(backup.status()["active"])

    def test_changed_local_endpoint(self):
        backup.configure("local")
        self.saved["base_url"] = "http://localhost:8080/v1"
        self.save()
        self.assertFalse(backup.status()["active"])
        for url in ("http://localhost:65536/v1", "http://localhost:0/v1", "http://example.test:123/v1", "http://localhost:44@outside.test:80/v1",
                    "https://127.0.0.1:80/v1?key=test"):
            self.saved["base_url"] = url
            self.save()
            self.assertFalse(backup.configure("local")["success"])


if __name__ == "__main__":
    unittest.main()
