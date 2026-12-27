"""Exercise the same ASGI route as desktop chat with isolated files and synthetic replies."""
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import AsyncMock, patch

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
profile = Path(tempfile.mkdtemp(prefix="xod-chat-test-"))
os.environ.update(XOD_DATA_DIR=str(profile), HOME=str(profile), XOD_SPEECH="off",
                  XOD_NO_UPDATE_CHECK="1", PYTHON_KEYRING_BACKEND="keyring.backends.null.Keyring")
from app import main
from app.agent import worker, researcher, tools
from app.config import settings
from app.services import run_mode, storage, team
from app.services.llm import llm_service

storage.init_db()


class ChatFleet(unittest.IsolatedAsyncioTestCase):
    async def test_unverified_joint_read_never_falls_back_to_inference(self):
        execute = AsyncMock(return_value={"success": True, "content": "unverified", "filepath": "orders.csv"})
        jobs = [{"task": "Read orders.csv. Return the file for joint analysis.", "tier": "standard"}]
        with patch.object(team, "tiers", new_callable=AsyncMock) as tiers, patch.object(
                llm_service, "deliberate_stream") as model:
            events = [e async for e in team.delegate_many(jobs, execute, joint_reads=True)]
            tiers.assert_not_awaited()
            model.assert_not_called()
        execute.assert_awaited_once()
        result = events[-1]["results"][0]
        self.assertFalse(result["success"])
        self.assertIn("could not be verified", result["summary"])

    def test_task_context_is_not_a_profile_update(self):
        from app.services import user_memory as memory
        for request in ("I'm signed in as pat@example.test. Search my email for surveys.",
                        "Go through my email and check my work laptop.",
                        "I’m signed in to my work email. Look for surveys.",
                        "I'm already logged into my work account. Open my project.",
                        "Search for invoices in my email and save to my desktop."):
            self.assertFalse(memory.worth_a_look(request), request)
        for fact in ("I'm signed in. I prefer weekly reports.", "My work email is pat@example.test.",
                     "I work in Chicago.", "Remember that I'm logged in as Pat.",
                     "Forget my email.", "I'm a nurse in Austin and my dog is called Biscuit."):
            self.assertTrue(memory.worth_a_look(fact), fact)

    def test_directory_lookup_minimizes_the_export(self):
        from app.agent.tabular_evidence import JointReads, lookup_question
        q = "Who's the approver for reference code R77? Use answers.csv, claims.tsv and teams.csv."
        plan = lookup_question(q)
        data = {"answers.csv":"Reference code,Net total\nR77,99.99\n",
                "claims.tsv":"Reference code\tTeam\nR77\tOps\nR78\tBlue\n",
                "teams.csv":"Team,Approver\nBlue,Pat\nOps,Ari\n"}
        for mode in ("solo", "parallel"):
            if mode == "parallel":
                plan = lookup_question(q.replace("reference code R77", "this reference code"))
            joint = JointReads.plan(plan[mode], plan["files"], None)
            if mode == "parallel":
                joint.sources.update({**data, "answers.csv":data["answers.csv"] + "R78,10.00\n"})
                self.assertIsNone(joint.project())
                self.assertIn("Which reference code", joint.failure)
                joint = JointReads.plan(plan[mode], plan["files"], None)
            joint.sources.update(data)
            projected = joint.project()
            self.assertEqual(projected["answers.csv"], "Reference code\nR77\n")
            self.assertNotIn("Pat", str(projected))
            self.assertNotIn("99.99", str(projected))
            table = worker._linked_lookup(plan[mode], projected)
            self.assertEqual(table["csv"], "Reference code,Team,Approver\nR77,Ops,Ari\n")
            for key, changed in (("claims.tsv", data["claims.tsv"] + "R77\tBlue\n"),
                                 ("answers.csv", data["answers.csv"] + "R77,1.00\n"),
                                 ("claims.tsv", data["claims.tsv"].replace("R77", "R00")),
                                 ("teams.csv", data["teams.csv"] + "Ops,Lee\n")):
                joint.sources.update({**data, key:changed})
                self.assertIsNone(joint.project())
                self.assertFalse(joint.sources)

    def test_ordered_multi_field_lookup(self):
        from app.agent.tabular_evidence import JointReads, lookup_question, projection_gap
        query = "Can you get the extension, region and owner for asset #A9 from assets.csv and sites.tsv?"
        data = {"assets.csv":"asset,site,region,notes\nA9,N,west,PRIVATE\nA3,S,east,DECOY\n",
                "sites.tsv":"site\towner\text\nS\tKate\t0079\nN\tRay\t0098\n"}
        plan = lookup_question(query)
        for mode in ("solo", "parallel"):
            goal = plan[mode]
            batch = JointReads.plan(goal, plan["files"], None)
            batch.sources.update(data)
            projected = batch.project()
            for other in ("PRIVATE", "DECOY", "Kate", "0079"):
                self.assertNotIn(other, str(projected))
            table = worker._linked_lookup(goal, projected)
            expected = ["0098", "west", "Ray"]
            for wrong in ("98, west, Ray", "0098, west, Kate", "Ray, west, 0098", "0098"):
                candidate = []
                self.assertTrue(projection_gap(table, goal, wrong, candidate=candidate))
                self.assertEqual(candidate, expected)
            receipts = []
            self.assertFalse(projection_gap(table, goal, ", ".join(expected), receipts=receipts))
            self.assertIn("ext=0098, region=west, owner=Ray", receipts[0])
            for bad in ("extension, ext and owner", "extension and unknown", "asset and owner"):
                batch = JointReads.plan(goal.replace("extension, region and owner", bad), plan["files"], None)
                batch.sources.update(data)
                self.assertIsNone(batch.project())

    def test_literal_lookup_grammar(self):
        from app.agent.tabular_evidence import lookup_question
        q = "Can you look up the shipping code for order #A-009 in orders.csv and carriers.tsv?"
        plan = lookup_question(q)
        self.assertEqual(plan["files"], ["orders.csv", "carriers.tsv"])
        self.assertIn("shipping code for order A-009", plan["solo"])
        for other in (q.replace("in orders", "in ../orders"), q.replace("carriers.tsv", "ORDERS.csv"),
                      q.replace("carriers.tsv", "notes.txt"), q + " Send it to the buyer.",
                      q.replace("shipping code", "shipping code or cost"),
                      q.replace("shipping code", "cost and Cost"),
                      q.replace("shipping code", "cost and send invoice"),
                      q.replace("shipping code", "cost, tax, fee, owner, carrier, region"),
                      q.replace("A-009", "A-009 or B-010"), "Don't " + q):
            self.assertIsNone(lookup_question(other), other)

    async def test_joint_reads_reject_partial_sources_and_restore_scope(self):
        from app.agent.tabular_evidence import JointReads, joint_read, lookup_question
        plan = lookup_question("What is the owner for device 38 from devices.csv and sites.csv?")
        name = "devices.csv"
        result = {"filepath": name, "success": True, "content": "id,site\n38,A\n"}
        for changed in ({"is_truncated": True}, {"sliced_range":"1-2"}, {"filepath":"other.csv"},
                        {"embedded_instructions":{"quote":"untrusted"}}, {"content":"é"*30001}):
            tool = AsyncMock(return_value={**result, **changed})
            joint = JointReads.plan(plan["solo"], plan["files"], tool)
            self.assertFalse((await joint.read("computer_read_file", {"filepath":name}))["success"])
            self.assertEqual(joint.sources, {})
            self.assertIsNone(joint_read.get())
        tool = AsyncMock(side_effect=RuntimeError("read failed"))
        joint = JointReads.plan(plan["solo"], plan["files"], tool)
        with self.assertRaises(RuntimeError):
            await joint.read("computer_read_file", {"filepath":name})
        self.assertIsNone(joint_read.get())
        await joint.read("computer_read_file", {"filepath":"extra.csv"})
        tool.assert_awaited_once()

    async def test_large_tables_are_joined_before_any_model_request(self):
        workspace = profile / "large"
        workspace.mkdir(exist_ok=True)
        team.save(enabled=True, same_model_workers=True, max_parallel=2)
        run_mode.desktop_state(True)
        self.addCleanup(run_mode.desktop_state, False)
        query = "What's the code for device 0317? Use devices.csv, sites.tsv and regions.csv."
        files = {
            "devices.csv": "id,site,comment\n" + "".join(
                f"{i:04d},S{i},PRIVATE{i}\n" for i in range(700)),
            "sites.tsv": "site\tregion\n" + "".join(f"S{i}\tR{i}\n" for i in reversed(range(700))),
            "regions.csv": "region,code\n" + "".join(f"R{i},{1000+i:05d}\n" for i in range(700))}
        for name, body in files.items():
            (workspace / name).write_text(body, encoding="utf8")
        ready = dict(os="fixture", shell="fixture", home=str(profile), languages=[], online=False,
                     free_gb=100, admin=False, notes=[], blockers=[])
        ready["package managers"] = []
        reads, prompts = [], []

        async def scoped(name, arguments, active_workspace_path=None):
            self.assertEqual(name, "computer_read_file")
            self.assertIn(arguments["filepath"], files)
            reads.append(arguments["filepath"])
            return await tools.execute_tool(name, arguments, active_workspace_path=active_workspace_path)

        async def check(messages, **kwargs):
            prompts.append(str(messages))
            return {"content": '{"done":true,"proof":"verified"}'}

        for problem in ("", "team off", "duplicate", "over limit"):
            team.save(enabled=problem != "team off")
            if problem == "duplicate":
                (workspace / "regions.csv").write_text(files["regions.csv"] + "R317,99999\n")
            elif problem == "over limit":
                (workspace / "regions.csv").write_text(files["regions.csv"] + "A"*61000)
            reads.clear()
            prompts.clear()
            with (patch.object(settings, "fixed_inference", True), patch.object(settings, "inference_paused", False),
                  patch.object(researcher, "execute_tool", scoped), patch.object(worker, "readiness", AsyncMock(return_value=ready)),
                  patch.object(llm_service, "deliberate_stream", side_effect=AssertionError("unexpected synthesis")) as model,
                  patch.object(llm_service, "get_endpoint_info", return_value={"provider":"fireworks", "model":"fixture"}),
                  patch.object(llm_service, "chat_completion", check)):
                async with httpx.AsyncClient(transport=httpx.ASGITransport(app=main.app), base_url="http://127.0.0.1:8000") as client:
                    response = await client.post("/api/chat", json={"messages": [{"role":"user","content":query}],
                                                                   "active_workspace_path":str(workspace)})
            events = [json.loads(s[6:]) for s in response.text.splitlines() if s.startswith("data: ")]
            answer = "".join(e["content"] for e in events if e["type"] == "content").split(worker.MARK)[0].strip()
            self.assertCountEqual(reads, list(files))
            model.assert_not_called()
            self.assertNotIn("PRIVATE", response.text)
            self.assertFalse(any(e["type"] == "error" for e in events))
            if problem == "team off":
                self.assertFalse(any(e["type"] == "swarm_plan" for e in events))
            if problem in ("duplicate", "over limit"):
                self.assertTrue(answer)
                self.assertNotIn("01317", answer)
                self.assertEqual(prompts, [])
            else:
                self.assertEqual(answer, "01317")
                self.assertEqual(len(prompts), 1)
                self.assertIn("0317,S317,R317,01317", prompts[0])
                self.assertNotIn("PRIVATE", prompts[0])
                self.assertNotIn("R316", prompts[0])
                self.assertLess(len(prompts[0]), 1000)

    async def test_small_verifier_must_extract_the_exact_value(self):
        query = ("Have three workers read tickets.csv, leads.csv and contact.csv in parallel. "
                 "Give only the extension for ticket 14. Read only.")
        log = []
        for name, data in {"tickets.csv":"id,team\n14,Blue\n15,Red",
                           "leads.csv":"team,lead\nRed,Bob\nBlue,Ana",
                           "contact.csv":"lead,ext\nBob,237\nAna,009"}.items():
            log.append(dict(name="team_delegate", args={}, out="", failed=False))
            log.append(dict(name="computer_read_file", args={"filepath":name}, out=data,
                            failed=False, delegated_by=name))
        checks = AsyncMock(side_effect=[{"content":s} for s in ("9", "YES", "237", "009")])
        with patch.object(llm_service, "get_endpoint_info", return_value=dict(provider="underkeel", model="llama3.2:1b")), \
             patch.object(llm_service, "chat_completion", checks):
            wrong = await worker.done_check(query, log, "237")
            self.assertTrue(wrong["row_mismatch"])
            checks.assert_not_awaited()
            for _ in range(3):
                verdict = await worker.done_check(query, log, "009")
                self.assertTrue(verdict["row_mismatch"] and not verdict["done"])
            confirmed = await worker.done_check(query, log, "009")
            self.assertTrue(confirmed["done"])
            self.assertIn("ext=009", confirmed["proof"])
            prompt = checks.call_args.kwargs["messages"][0]["content"]
            self.assertIn("id=14", prompt)
            self.assertIn("value of ext?", prompt)
            self.assertNotIn("14", prompt.splitlines()[-1])
            self.assertEqual(prompt.count("009"), 1)
            self.assertNotIn("237", prompt)
            self.assertEqual(checks.call_args.kwargs["max_tokens"], 9)
            checks.side_effect = [{"content":"UNKNOWN"}, {"content":"9"}, {"content":"009"}]
            for expected in (False, False, True):
                retry = await worker.done_check(query, log, "009", retry_lookup=True)
                self.assertEqual(retry["done"], expected)
            second = checks.call_args.kwargs["messages"][0]["content"]
            self.assertNotEqual(prompt, second)
            self.assertIn("Field: ext", second)
            self.assertEqual(second.count("009"), 1)
            checks.side_effect = [{"content": s} for s in (
                '"009"', '"9"', '"009" extra', '" 009"', '["009"]', '{"value":"009"}', '"009')]
            for expected in (True, False, False, False, False, False, False):
                verdict = await worker.done_check(query, log, "009")
                self.assertEqual(verdict["done"], expected)

    async def test_uses_original_evidence_on_bad_answer_and_bad_check(self):
        workspace = profile / "lookup"
        workspace.mkdir(exist_ok=True)
        values = {"tickets.csv": "id,team\n14,Blue\n15,Red",
                  "leads.csv": "team,lead\nRed,Bob\nBlue,Ana",
                  "contact.csv": "lead,ext\nBob,237\nAna,501"}
        for name, value in values.items():
            (workspace / name).write_text(value)
        team.save(enabled=True, same_model_workers=True, max_parallel=2)
        run_mode.desktop_state(True)
        self.addCleanup(run_mode.desktop_state, False)
        ready = dict(os="fixture", shell="fixture", home=str(profile), languages=[], online=False,
                     free_gb=100, admin=False, notes=[], blockers=[])
        ready["package managers"] = []
        seen, prompts = [], []

        async def scoped(name, arguments, active_workspace_path=None):
            self.assertEqual(name, "computer_read_file")
            self.assertIn(arguments["filepath"], values)
            seen.append(arguments["filepath"])
            return await tools.execute_tool(name, arguments, active_workspace_path=active_workspace_path)

        async def model(messages, tools=None, **kwargs):
            self.assertIsNone(tools)
            prompts.append(messages[-1]["content"])
            yield dict(type="deliberation_complete", content="237" if len(prompts) == 1 else "501")

        checks = AsyncMock(side_effect=[
            {"content": "invalid verifier response"},
            {"content": '{"done":false,"missing":"Wrong team. Recheck ticket 14."}'},
            {"content": '{"done":true,"proof":"14,Blue,Ana,501"}'},
        ])
        query = ("Have three workers read tickets.csv, leads.csv and contact.csv in parallel. "
                 # An indirect request must still exercise model synthesis and correction.
                 "Which extension reaches the lead of ticket 14? Give only the extension. Read only.")
        with patch.object(settings, "fixed_inference", True), patch.object(settings, "inference_paused", False), \
             patch.object(researcher, "execute_tool", scoped), patch.object(worker, "readiness", AsyncMock(return_value=ready)), \
             patch.object(llm_service, "deliberate_stream", model), patch.object(llm_service, "chat_completion", checks):
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=main.app), base_url="http://127.0.0.1:8000") as client:
                response = await client.post("/api/chat", json={"messages": [{"role": "user", "content": query}],
                                                                 "active_workspace_path": str(workspace)})
        events = [json.loads(s[6:]) for s in response.text.splitlines() if s.startswith("data: ")]
        self.assertCountEqual(seen, list(values))
        self.assertEqual(len(prompts), 2)
        self.assertTrue(all("14,Blue,Ana,501" in p for p in prompts))
        self.assertIn("Wrong team", prompts[1])
        self.assertEqual([e["data"]["done"] for e in events if e.get("name") == "xod_self_check"
                          and e["type"] == "tool_result"], [False, True])
        answer = "".join(e["content"] for e in events if e["type"] == "content")
        self.assertEqual(answer.split(worker.MARK)[0].strip(), "501")

    async def test_wrong_row_is_hidden_even_on_final_retry(self):
        workspace = profile / "wrong-row"
        workspace.mkdir(exist_ok=True)
        (workspace / "cases.csv").write_text("case,type,state,desk\nA,urgent,open,1\nB,urgent,closed,2\nC,normal,open,3")
        (workspace / "agents.csv").write_text("desk,agent\n1,Bea\n2,Xi\n3,Kofi")
        team.save(enabled=True, same_model_workers=True, max_parallel=2)
        run_mode.desktop_state(True)
        self.addCleanup(run_mode.desktop_state, False)
        ready = dict(os="fixture", shell="fixture", home=str(profile), languages=[], online=False,
                     free_gb=100, admin=False, notes=[], blockers=[])
        ready["package managers"] = []

        async def bad_answer(**kwargs):
            yield dict(type="deliberation_complete", content="A, Xi")

        query = ("Have two workers read cases.csv and agents.csv in parallel. "
                 "Which urgent case is open? Give only the case ID and agent. Read only.")
        with (patch.object(settings, "fixed_inference", True), patch.object(settings, "inference_paused", False),
              patch.object(worker, "MAX_CHECKS", 1), patch.object(worker, "readiness", AsyncMock(return_value=ready)),
              patch.object(llm_service, "deliberate_stream", bad_answer),
              patch.object(llm_service, "chat_completion", AsyncMock(return_value={"content": '{"done":false}'}))):
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=main.app), base_url="http://127.0.0.1:8000") as client:
                response = await client.post("/api/chat", json={"messages": [{"role": "user", "content": query}],
                                                               "active_workspace_path": str(workspace)})
        events = [json.loads(s[6:]) for s in response.text.splitlines() if s.startswith("data: ")]
        answer = "".join(e["content"] for e in events if e["type"] == "content")
        self.assertIn("does not match the single source row", answer)
        self.assertNotIn("A, Xi", answer)
        self.assertNotIn("A, Bea", answer)

    async def test_persistent_lock_does_not_replay_batch_or_invent_answer(self):
        workspace = profile / "busy"
        workspace.mkdir(exist_ok=True)
        team.save(enabled=True, same_model_workers=True, max_parallel=2)
        run_mode.desktop_state(True)
        self.addCleanup(run_mode.desktop_state, False)
        ready = dict(os="fixture", shell="fixture", home=str(profile), languages=[], online=False,
                     free_gb=100, admin=False, notes=[], blockers=[])
        ready["package managers"] = []
        seen = []

        async def scoped(name, arguments, active_workspace_path=None):
            filename = arguments["filepath"]
            seen.append(filename)
            if filename == "west.txt":
                return {"success": False, "error": "busy", "transient_read": True}
            return {"success": True, "filepath": filename, "content": "123"}

        query = "Have two workers read east.txt and west.txt in parallel and tell me both values. Read only."
        with (patch.object(settings, "fixed_inference", True), patch.object(settings, "inference_paused", False),
              patch.object(researcher, "execute_tool", scoped), patch.object(worker, "readiness", AsyncMock(return_value=ready)),
              patch.object(llm_service, "deliberate_stream", side_effect=AssertionError("unexpected synthesis")) as model,
              patch.object(llm_service, "chat_completion", AsyncMock(return_value={"content": "{}"}))):
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=main.app), base_url="http://127.0.0.1:8000") as client:
                response = await client.post("/api/chat", json={"messages": [{"role": "user", "content": query}],
                                                               "active_workspace_path": str(workspace)})
        events = [json.loads(s[6:]) for s in response.text.splitlines() if s.startswith("data: ")]
        self.assertCountEqual(seen, ["east.txt"] + ["west.txt"] * 3)
        model.assert_not_called()
        answer = "".join(e["content"] for e in events if e["type"] == "content")
        self.assertIn("Could not read west.txt", answer)
        self.assertIn("Successfully read east.txt", answer)
        self.assertIn('"waiting": true', answer)

    async def test_model_write_is_reopened_before_model_can_claim_completion(self):
        await self._edited_output(False)

    async def test_model_write_locked_then_edited_does_not_replay(self):
        await self._edited_output(True)

    async def _edited_output(self, busy):
        workspace = profile / ("locked-transfer" if busy else "generic-transfer")
        workspace.mkdir(exist_ok=True)
        (workspace / "note.txt").write_text("blue")
        run_mode.desktop_state(True)
        self.addCleanup(run_mode.desktop_state, False)
        ready = dict(os="fixture", shell="fixture", home=str(profile), languages=[], online=False,
                     free_gb=100, admin=False, notes=[], blockers=[])
        ready["package managers"] = []
        seen, prompts = [], []

        async def scoped(name, arguments, active_workspace_path=None):
            seen.append((name, arguments["filepath"]))
            if busy and name == "computer_read_file" and arguments["filepath"] == "summary.md" and len(seen) == 3:
                (workspace / "summary.md").write_text("human edit")
                return {"success": False, "transient_read": True, "error": "sharing violation"}
            result = await tools.execute_tool(name, arguments, active_workspace_path=active_workspace_path)
            if not busy and name == "computer_write_file" and result.get("success"):
                (workspace / "summary.md").write_text("human edit")
            return result

        async def model(**kwargs):
            prompts.append(1)
            if len(prompts) == 1:
                calls = [{"type": "function", "id": "r", "function": {"name": "computer_read_file",
                          "arguments": json.dumps({"filepath": "note.txt"})}},
                         {"type": "function", "id": "w", "function": {"name": "computer_write_file",
                          "arguments": json.dumps({"filepath": "summary.md", "content": "BLUE"})}}]
                yield dict(type="deliberation_complete", content="", tool_calls=calls)
            else:
                yield dict(type="deliberation_complete", content="Success!")

        query = "Read note.txt in this folder and write summary.md in uppercase. Reopen it to verify."
        with (patch.object(settings, "fixed_inference", True), patch.object(settings, "inference_paused", False),
              patch.object(researcher, "execute_tool", scoped), patch.object(worker, "readiness", AsyncMock(return_value=ready)),
              patch.object(llm_service, "deliberate_stream", model),
              patch.object(llm_service, "chat_completion", AsyncMock(return_value={"content": '{"done":true}'}))):
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=main.app), base_url="http://127.0.0.1:8000") as client:
                response = await client.post("/api/chat", json={"messages": [{"role": "user", "content": query}],
                                                               "active_workspace_path": str(workspace)})
        events = [json.loads(s[6:]) for s in response.text.splitlines() if s.startswith("data: ")]
        answer = "".join(e["content"] for e in events if e["type"] == "content")
        self.assertIn("changed after writing", answer)
        self.assertNotIn("Success!", answer)
        self.assertEqual(len(prompts), 1)
        self.assertEqual(seen, [("computer_read_file", "note.txt"), ("computer_write_file", "summary.md")]
                         + [("computer_read_file", "summary.md")] * (2 if busy else 1))
        self.assertEqual((workspace / "summary.md").read_text(), "human edit")

    async def test_create_only_refuses_existing_workspace_file(self):
        workspace = profile / "no-overwrite"
        workspace.mkdir(exist_ok=True)
        (workspace / "existing.json").write_text("keep me")
        result = await tools.execute_tool("computer_write_file", {"filepath": "existing.json",
                                          "content": "replacement", "create_only": True},
                                          active_workspace_path=str(workspace))
        self.assertFalse(result["success"])
        self.assertEqual((workspace / "existing.json").read_text(), "keep me")

    async def test_selected_workspace_and_saved_response(self):
        workspace = profile / "project"
        workspace.mkdir(exist_ok=True)
        values = {"east.txt": "19412", "west.txt": "38932"}
        for name, value in values.items():
            (workspace / name).write_text(value)
        team.save(enabled=True, same_model_workers=True, max_parallel=2)
        run_mode.desktop_state(True)
        self.addCleanup(run_mode.desktop_state, False)
        ready = dict(os="fixture", shell="fixture", home=str(profile), languages=[], online=False,
                     free_gb=100, admin=False, notes=[], blockers=[])
        ready["package managers"] = []
        seen = []

        async def scoped(name, arguments, active_workspace_path=None):
            self.assertEqual(name, "computer_read_file")
            self.assertIn(arguments["filepath"], values)
            self.assertEqual(active_workspace_path, str(workspace))
            seen.append(arguments["filepath"])
            return await tools.execute_tool(name, arguments, active_workspace_path=active_workspace_path)

        async def fixture(messages, tools=None, **kwargs):
            self.assertIsNone(tools)
            text = messages[-1]["content"]
            if "Worker results:" in text:
                for v in values.values():
                    self.assertIn(v, text)
                answer = "east.txt 19412 and west.txt 38932"
            else:
                answer = json.loads(text.splitlines()[-1])
            yield dict(type="deliberation_complete", content=answer)

        query = "Have two workers read east.txt and west.txt in parallel and tell me both values. The files are in this folder. Read only."
        with patch.object(settings, "fixed_inference", True), patch.object(settings, "inference_paused", False), \
             patch.object(researcher, "execute_tool", scoped), patch.object(worker, "readiness", AsyncMock(return_value=ready)), \
             patch.object(worker, "done_check", AsyncMock(return_value={"done": True})), \
             patch.object(llm_service, "deliberate_stream", fixture), \
             patch.object(llm_service, "chat_completion", AsyncMock(return_value={"content": "{}"})):
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=main.app), base_url="http://127.0.0.1:8000") as client:
                response = await client.post("/api/chat", json={"messages": [{"role": "user", "content": query}],
                                                               "active_workspace_path": str(workspace)})
        response.raise_for_status()
        events = [json.loads(s[6:]) for s in response.text.splitlines() if s.startswith("data: ")]
        self.assertEqual([len(e["subagents"]) for e in events if e["type"] == "swarm_plan"], [2])
        self.assertCountEqual(seen, list(values))
        self.assertFalse(any(e["type"] == "error" for e in events))
        self.assertTrue(any(e["type"] == "done" for e in events))
        sid = next(e["session_id"] for e in events if e["type"] == "session_info")
        saved = storage.get_session_messages(sid)
        self.assertTrue(any(m["role"] == "assistant" and all(v in m["content"] for v in values.values()) for m in saved))


if __name__ == "__main__":
    unittest.main()
