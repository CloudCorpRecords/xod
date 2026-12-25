"""Real worker database, admission and cancellation, scripted inference only."""
import asyncio
import json
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
os.environ.update(XOD_DATA_DIR=tempfile.mkdtemp(prefix="fleet-test-"), XOD_NO_UPDATE_CHECK="1",
                  XOD_SPEECH="off", PYTHON_KEYRING_BACKEND="tests.support.filekeyring.FileKeyring")
from app.services import orchestrator as O, workers as W, team

LIST = "Fleet:\n- Read alpha.txt\n- Inspect beta.txt"
JOBS = [{"task": "Read alpha.txt"}, {"task": "Inspect beta.txt"}]


class Fleet(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.active = self.peak = 0
        self.calls = []

        async def agent(brief, wid):
            self.calls.append(wid)
            self.active += 1
            self.peak = max(self.peak, self.active)
            try:
                await asyncio.sleep(30 if "slow" in brief else .12)
                yield {"type": "tool_result", "name": "computer_read_file",
                       "data": {"success": True, "content": "sample-42"}}
                yield {"type": "content", "content": "Confirmed: sample-42"}
            finally:
                self.active -= 1

        for p in [patch.object(W, "agent", agent), patch.object(W, "synthesize", AsyncMock(return_value="summary"))]:
            p.start()
            self.addCleanup(p.stop)

    def test_file_routing(self):
        for job in [r"Read C:\Folder\File.txt", "Inspect /tmp/note.md", "Use computer_read_file on x"]:
            self.assertTrue(W._local_read(job))
        for job in ["Research Venus", "Read https://example.org/page", "Review A/B testing"]:
            self.assertFalse(W._local_read(job))

    async def test_scoped_read(self):
        from app.services.task_queue import task_queue
        from app.agent import tools
        path = r"C:\Data\alpha.txt"
        self.assertIsNone(W._single_source(f"Read {path} and /tmp/two.txt"))
        self.assertIsNone(W._single_source("Read /tmp/../other.txt"))
        self.assertIsNone(W._single_source("Read /tmp/folder/*.py"))
        brief = W.render_brief(f"Read {path} (read-only)", "report", [], [], "read_only")
        records = [{"parent_id": "c"}, {"role": "coordinator", "parent_id": "p"}]
        with patch.object(W, "get", side_effect=records), \
                patch.object(task_queue, "get", return_value={"request": f"Read {path}."}), \
                patch.object(tools, "execute_tool", AsyncMock(return_value={"success": True, "content": "17"})) as call, \
                patch.object(W, "_answer_file", AsyncMock(return_value="17")):
            events = [e async for e in W._default_agent(brief, "w")]
            call.assert_awaited_once_with("computer_read_file", {"filepath": path})
            self.assertEqual(events[-1]["content"], "17")

    async def test_file_answer(self):
        from app.services.llm import llm_service
        path = str(Path(os.environ["XOD_DATA_DIR"]) / "sample file.txt")
        with patch.object(llm_service, "chat_completion", AsyncMock(side_effect=[
                {"content": '{"answer":"17 tickets","missing":"individual IDs"}'},
                {"content": '{"answer":"","missing":"count"}'}])):
            report = await W._answer_file("Read it", path, {"content": "17 tickets"})
            self.assertIn("17 tickets", report)
            self.assertIn("individual IDs", report)
            self.assertIsNotNone(W._SOURCE_RE.search(report))
            with self.assertRaises(ValueError):
                await W._answer_file("Read it", path, {"content": ""})

    def test_routes(self):
        for s in [LIST, "deploy a fleet to research options", "Use three agents", "check A and B in parallel"]:
            self.assertTrue(O.requests_fleet(s))
        for s in ["Tell me about fleets", "What is a fleet?", "Don't launch a fleet", "Read a file"]:
            self.assertFalse(O.requests_fleet(s))

    def test_report_is_combined_only_for_read_only_answers(self):
        jobs = {"text": "Read two files", "parallel": ["Read A", "Read B"]}
        req = "Deploy a fleet of two read-only workers. Report the total."
        result = O._combine_read_only_report(req, [jobs, "Report the combined total"])
        self.assertEqual(len(result), 1)
        self.assertIn("combined total", result[0]["text"])
        for final in ["Write report.txt", "Report and email the results", "Report after a web search",
                      "Report in a spreadsheet", "Verify the numbers", "Report and save a copy"]:
            self.assertEqual(O._combine_read_only_report(req, [jobs, final]), [jobs, final])

    async def test_fast_path(self):
        with patch.object(O, "_ask_model", AsyncMock()) as m:
            self.assertEqual((await O.default_planner(LIST))[0]["parallel"], [s["task"] for s in JOBS])
            m.assert_not_awaited()
        for s in [LIST + "\n- Send a message", LIST + "\nThen write summary", "Fleet:\n- Read a"]:
            self.assertFalse(O._listed_fleet(s))

    async def test_repair(self):
        with patch.object(O, "_ask_model", AsyncMock(side_effect=['["Use agents"]',
                json.dumps({"steps": [{"parallel": JOBS + [None, JOBS[1]]}, "Write summary"]})])) as m:
            steps = await O.default_planner("Deploy a fleet to compare files")
            self.assertEqual(len(steps[0]["parallel"]), 2)
            self.assertEqual(steps[1], "Write summary")
            self.assertEqual(m.await_count, 2)

    async def test_budget(self):
        with patch.object(O, "_ask_model", AsyncMock(return_value='["Read it"]')) as m:
            await O.default_planner("Read it")
            self.assertEqual(m.await_count, 1)
            await O.default_planner("Use a fleet to read it")
            self.assertEqual(m.await_count, 3)

    async def test_limit(self):
        team.save(max_parallel=3, same_model_workers=True)
        self.assertTrue(await team.team_on())
        start = time.monotonic()
        result = await W.coordinate("p", "read", [{"task": f"Read {i}.txt"} for i in range(8)])
        print("8 workers, peak", self.peak, "elapsed", round(time.monotonic()-start, 3))
        self.assertEqual(result["outcome"], "done", result)
        self.assertEqual(self.peak, 3)
        self.assertEqual(len(self.calls), 8)

    async def test_deadline(self):
        r = await W.coordinate("p", "read", JOBS + [{"task": "Read slow.txt"}], timeout=.6)
        self.assertEqual(r["outcome"], "partial", r)
        self.assertIn("timed out", r["failures"][0]["why"])
        self.assertEqual(self.active, 0)
        self.assertTrue(all(w["state"] != "running" for w in W.list_workers(r["coordinator"])))

    async def test_summary(self):
        for value in ["", RuntimeError("offline")]:
            W.synthesize.side_effect = [value]
            r = await W.coordinate("p", "read", JOBS)
            self.assertEqual(r["outcome"], "partial")
            self.assertEqual(W.render_result(r).count("sample-42"), 2)

    async def test_stop_summary(self):
        entered = asyncio.Event()

        async def hang(*args):
            entered.set()
            await asyncio.sleep(30)

        W.synthesize.side_effect = hang
        task = asyncio.create_task(W.coordinate("cancel", "read", JOBS))
        await asyncio.wait_for(entered.wait(), 5)
        task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await task
        self.assertEqual(W.list_workers("cancel")[0]["state"], "interrupted")


if __name__ == "__main__":
    unittest.main(verbosity=2)
