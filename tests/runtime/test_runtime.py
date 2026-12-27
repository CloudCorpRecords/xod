"""Isolated lifecycle regressions. No live models, credentials or desktop actions."""
import asyncio
import json
import os
import sys
import tempfile
import time
import subprocess
import threading
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
TMP = tempfile.TemporaryDirectory(prefix="xod-lifecycle-")
os.environ.update(XOD_DATA_DIR=TMP.name, HOME=TMP.name, XOD_SPEECH="off",
                  PYTHON_KEYRING_BACKEND="tests.support.filekeyring.FileKeyring")
from app.services import team, runtime_limits, run_mode


class Runtime(unittest.IsolatedAsyncioTestCase):
    def test_named_lookup_requires_a_unique_key_and_column(self):
        from app.agent.tabular_evidence import linked_table, projection_gap
        files = {"assets.csv":"id,site\n007,A\n008,B", "sites.tsv":"site\tpostal_code\nB\t001\nA\t003"}
        goal = "Read assets.csv and sites.tsv. Return only the postal code for asset 007. Read only."
        table = linked_table(files)
        candidate, receipts = [], []
        self.assertTrue(projection_gap(table, goal, "001", candidate=candidate))
        self.assertEqual(candidate, ["003"])
        self.assertFalse(projection_gap(table, goal, "003", receipts=receipts))
        self.assertEqual(len(receipts), 1)
        for edited in (goal.replace("for asset", "for account"), goal.replace("assets.csv", "other.csv"),
                       goal.replace("007", "7"), goal.replace("007", "007 or 008"),
                       goal.replace("007", "007 unless unavailable"), goal + " Exclude A."):
            other = []
            projection_gap(table, edited, "", candidate=other)
            self.assertEqual(other, [])
        for data in ("id,site\n007,A\n007,B", "id,site,postal-code\n007,A,012\n008,B,091"):
            other = []
            projection_gap(linked_table({**files, "assets.csv":data}), goal, "", candidate=other)
            self.assertEqual(other, [])

    async def test_rejects_mixed_rows_before_model_check(self):
        from app.agent import worker
        goal = ("Have three workers read cases.csv, agents.csv and numbers.csv in parallel. "
                "Which urgent case is open? Give only the case ID, agent and phone. Read only.")
        from app.agent.tabular_evidence import select_candidate
        table = {"rows": 2, "csv": "case,type,state,agent,phone\nA,urgent,open,Bea,003\nB,urgent,closed,Xi,002"}
        lines = "B,Xi,002\nA,Bea,003"
        self.assertEqual(select_candidate(table, goal, lines), "A,Bea,003")
        from app.agent.tabular_evidence import projection_gap
        candidate = []
        projection_gap(table, goal, "", candidate=candidate)
        self.assertEqual(candidate, ["A", "Bea", "003"])
        candidate.clear()
        projection_gap(table, goal.replace("is open", "is not open"), "", candidate=candidate)
        self.assertFalse(candidate)
        headed = "Based on the data, here are the results:\n\nCase ID, Agent, Phone\n" + lines
        self.assertEqual(select_candidate(table, goal, headed), "A,Bea,003")
        for bad in (headed.replace("Case ID", "Wrong ID"), headed.replace("B,Xi", "Xi,B"),
                    headed.replace("B,Xi", "B,Bea"), "Unverified results:\n" + lines):
            self.assertEqual(select_candidate(table, goal, bad), bad)
        for ambiguous in (goal.replace("is open", "is not open"), goal.replace("is open", "is assigned")):
            self.assertEqual(select_candidate(table, ambiguous, lines), lines)
        prose = "Check these values\nA,Bea,003"
        self.assertEqual(select_candidate(table, goal, prose), prose)
        log = []
        for path, text in (("cases.csv", "case,type,state,desk\nA,urgent,open,1\nB,urgent,closed,2\nC,normal,open,3"),
                           ("agents.csv", "desk,agent\n1,Bea\n2,Xi\n3,Kofi"),
                           ("numbers.csv", "agent,phone\nKofi,001\nXi,002\nBea,003")):
            log.extend([dict(name="team_delegate", failed=False, out="claim"),
                        dict(name="computer_read_file", args={"filepath": path}, out=text, failed=False)])
        checker = AsyncMock(return_value={"content": '{"done":true,"proof":"matches"}'})
        with patch.object(worker.llm_service, "chat_completion", checker):
            for answer in ("A, Bea, -003", "a, Bea, 003", "A, Bea, -", "A, Bea, 001", "B, Xi, 002", "A, Bea, 003. B, Xi, 002"):
                self.assertFalse((await worker.done_check(goal, log, answer))["done"])
            checker.assert_not_awaited()
            self.assertTrue((await worker.done_check(goal, log, "A, Bea, 003"))["done"])
            checker.assert_awaited_once()
            checker.return_value = {"content": '{"done":true}'}
            verified = await worker.done_check(goal, log, "A, Bea, 003")
            self.assertTrue(verified["done"])
            self.assertIn("state=open", verified["proof"])
            self.assertIn("phone=003", verified["proof"])
            with patch.object(worker.llm_service, "get_endpoint_info", return_value={"provider": "underkeel", "model": "llama3.2:1b"}):
                for response in ("YES.", "NO", "yes but wrong", "", "unverified"):
                    checker.return_value = {"content": response}
                    result = await worker.done_check(goal, log, "A, Bea, 003")
                    self.assertEqual(result["done"], response == "YES.")
                    self.assertEqual(checker.await_args.kwargs["max_tokens"], 4)
                    if result["done"]:
                        self.assertIn("phone=003", result["proof"])
            self.assertFalse((await worker.done_check(goal, log, "A, Bea, -003"))["done"])
            checker.return_value = {"content": '{"done":false}'}
            self.assertFalse((await worker.done_check(goal, log, "A, Bea, 003"))["done"])

    async def test_busy_cpu_waits_for_one_request_and_cancels_cleanly(self):
        from app.services import llm
        info = {"provider": "underkeel", "base_url": "http://127.0.0.1:11435/v1"}
        status = {"engine": "underkeel", "execution_path": "cpu", "busy": True}
        self.assertGreater(llm._client_timeout(info).read, llm.LLM_TIMEOUT.read)
        self.assertIs(llm._client_timeout({"provider": "fireworks"}), llm.LLM_TIMEOUT)
        release = asyncio.Event()
        async def probe(*args, **kwargs):
            release.set()
            return status
        with patch.object(llm.llm_service, "_underkeel_status_json", AsyncMock(side_effect=probe)) as check:
            self.assertTrue(await llm._wait_underkeel(release.wait(), info, 0.01, ceiling=1))
            check.assert_awaited_once_with("http://127.0.0.1:11435", force=True)
        with patch.object(llm.llm_service, "_underkeel_status_json", AsyncMock(return_value=status)):
            job = asyncio.create_task(asyncio.sleep(5))
            with self.assertRaises(llm.UnderkeelBusyTimeout):
                await llm._wait_underkeel(job, info, .01, ceiling=.20)
            self.assertTrue(job.cancelled())
            job = asyncio.create_task(asyncio.sleep(5))
            watch = asyncio.create_task(llm._wait_underkeel(job, info, 2))
            await asyncio.sleep(0)
            watch.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await watch
            self.assertTrue(job.cancelled())

    async def test_no_timeout_extension_for_idle_or_mismatched_engine(self):
        from app.services import llm
        info = {"provider": "underkeel", "base_url": "http://127.0.0.1:11435/v1"}
        for state in (None, {"engine": "other", "busy": True, "execution_path": "cpu"},
                      {"engine": "underkeel", "busy": False, "execution_path": "cpu"},
                      {"engine": "underkeel", "busy": True, "execution_path": "keel"}):
            with patch.object(llm.llm_service, "_underkeel_status_json", AsyncMock(return_value=state)):
                with self.assertRaises(llm.httpx.ReadTimeout):
                    await llm._wait_underkeel(asyncio.sleep(5), info, .01)

    def test_lookup_rejects_ambiguous_and_incomplete_joins(self):
        from app.agent.tabular_evidence import linked_table
        first = {"left.csv": "key,amount\nA,4\nB,8"}
        for other in ("key,person\nA,Joe\nA,Jane", "id,person\nA,Joe\nB,Jane",
                      "key,person\nA,Joe", "key,person\nA,Joe\nB,Jane\nC,Ann",
                      "key,person\nA,Joe\nB", "key,key\nA,A\nB,B", 'key,person\nA,"Joe\nB,Jane'):
            with self.subTest(other=other):
                self.assertIsNone(linked_table({**first, "right.csv": other}))
        table = linked_table({**first, "people.tsv": "key\tperson\nB\tJane\nA\tJoe"})
        self.assertEqual(table["csv"], "key,amount,person\nA,4,Joe\nB,8,Jane\n")
        self.assertEqual(table["lookups"], [("people.tsv", "key")])

    def test_handoff_requires_readback_after_latest_write(self):
        from app.agent import worker
        goal = "I need a handoff. Read queue.csv and leads.csv in this folder. Write next.json with the owner. Reopen next.json."
        self.assertTrue(worker._folder_transfer(goal))
        for extra in (" Then run the tests.", " Search online for details.", " Send the result by email.",
                      " Commit the change.", " Use Python.", " Move it to ../archive."):
            self.assertFalse(worker._folder_transfer(goal + extra))
        self.assertEqual(worker.route(goal, [])["kind"], "computer")
        self.assertIsNone(worker.route("How do I read queue.csv and write next.json?", []))
        def read(path):
            return dict(name="computer_read_file", args={"filepath": path})
        write = dict(name="computer_write_file", args={"filepath": "next.json"})
        log = [read("queue.csv"), read("leads.csv"), read("next.json"), write]
        def check():
            return worker._completion_gate(goal, log, "Ready", {"done": True, "proof": "saved"}, "computer")
        self.assertFalse(check()["done"])
        log.append(dict(read("next.json"), failed=True))
        self.assertFalse(check()["done"])
        log.append(read("next.json"))
        self.assertTrue(check()["done"])
        log.append(write)
        self.assertFalse(check()["done"])

    async def test_no_completion_from_last_tool_or_empty_proof(self):
        from app.agent import worker
        log = [dict(name="computer_read_file", args={"filepath": "a.txt"}, out="value", failed=False)]
        for text in ("maybe", "{}", '{"done":true}', '{"done":true,"proof":" "}', '{"done":1,"proof":"ok"}'):
            with self.subTest(reply=text), patch.object(worker.llm_service, "chat_completion",
                                                       AsyncMock(return_value={"content": text})):
                check = await worker.done_check("Review a.txt", log, "All done.")
                self.assertFalse(check["done"])
                self.assertTrue(check["checker_error"])

    def test_completion_requires_distinct_actual_targets(self):
        from app.agent import worker
        goal = "Read east/items.csv and west/items.csv then write report.md"
        claim = {"done": True, "proof": "I read both"}
        log = [dict(name="computer_read_file", args={"filepath": "east/items.csv"},
                    out="mentions west/items.csv and report.md", failed=False)]
        def check():
            return worker._completion_gate(goal, log, "Read west/items.csv", claim, "computer")
        self.assertFalse(check()["done"])
        self.assertIn("west/items.csv", check()["missing"])
        self.assertIn("report.md", check()["missing"])
        log.append(dict(name="computer_read_file", args={"filepath": "west/items.csv"}, out="beta", failed=False))
        log.append(dict(name="computer_write_file", args={"filepath": "old-report.md"}, out="report.md", failed=False))
        self.assertFalse(check()["done"])
        log.append(dict(name="computer_write_file", args={"filepath": "report.md"}, failed=True))
        self.assertFalse(check()["done"])
        log[-1]["failed"] = False
        self.assertTrue(check()["done"])
        self.assertFalse(worker._completion_gate(goal, log, "Work remains incomplete", claim, "computer")["done"])

    def test_requested_values_exclude_verifier_notes(self):
        from app.agent import worker
        verdict = {"done": True, "proof": "Rejected a different record"}
        text = worker._final_text("A17", verdict, "Give only the ID", "", "")
        self.assertEqual(text.split(worker.MARK)[0].strip(), "A17")

    async def test_file_check_uses_reads_and_rejects_invalid_verdict(self):
        from app.agent import worker
        from app.services.llm import llm_service
        goal = "Have two workers read a.txt and b.txt. Read only."
        log = []
        for path, text in (("a.txt", "alpha"), ("b.txt", "beta")):
            log.extend([dict(name="team_delegate", failed=False, out="unverified claim"),
                        dict(name="computer_read_file", args={"filepath": path}, out=text, failed=False)])
        prompt = worker._read_check(goal, log, "response")
        self.assertIn("alpha", prompt)
        self.assertIn("beta", prompt)
        self.assertNotIn("unverified claim", prompt)
        with patch.object(llm_service, "chat_completion", AsyncMock(return_value={"content": "maybe"})):
            self.assertFalse((await worker.done_check(goal, log, "response"))["done"])
        log[-1]["failed"] = True
        self.assertIsNone(worker._read_check(goal, log, "response"))

    def test_read_plan_requires_a_clear_list(self):
        from app.agent.worker import _explicit_read_plan
        names = {"a.md", "b.md"}
        text = "Please use two workers to check b.md and a.md. Read only."
        plan = _explicit_read_plan(text, names)
        self.assertEqual([json.loads(c["function"]["arguments"])["task"].split()[1]
                          for c in plan], ["b.md.", "a.md."])
        for ambiguous in (text.replace("two", "three"), text.replace("Read only.", ""),
                          text + " Wait for permission.", text.replace("check", "skip"),
                          text.replace("b.md", "other/b.md")):
            self.assertFalse(_explicit_read_plan(ambiguous, names))

    async def test_relative_file_operations_use_the_chat_workspace(self):
        from app.agent import tools
        folders = [Path(TMP.name) / name for name in ("project-a", "project-b")]
        for folder in folders:
            folder.mkdir(exist_ok=True)
            written = await tools.execute_tool("computer_write_file", {
                "filepath": "sample.txt", "content": "original"}, active_workspace_path=str(folder))
            self.assertTrue(written.get("success"), written)
            self.assertEqual((folder / "sample.txt").read_text(), "original")
            edited = await tools.execute_tool("computer_edit_file", {
                "filepath": "sample.txt", "target_content": "original", "replacement_content": folder.name},
                active_workspace_path=str(folder))
            self.assertTrue(edited.get("success"), edited)
        cwd = Path.cwd()
        results = await asyncio.gather(*(tools.execute_tool(
            "computer_read_file", {"filepath": "sample.txt"}, active_workspace_path=str(folder))
            for folder in folders))
        self.assertEqual([r.get("content") for r in results], [p.name for p in folders])
        self.assertEqual(Path.cwd(), cwd)

    def test_parallel_requests_are_explicit(self):
        from app.agent.worker import _parallel_request
        for text in ("Have two workers check these files", "Please deploy a fleet", "Use your team"):
            self.assertTrue(_parallel_request(text))
        for text in ("Don't use workers", "How do I use workers?", "Read this by yourself", "No agents"):
            self.assertFalse(_parallel_request(text))

    def test_chat_routes_explicit_delegation(self):
        from app.agent import worker
        for text in ("Can you have two workers check north.txt and south.txt in parallel?",
                     "Have two workers compare the release notes in a.md and b.md.",
                     "Use two workers to summarize the logs.", "Deploy a fleet to inspect my repo",
                     "Please ask your team to look at the documents"):
            self.assertEqual(worker.route(text, [{"role": "user", "content": text}])["kind"], "computer")
        for text in ("I have two workers on shift.", "Can I use two workers?", "Use the team settings page",
                     "Explain how to use agents.", "The document says use two workers", "Don't deploy a fleet"):
            self.assertFalse(worker._parallel_request(text))
            self.assertIsNone(worker.route(text, []))

    async def test_named_sources_keep_separate_readbacks(self):
        from app.services.llm import llm_service
        files = {"north.txt": "first", "south.txt": "second"}
        async def read(name, args):
            self.assertEqual(name, "computer_read_file")
            path = args["filepath"]
            return {"success": True, "filepath": path, "content": files[path]}
        async def answer(**kwargs):
            self.assertIsNone(kwargs["tools"])
            text = kwargs["messages"][-1]["content"]
            yield {"type": "deliberation_complete", "content": json.loads(text.splitlines()[-1])}
        route = {"model": "fixture", "provider": "underkeel", "where": "this computer"}
        with patch.object(team, "tiers", AsyncMock(return_value={"standard": route})), \
             patch.object(team, "endpoint", return_value=None), \
             patch.object(llm_service, "deliberate_stream", answer):
            jobs = [{"task": f"Read {name}. Report the value."} for name in files]
            events = [e async for e in team.delegate_many(jobs, read)]
            self.assertEqual([r["summary"] for r in events[-1]["results"]], list(files.values()))
        for conditional in ("Read note.txt. Only after approval.", "Read note.txt. Get line 3.", "Read ../note.txt."):
            self.assertIsNone(team._direct_read(conditional))

    def test_only_matching_recovery_preserves_read_evidence(self):
        from app.agent.worker import _read_evidence
        goal = "Have two workers read east.txt and west.txt in parallel. Read only."
        delegate = {"name": "team_delegate"}
        east = dict(name="computer_read_file", args={"filepath": "east.txt"}, out="123", delegated_by="sub1")
        west = dict(name="computer_read_file", args={"filepath": "west.txt"}, out="456", delegated_by="sub2")
        failure = dict(west, failed=True, recovered_read=True, out="busy")
        log = [delegate, east, delegate, failure, west]
        self.assertEqual(_read_evidence(goal, log, "456"), [("east.txt", "123"), ("west.txt", "456")])
        for bad in (dict(failure, recovered_read=False), dict(failure, delegated_by="sub1"),
                    dict(failure, args=east["args"])):
            self.assertIsNone(_read_evidence(goal, log[:3] + [bad, west], "456"))
        self.assertIsNone(_read_evidence(goal, log[:3] + [west, failure], "456"))

    async def test_file_retries_are_bounded_and_respect_approval(self):
        job = {"task": "Read north.txt. Return the file for joint analysis."}
        route = {"model": "fixture", "provider": "underkeel", "where": "this computer"}
        busy = {"success": False, "error": "busy", "transient_read": True}
        ok = {"success": True, "filepath": "north.txt", "content": "42"}
        denied = {"success": False, "error": "access denied"}
        for responses, success, approval in (
            ([busy, busy, ok], True, False), ([busy] * 3, False, False),
            ([denied], False, False), ([dict(busy, refused=True)], False, False),
            ([busy, dict(busy, needs_approval=True)], False, True),
        ):
            read = AsyncMock(side_effect=responses)
            with patch.object(team, "tiers", AsyncMock(return_value={"standard": route})), patch.object(
                    team, "endpoint", return_value=None):
                events = [e async for e in team.delegate_many([job], read)]
            result = events[-1]["results"][0]
            self.assertEqual(read.await_count, len(responses))
            self.assertEqual(result["success"], success)
            self.assertEqual(result["needs_approval"], approval)
            self.assertEqual(result["verification"] == "complete_read", success)
            self.assertEqual([e["ok"] for e in result["evidence"]], [r["success"] for r in responses])
            ids = [e["id"] for e in events if e["type"] == "subagent_tool_call"]
            self.assertEqual(len(set(ids)), len(responses))
            self.assertEqual(ids, [e["id"] for e in events if e["type"] == "subagent_tool_result"])

    async def test_closing_during_read_backoff_cancels_retry(self):
        job = {"task": "Read north.txt. Return the file for joint analysis."}
        read = AsyncMock(return_value={"success": False, "transient_read": True, "error": "busy"})
        route = {"model": "fixture", "provider": "underkeel", "where": "this computer"}
        with patch.object(team, "tiers", AsyncMock(return_value={"standard": route})), patch.object(
                team, "endpoint", return_value=None):
            batch = team.delegate_many([job], read)
            async for event in batch:
                if "Retrying" in event.get("message", ""):
                    await batch.aclose()
                    break
            else:
                self.fail("No retry status")
        self.assertEqual(read.await_count, 1)

    def test_only_complete_single_sources_finish_lookup(self):
        data = {"success": True, "filepath": "north.txt", "content": "record"}
        self.assertEqual(team._complete_source("Read north.txt", data), "record")
        for task in ("Read north.txt and south.txt", "Read south.txt", "Read both files including north.txt"):
            self.assertIsNone(team._complete_source(task, data))
        for change in ({"content": "x" * 6001}, {"sliced_range": "1-2"}, {"is_truncated": True}, {"success": False}):
            self.assertIsNone(team._complete_source("Read north.txt", {**data, **change}))

    async def test_cloud_lookup_recovers_missing_ids_and_rejects_bad_arguments(self):
        from app.services.llm import llm_service
        async def model(**kwargs):
            if len(kwargs["messages"]) == 2:
                self.assertEqual([t["function"]["name"] for t in kwargs["tools"]], ["computer_read_file"])
                yield {"type": "deliberation_complete", "tool_calls": [
                    {"function": {"name": "computer_read_file", "arguments": "[]"}},
                    {"function": {"name": "computer_read_file", "arguments": {"path": "north.txt"}}}]}
                return
            msgs = kwargs["messages"]
            ids = [c["id"] for c in msgs[2]["tool_calls"]]
            self.assertEqual(len(set(ids)), 2)
            self.assertEqual(ids, [m["tool_call_id"] for m in msgs if m["role"] == "tool"])
            yield {"type": "deliberation_complete", "content": "verified"}
        route = {"model": "fixture", "provider": "fireworks", "where": "online"}
        execute = AsyncMock(return_value={"success": True, "content": "verified"})
        with patch.object(team, "tiers", AsyncMock(return_value={"standard": route})), \
             patch.object(team, "endpoint", return_value=None), \
             patch.object(llm_service, "deliberate_stream", model):
            r = await team.run_subagent("fixture", "Read north.txt", "standard", execute, lambda e: None)
        self.assertTrue(r["success"])
        execute.assert_awaited_once()
        self.assertEqual(execute.await_args.args[1]["filepath"], "north.txt")

    async def test_local_read_needs_real_evidence(self):
        from app.services.llm import llm_service
        calls = []
        async def model(**kwargs):
            calls.append({d["function"]["name"] for d in kwargs["tools"]})
            yield {"type": "deliberation_complete", "content": "guessed"}
        route = {"model": "fixture", "provider": "underkeel", "where": "this computer"}
        with patch.object(team, "tiers", AsyncMock(return_value={"standard": route})), \
             patch.object(team, "endpoint", return_value=None), \
             patch.object(llm_service, "deliberate_stream", model):
            r = await team.run_subagent("fixture", "Read /tmp/a.txt", "standard", None, lambda e: None)
        self.assertFalse(r["success"])
        self.assertNotIn("guessed", r["summary"])
        self.assertEqual(len(calls), 2)
        self.assertIn("computer_read_file", calls[0])
        self.assertNotIn("computer_write_file", calls[0])
        self.assertFalse(team._file_lookup("Read /tmp/a.txt and write /tmp/b.txt"))
        self.assertFalse(team._file_lookup("Read https://example.org/index.html"))

    async def test_batch_discovers_once_then_refreshes_for_next_batch(self):
        from app.services.llm import llm_service
        async def model(**kwargs):
            yield {"type": "deliberation_complete", "content": "fixture"}
        route = {"model": "fixture", "provider": "local", "where": "this computer"}
        with patch.object(team, "tiers", AsyncMock(return_value={"standard": route})) as scan, \
             patch.object(team, "endpoint", return_value=None), \
             patch.object(llm_service, "deliberate_stream", model):
            for count in (1, 2):
                events = [e async for e in team.delegate_many([{"task": "fixture"}] * 3, None)]
                self.assertEqual(scan.await_count, count)
                self.assertEqual([r["success"] for r in events[-1]["results"]], [True] * 3)
                self.assertIsNone(team._batch_tiers.get())

    async def test_queued_worker_respects_selection_change(self):
        from app.config import settings
        async def change(*args):
            settings.llm_model = "other"
            return {"agent": args[0], "success": True}
        with patch.object(settings, "llm_model", "initial"), \
             patch.object(team, "load", return_value={"max_parallel": 1}), \
             patch.object(team, "tiers", AsyncMock(return_value={})), \
             patch.object(team, "run_subagent", AsyncMock(side_effect=change)) as run:
            events = [e async for e in team.delegate_many([{"task": "fixture"}] * 2, None)]
            run.assert_awaited_once()
            self.assertIn("changed", events[-1]["results"][1]["error"])

    async def test_underkeel_catalog_fallback_stays_local(self):
        from app.config import settings
        with patch.object(settings, "fixed_inference", False), \
             patch.object(settings, "llm_provider", "underkeel"), \
             patch.object(team, "brains", AsyncMock(return_value=[])):
            self.assertTrue(team._local((await team.tiers())["standard"]))

    async def test_leaf_cannot_deadlock_by_delegating_again(self):
        from app.services import workers
        token = workers.envelope.set("read_only")
        try:
            self.assertFalse(await team.team_on())
            with self.assertRaises(PermissionError):
                await anext(team.delegate_many([{"task": "nested"}], None))
        finally:
            workers.envelope.reset(token)

    async def test_mixed_inference_capacity_and_cancellation(self):
        counts = {"local": 0, "remote": 0}
        peaks = dict(counts)
        async def call(kind):
            info = {"provider": "ollama" if kind == "local" else "openai"}
            async with runtime_limits.inference(info):
                counts[kind] += 1
                peaks[kind] = max(peaks[kind], counts[kind])
                try:
                    await asyncio.sleep(.02)
                finally:
                    counts[kind] -= 1
        with patch.object(team, "load", return_value={"max_parallel": 2}):
            await asyncio.gather(*(call(k) for k in ["local"] * 4 + ["remote"] * 4))
        self.assertEqual(peaks, {"local": 1, "remote": 2})
        entered = asyncio.Event()
        async def held():
            async with runtime_limits.slot("test", 1):
                entered.set()
                await asyncio.sleep(60)
        task = asyncio.create_task(held())
        await entered.wait()
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        async with asyncio.timeout(1):
            async with runtime_limits.slot("test", 1):
                pass

    async def test_team_close_cleans_workers_and_getter(self):
        active = []
        async def worker(label, *args):
            active.append(label)
            try:
                await asyncio.sleep(60)
            finally:
                active.remove(label)
        before = set(asyncio.all_tasks())
        with patch.object(team, "tiers", AsyncMock(return_value={})), \
             patch.object(team, "run_subagent", worker):
            stream = team.delegate_many([{"task": "read"}] * 3, None)
            await anext(stream)
            await anext(stream)
            await asyncio.sleep(.01)
            self.assertTrue(active)
            await stream.aclose()
        self.assertEqual(active, [])
        self.assertFalse([t for t in asyncio.all_tasks() - before if not t.done()])

    async def test_worker_and_team_share_slots(self):
        from app.services import workers
        active = peak = 0
        async def fake_agent(*args):
            nonlocal active, peak
            active += 1
            peak = max(peak, active)
            try:
                await asyncio.sleep(.04)
                yield {"type": "content", "content": "source verified"}
            finally:
                active -= 1
        async def sub(label, *args):
            async for _ in fake_agent():
                pass
            return {"success": True, "agent": label}
        async def batch():
            async for _ in team.delegate_many([{"task": "read"}] * 3, None):
                pass
        with patch.object(team, "load", return_value={"max_parallel": 2}), \
             patch.object(team, "tiers", AsyncMock(return_value={})), \
             patch.object(team, "run_subagent", sub), \
             patch.object(workers, "agent", fake_agent), patch.object(workers, "_save"):
            await asyncio.gather(batch(), *(workers._turn(str(i), "brief", {"content": [], "evidence": [], "failures": []})
                                           for i in range(3)))
        self.assertEqual(peak, 2)

    async def test_shrink_preserves_constraints_and_pending_effects(self):
        from app.agent import worker
        original = {"role": "user", "content": "Keep the source unchanged. Use the exact recipient."}
        tool = {"role": "tool", "content": json.dumps({"stdout": "x" * 10000, "needs_approval": True,
                    "approval_id": "pending", "outcome": "UNKNOWN", "path": "/fixture/source", "stderr": "z" * 10000})}
        conversation = [original.copy(), tool] + [{"role": "tool", "content": "{}"}] * 20
        worker._shrink(conversation, force_local=True)
        shrunk = json.loads(tool["content"])
        self.assertEqual(conversation[0], original)
        self.assertTrue(shrunk["needs_approval"])
        self.assertEqual(shrunk["outcome"], "UNKNOWN")
        self.assertEqual(shrunk["approval_id"], "pending")
        self.assertEqual(shrunk["path"], "/fixture/source")
        self.assertLess(len(tool["content"]), 2000)

    async def test_crew_atomic_save_preserves_previous_checkpoint(self):
        from app.services import crew
        previous = '[{"id":"old"}]'
        crew.CREW_FILE.write_text(previous)
        with patch.object(crew, "_jobs", {}), patch.object(Path, "replace", side_effect=OSError("disk full")):
            with self.assertRaises(OSError):
                crew._save()
        self.assertEqual(crew.CREW_FILE.read_text(), previous)
        self.assertEqual(list(Path(TMP.name).glob(".crew.json.*.tmp")), [])
        crew.CREW_FILE.unlink()

    async def test_long_crew_job_is_not_pruned_on_restart(self):
        from app.services import crew
        jobs = {"old": {"id": "old", "started": 0, "status": "waiting", "session_id": "session",
                        "approvals": {"pending": {"state": "waiting"}}, "questions": {}}}
        jobs.update({str(i): {"id": str(i), "started": i + 1, "status": "done"} for i in range(70)})
        with patch.object(crew, "_jobs", jobs):
            crew._save()
        with patch.object(crew, "_jobs", {}), patch.object(crew, "_by_session", {}):
            crew._load()
            self.assertEqual(crew._jobs["old"]["status"], "interrupted")
            self.assertEqual(crew._jobs["old"]["approvals"]["pending"]["state"], "waiting")
            self.assertEqual(crew._by_session["session"], "old")
        crew.CREW_FILE.unlink()

    async def test_crew_concurrent_start_reserves_before_await(self):
        from app.services import crew, agent_clis
        def prepare(*args):
            time.sleep(.02)
            return None
        with patch.object(crew, "_jobs", {}), patch.object(crew, "_load"), \
             patch.object(crew, "_save"), patch.object(agent_clis, "which", return_value="fake"), \
             patch.object(agent_clis, "_folder", return_value=TMP.name), \
             patch.object(crew.worktrees, "create", prepare), \
             patch.object(crew, "_launch", side_effect=lambda jid, co: co.close()):
            results = await asyncio.gather(*(crew.start("fixture", agent="claude") for _ in range(6)), return_exceptions=True)
            self.assertEqual(sum(isinstance(r, crew.CrewError) for r in results), 2)
            self.assertEqual(len(crew._jobs), 4)

    async def test_crew_stop_cancels_startup(self):
        from app.services import crew
        j = {"id": "fixture", "status": "starting", "agent": "muse", "approvals": {}, "questions": {},
             "steps": [], "started": time.time()}
        with patch.object(crew, "_jobs", {"fixture": j}), patch.object(crew, "_save"), patch.object(crew, "_emit"):
            startup = asyncio.create_task(asyncio.sleep(60))
            crew._starts["fixture"] = startup
            result = await crew.stop("fixture")
            self.assertTrue(startup.cancelled())
            self.assertEqual(result["status"], "stopped")
            crew._starts.clear()

    async def test_stop_during_worktree_creation_waits_and_removes_after_restart(self):
        from app.services import crew, agent_clis, worktrees
        with tempfile.TemporaryDirectory(dir=TMP.name) as folder:
            repo = Path(folder) / "repo"
            subprocess.run(["git", "init", "-q", str(repo)], check=True)
            (repo / "seed.txt").write_text("unchanged")
            subprocess.run(["git", "-C", str(repo), "add", "."], check=True)
            subprocess.run(["git", "-C", str(repo), "-c", "user.name=Fixture", "-c",
                            "user.email=fixture@example.invalid", "commit", "-qm", "fixture"], check=True)
            entered, finish = threading.Event(), threading.Event()
            created = []
            original_create = worktrees.create
            def slow_create(*args):
                entered.set()
                if not finish.wait(5):
                    raise RuntimeError("fixture timed out")
                wt = original_create(*args)
                created.append(wt)
                return wt
            with patch.object(crew, "_jobs", {}), patch.object(crew, "_by_session", {}), \
                 patch.object(worktrees, "ROOT", Path(folder) / "copies"), \
                 patch.object(worktrees, "create", slow_create), \
                 patch.object(agent_clis, "which", return_value="fake"), \
                 patch.object(agent_clis, "_folder", return_value=str(repo)), \
                 patch.object(crew, "_launch") as launch:
                crew.CREW_FILE.unlink(missing_ok=True)
                starting = asyncio.create_task(crew.start("fixture", agent="claude"))
                self.assertTrue(await asyncio.to_thread(entered.wait, 2))
                jid = next(iter(crew._jobs))
                stopping = asyncio.create_task(crew.stop(jid))
                await asyncio.sleep(.02)
                self.assertFalse(stopping.done())
                self.assertEqual(crew._jobs[jid]["status"], "starting")
                finish.set()
                result = await asyncio.wait_for(stopping, 5)
                with self.assertRaises(crew.CrewError):
                    await starting
                launch.assert_not_called()
                self.assertEqual(result["status"], "stopped")
                wt = created[0]
                self.assertFalse(Path(wt["path"]).exists())
                self.assertFalse(worktrees._out(["rev-parse", "--verify", "--quiet",
                                                 f"refs/heads/{wt['branch']}"], str(repo)))
                self.assertNotIn(wt["path"], worktrees._out(["worktree", "list", "--porcelain"], str(repo)))
                crew._jobs.clear()
                crew._load()
                saved = crew.job(jid)
                self.assertEqual(saved["status"], "stopped")
                self.assertEqual(saved["worktree"]["closed"], "discarded")
                self.assertFalse(Path(saved["worktree"]["path"]).exists())
                self.assertEqual((repo / "seed.txt").read_text(), "unchanged")
                crew.CREW_FILE.unlink()

    async def test_legacy_workspace_is_never_discarded_as_new(self):
        from app.services import crew, worktrees
        with patch.object(worktrees, "remove") as remove:
            await crew._discard_unstarted_workspace({"id": "legacy", "worktree": {"path": "existing"}})
            remove.assert_not_called()

    async def test_lightweight_keeps_relay_and_supervision(self):
        with patch.object(run_mode, "lightweight_active", return_value=True):
            self.assertFalse(run_mode.skip("muse_app"))
            self.assertFalse(run_mode.skip("partner_watchdog"))
            self.assertTrue(run_mode.skip("autoconnect"))

    async def test_team_approval_stops_further_tools(self):
        from app.services.llm import llm_service
        async def model(**kwargs):
            yield {"type": "deliberation_complete", "tool_calls": [
                {"id": str(i), "function": {"name": "computer_read_file", "arguments": '{"path":"/fixture"}'}}
                for i in range(2)]}
        execute = AsyncMock(return_value={"needs_approval": True, "message": "Fixture approval", "approval_id": "pending"})
        events = []
        with patch.object(team, "tiers", AsyncMock(return_value={"standard": {"model": "fixture", "provider": "local",
                                                                           "where": "this computer"}})), \
             patch.object(team, "endpoint", return_value=None), \
             patch.object(llm_service, "deliberate_stream", model):
            result = await team.run_subagent("fixture", "Read a file", "standard", execute, events.append)
        self.assertEqual(execute.await_count, 1)
        self.assertFalse(result["success"])
        self.assertEqual(result["approval"]["approval_id"], "pending")
        self.assertEqual(events[-1]["status"], "waiting")


unittest.main()
