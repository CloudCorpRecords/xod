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

    async def comparison(self, reviewer, complete):
        return await reviewer.review(complete, task="work_check", messages=[{"role":"user", "content":"Check totals"}],
                                     max_tokens=8, think=False, temperature=0)

    async def test_comparison_uses_verification_permission_without_worker_access(self):
        self.assertTrue(backup.configure("local")["success"])
        self.assertIsNone(backup.worker_endpoint())
        reviewer = backup.ComparisonReview()
        async def send(client, request, **kw):
            self.calls.append(request.url.host)
            self.assertNotIn("tools", json.loads(request.content))
            if request.url.host == "api.fireworks.ai":
                return httpx.Response(503, request=request, headers={"Retry-After":"0.25"})
            self.assertEqual(str(request.url), self.saved["base_url"]+"/chat/completions")
            self.assertNotIn("synthetic-cloud-secret", str(request.headers.raw))
            return httpx.Response(200, request=request, json={"choices":[{"finish_reason":"stop",
                                  "message":{"role":"assistant","content":"YES"}}]})
        with patch.object(httpx.AsyncClient, "send", send):
            reply = await self.comparison(reviewer, llm_service.chat_completion)
        self.assertEqual(reply["content"], "YES")
        self.assertEqual(reviewer.used, {"provider":"local", "model":"llama3.2:1b"})
        self.assertEqual(self.calls, ["api.fireworks.ai"]*3 + ["127.0.0.1"])
        self.assertEqual(settings.llm_provider, "fireworks")
        self.assertIsNone(backup.worker_endpoint())

    async def test_comparison_no_switch_on_negative_or_late_opt_in(self):
        reviewer = backup.ComparisonReview()
        self.assertTrue(backup.configure("local")["success"])
        async def offline(**kw):
            self.assertNotIn("endpoint_override", kw)
            raise backup.Unavailable(llm_service.get_endpoint_info(), "offline")
        with self.assertRaises(backup.Unavailable):
            await self.comparison(reviewer, offline)
        async def reject(**kw):
            self.assertNotIn("endpoint_override", kw)
            return {"content":"NO"}
        reviewer = backup.ComparisonReview()
        self.assertEqual(await self.comparison(reviewer, reject), {"content":"NO"})
        self.assertIsNone(reviewer.used)

    async def test_comparison_checks_backup_identity_and_revocation(self):
        for fault in ("revoked", "wrong_model", "different_primary"):
            self.assertTrue(backup.configure("local")["success"])
            reviewer = backup.ComparisonReview()
            async def complete(**kw):
                if not kw.get("endpoint_override"):
                    info = llm_service.get_endpoint_info()
                    if fault == "different_primary":
                        info = dict(info, model="unrelated")
                    raise backup.Unavailable(info, "offline")
                self.assertNotEqual(fault, "different_primary")
                if fault == "revoked":
                    backup.configure("off")
                return {"content":"YES", "_provider":"local",
                        "_model":"other" if fault == "wrong_model" else self.saved["model"]}
            with self.assertRaises(backup.Unavailable if fault == "different_primary" else backup.RecoveryDisabled):
                await self.comparison(reviewer, complete)
            self.assertIsNone(reviewer.used)

    async def test_export_requires_worker_permission_and_matching_primary(self):
        for mode, model in (("off", "test-primary"), ("local", "test-primary"), ("continue_local", "different")):
            self.assertTrue(backup.configure(mode)["success"])
            recovery = backup.WorkerRecovery()
            async def unavailable(**kw):
                self.assertNotIn("endpoint_override", kw)
                raise backup.Unavailable(dict(provider="fireworks", model=model), "offline")
            with self.assertRaises(backup.Unavailable):
                await recovery.review_export(unavailable, task="work_check")
            self.assertIsNone(recovery.endpoint)

    async def test_export_rejects_wrong_backup_and_revocation(self):
        for revoke in (False, True):
            self.assertTrue(backup.configure("continue_local")["success"])
            recovery = backup.WorkerRecovery()
            async def complete(**kw):
                if "endpoint_override" not in kw:
                    raise backup.Unavailable(llm_service.get_endpoint_info(), "offline")
                self.assertTrue(kw["_backup_check"])
                if revoke:
                    backup.configure("local")
                return {"content": "YES", "_model": self.saved["model"] if revoke else "wrong", "_provider":"local"}
            with self.assertRaises(backup.RecoveryDisabled):
                await recovery.review_export(complete, task="work_check")

    async def test_export_cannot_turn_a_negative_decision_into_an_outage(self):
        self.assertTrue(backup.configure("continue_local")["success"])
        recovery = backup.WorkerRecovery()
        async def reject(**kw):
            self.assertNotIn("endpoint_override", kw)
            return {"content": "NO"}
        self.assertEqual(await recovery.review_export(reject, task="work_check"), {"content": "NO"})
        self.assertIsNone(recovery.endpoint)
        with self.assertRaises(ValueError):
            await recovery.review_export(reject, task="work_check", tools=[{}])

    async def test_export_downgrade_during_startup_blocks_local_request(self):
        self.assertTrue(backup.configure("continue_local")["success"])
        recovery = backup.WorkerRecovery()
        self.assertTrue(recovery.activate(backup.Unavailable(llm_service.get_endpoint_info(), "offline")))

        async def start(info):
            self.assertTrue(backup.configure("local")["success"])
            return info, None

        with patch.object(llm_service, "_ensure_local_or_route", start), patch.object(httpx.AsyncClient, "send") as send:
            with self.assertRaises(backup.RecoveryDisabled):
                await recovery.review_export(llm_service.chat_completion, task="work_check", think=False,
                                             messages=[{"role":"user","content":"Confirm the export."}])
            send.assert_not_called()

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

    async def mid_task(self, mode="continue_local", failure=503, repeat=False, revoke=False):
        from unittest.mock import AsyncMock
        from app.services import team
        goal = "Save the code K931 to note.txt and check its contents."
        ready = dict(os="fixture", shell="fixture", home=tmp.name, languages=[], online=False,
                     free_gb=100, admin=False, notes=[], blockers=[])
        ready["package managers"] = []
        path = Path(tmp.name) / "note.txt"
        self.tools = []
        self.assertTrue(backup.configure(mode)["success"])

        async def execute(name, args):
            self.tools.append(name)
            self.assertEqual(args["filepath"], "note.txt")
            if name == "computer_write_file":
                path.write_text(args["content"])
                return {"success": True, "message": "Confirmed write receipt 793"}
            self.assertEqual(name, "computer_read_file")
            return {"success": True, "content": path.read_text()}

        async def send(client, request, **kw):
            payload = json.loads(request.content)
            cloud = request.url.host == "api.fireworks.ai"
            self.calls.append(request.url.host)
            if cloud and len(self.calls) > 1:
                return httpx.Response(failure, text="failed", headers={"Retry-After":"0.25"}, request=request)
            if not cloud:
                self.assertEqual(request.url.host, "127.0.0.1")
                self.assertNotIn("synthetic-cloud-secret", str(request.headers.raw))
                if not payload.get("stream"):
                    result = json.dumps({"done":True, "proof":"Read note.txt. K931"})
                    return httpx.Response(200, request=request, json={"choices":[{"finish_reason":"stop",
                                          "message":{"role":"assistant","content":result}}]})
                self.assertIn("receipt 793", str(payload["messages"]))
                self.assertNotIn("team_delegate", str(payload.get("tools")))
                if revoke:
                    backup.configure("local")
            if len(self.tools) < 2:
                write = cloud or repeat
                args = {"filepath":"note.txt"}
                if write:
                    args["content"] = "K931"
                fn = dict(name="computer_write_file" if write else "computer_read_file", arguments=json.dumps(args))
                delta = {"tool_calls":[dict(index=0, id="tool"+str(len(self.calls)), function=fn)]}
                finish = "tool_calls"
            else:
                delta = {"content":"Saved note.txt and confirmed K931."}
                finish = "stop"
            frame = json.dumps({"choices":[dict(delta=delta, finish_reason=finish)]})
            return httpx.Response(200, request=request, text="data: "+frame+"\n\ndata: [DONE]\n\n")

        with (patch.object(worker, "readiness", AsyncMock(return_value=ready)),
              patch.object(team, "team_on", AsyncMock(return_value=False)),
              patch.object(httpx.AsyncClient, "send", send)):
            self.events = [e async for e in worker.stream(goal, [], {"goal":goal}, execute)]
        self.assertEqual(path.read_text(), "K931")
        self.assertEqual(settings.llm_provider, "fireworks")

    async def test_worker_stays_local_through_readback_and_check(self):
        await self.mid_task()
        self.assertEqual(self.tools, ["computer_write_file", "computer_read_file"], self.events[-4:])
        self.assertEqual(self.calls, ["api.fireworks.ai"]*4 + ["127.0.0.1"]*3, self.events[-4:])
        self.assertTrue(any(e.get("name")=="xod_self_check" and e.get("data",{}).get("done")
                            for e in self.events), self.events[-4:])

    async def test_worker_duplicate_and_revocation(self):
        for options in ({"repeat":True}, {"revoke":True}):
            self.calls.clear()
            await self.mid_task(**options)
            self.assertEqual(self.tools, ["computer_write_file"])
            self.assertTrue(any(e["type"]=="error" for e in self.events))
            self.assertEqual(self.calls.count("127.0.0.1"), 1)

    async def test_worker_verification_only_and_auth(self):
        for options in ({"mode":"local"}, {"failure":401}, {"failure":400}):
            self.calls.clear()
            await self.mid_task(**options)
            self.assertEqual(self.tools, ["computer_write_file"])
            self.assertNotIn("127.0.0.1", self.calls)

    async def test_worker_connect_failure_and_partial_stream(self):
        from unittest.mock import AsyncMock
        backup.configure("continue_local")
        for partial in (False, True):
            self.calls.clear()
            recovery = backup.WorkerRecovery()

            async def send(client, request, **kwargs):
                self.calls.append(request.url.host)
                if request.url.host == "api.fireworks.ai" and not partial:
                    raise httpx.ConnectError("offline", request=request)
                frame = json.dumps({"choices":[{"delta":{"content":"partial" if partial else "answer"}}]})
                return httpx.Response(200, request=request, text="data: "+frame+"\n\n"+("" if partial else "data: [DONE]\n\n"))

            with patch.object(httpx.AsyncClient, "send", send), patch("asyncio.sleep", AsyncMock()):
                events = [e async for e in recovery.decide(llm_service, messages=[{"role":"user","content":"Next"}])]
            if partial:
                self.assertEqual(self.calls, ["api.fireworks.ai"])
                self.assertEqual(events[-1]["type"], "error")
            else:
                self.assertEqual(self.calls, ["api.fireworks.ai"]*3 + ["127.0.0.1"])
                self.assertEqual(events[-1]["content"], "answer")

    async def test_independent_identifier(self):
        from unittest.mock import AsyncMock
        goal = "Read codes.txt and reply with only the product code."
        log = [dict(name="computer_read_file", args={"filepath":"codes.txt"}, out="product code 009", failed=False)]
        backup.configure("continue_local")
        endpoint = backup.worker_endpoint()
        response = {"_provider":"local", "_model":endpoint["model"], "content":"9"}
        with patch.object(llm_service, "chat_completion", AsyncMock(return_value=response)) as complete:
            bad = await worker.done_check(goal, log, "9", _backup=endpoint)
            self.assertFalse(bad["done"])
            complete.assert_not_called()
            self.assertFalse((await worker.done_check(goal, log, "009", _backup=endpoint))["done"])
            prompt = complete.call_args.kwargs["messages"][0]["content"]
            self.assertEqual(prompt.count("009"), 1)
            response["content"] = "009"
            self.assertTrue((await worker.done_check(goal, log, "009", _backup=endpoint))["done"])

    async def test_short_read_context(self):
        await control.command("/engine backup continue_local")
        self.assertTrue(backup.worker_endpoint())
        source = dict(name="computer_read_file", args={"filepath":"note.txt"}, out="Code K931")
        self.assertFalse(worker._finished_reads("Read note.txt and list.tsv", [source]))
        self.assertFalse(worker._finished_reads("Read note.txt", [dict(source, failed=True)]))
        self.assertFalse(worker._finished_reads("Read note.txt", [dict(source, out="x"*3000)]))
        sources = worker._finished_reads("Read note.txt", [source])
        recovery = backup.WorkerRecovery()

        class Model:
            async def deliberate_stream(inner, **kwargs):
                if not kwargs.get("endpoint_override"):
                    raise backup.Unavailable(llm_service.get_endpoint_info(), "offline")
                self.assertFalse(kwargs["tools"])
                self.assertNotIn("manual", str(kwargs["messages"]))
                self.assertIn("Read note.txt", str(kwargs["messages"]))
                self.assertIn("Code K931", str(kwargs["messages"]))
                yield {"type":"deliberation_complete", "content":"K931"}

        messages = [{"role":"system","content":"manual"}, {"role":"user","content":"Read note.txt"}]
        events = [e async for e in recovery.decide(Model(), completed_reads=sources, messages=messages,
                                                  tools=[{"function":{"name":"computer_read_file"}}], max_tokens=1024)]
        self.assertEqual([e["type"] for e in events], ["status", "deliberation_complete"])
        self.assertTrue(recovery.synthesizing)
        self.assertEqual(messages[0]["content"], "manual")

    async def test_backup_reroute_blocked(self):
        from unittest.mock import AsyncMock
        backup.configure("continue_local")
        recovery = backup.WorkerRecovery()
        recovery.endpoint = recovery.candidate
        primary = llm_service.get_endpoint_info()
        with (patch.object(llm_service, "_ensure_local_or_route", AsyncMock(return_value=(primary, None))),
              patch.object(httpx.AsyncClient, "send", AsyncMock()) as send):
            events = [e async for e in recovery.decide(llm_service, messages=[], tools=[])]
        self.assertEqual(events[0]["type"], "error")
        send.assert_not_called()

    async def test_separate_browser_opt_in(self):
        await control.command("/engine backup continue_local")
        self.assertFalse(backup.WorkerRecovery(draft=True).candidate)
        await control.command("/engine backup drafts_local")
        recovery = backup.WorkerRecovery(draft=True)
        failure = backup.Unavailable(llm_service.get_endpoint_info(), "offline")
        self.assertTrue(recovery.activate(failure))
        self.assertIn("unsubmitted browser drafts", await control.command("/engine status"))
        await control.command("/engine backup continue_local")
        self.assertTrue(backup.worker_endpoint())
        with self.assertRaises(backup.RecoveryDisabled):
            recovery.guard(recovery.endpoint)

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
