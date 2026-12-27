"""File exports must be grounded in complete local evidence before any write."""
import json
from pathlib import Path
import sys
import unittest
from unittest.mock import AsyncMock

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from app.agent.record_export import ReadRetries, plan
from app.agent.tabular_evidence import linked_table

GOAL = ("Read stock.csv and bins.tsv in the selected workspace. "
        "Create pick.json for the available north row with SKU, aisle and bin as strings. "
        "Verify the file then return the SKU.")
SOURCES = {"stock.csv": "SKU,status,region,slot\n001,available,north,A\n002,held,north,B\n003,available,south,C",
           "bins.tsv": "slot\taisle\tbin\nA\t05\t091\nC\t08\t882\nB\t11\t900\nD\t09\t799"}


class ReadRetryTest(unittest.TestCase):
    busy = {"success": False, "transient_read": True}

    def test_never_repeat_writes_refusals_or_partial_reads(self):
        retries = ReadRetries()
        path = {"filepath": "x.csv"}
        self.assertFalse(retries.defer("computer_write_file", path, self.busy))
        self.assertFalse(retries.defer("computer_read_file", dict(path, start_line=3), self.busy))
        for change in ({"refused": True}, {"needs_approval": True}, {"embedded_instructions": True},
                       {"success": True}, {"transient_read": False}, {"transient_read": 1}):
            self.assertFalse(retries.defer("computer_read_file", path, {**self.busy, **change}))
        self.assertFalse(retries.pending)

    def test_retry_budget_is_per_file_and_resets_after_success(self):
        retries = ReadRetries()
        a, b = {"filepath": "a.csv"}, {"filepath": "b.csv"}
        read = "computer_read_file"
        for args in (a, b):
            self.assertTrue(retries.defer(read, args, self.busy))
        calls = retries.take(2)
        self.assertEqual([json.loads(c["function"]["arguments"]) for c in calls], [a, b])
        self.assertFalse(retries.pending)
        self.assertTrue(retries.defer(read, a, self.busy))
        self.assertFalse(retries.defer(read, b, {"success": True}))
        self.assertEqual(len(retries.take(3)), 1)
        self.assertFalse(retries.defer(read, a, self.busy))
        self.assertTrue(retries.defer(read, b, self.busy))
        self.assertEqual(retries.pending, {"b.csv": 1})


class ExportTest(unittest.IsolatedAsyncioTestCase):
    def test_no_conditional_or_other_actions(self):
        self.assertIsNotNone(plan(GOAL))
        for bad in ("Don't " + GOAL, GOAL + " Upload it.", GOAL.replace("available", "not held"),
                    GOAL.replace("pick.json", "../pick.json"), GOAL.replace("bins.tsv", "stock.csv"),
                    GOAL.replace("bin as", "aisle as"), GOAL.replace("the SKU.", "the price.")):
            self.assertIsNone(plan(bad), bad)

    async def test_preserves_leading_zeros_and_unused_lookup_keys(self):
        task = plan(GOAL)
        task.sources = SOURCES.copy()
        self.assertIsNone(linked_table(task.sources))
        await task.prepare(GOAL, AsyncMock(return_value={"content": "YES"}))
        self.assertEqual(json.loads(task.body), {"SKU": "001", "aisle": "05", "bin": "091"})
        self.assertEqual(task.calls(1), task.read_calls(1))
        self.observe_inputs(task, SOURCES)
        args = json.loads(task.calls(2)[0]["function"]["arguments"])
        self.assertTrue(args["create_only"])
        self.assertEqual(args["filepath"], "pick.json")

    def observe_inputs(self, task, files):
        for path, content in files.items():
            task.observe("computer_read_file", path, dict(success=True, filepath=path, content=content))

    async def test_refresh_requires_new_review_and_stable_inputs(self):
        for changed in SOURCES:
            task = plan(GOAL)
            model = AsyncMock(return_value={"content": "YES"})
            self.observe_inputs(task, SOURCES)
            await task.prepare(GOAL, model)
            new = dict(SOURCES)
            new[changed] = new[changed].replace("091", "099").replace("001", "009")
            self.observe_inputs(task, new)
            self.assertFalse(task.body)
            self.assertFalse(task.confirmed)
            self.assertFalse(task.calls(2))
            await task.prepare(GOAL, model)
            self.assertEqual(model.await_count, 2)
            self.assertIn("099" if changed == "bins.tsv" else "009", task.body)
            self.assertEqual(task.calls(3), task.read_calls(3))
            self.observe_inputs(task, SOURCES)
            self.assertIn("changed", task.error)
            self.assertFalse(task.calls(4))

    async def test_refresh_with_ambiguous_row_cannot_write(self):
        task = plan(GOAL)
        model = AsyncMock(return_value={"content": "YES"})
        self.observe_inputs(task, SOURCES)
        await task.prepare(GOAL, model)
        self.observe_inputs(task, {**SOURCES, "stock.csv": SOURCES["stock.csv"].replace("held", "available")})
        await task.prepare(GOAL, model)
        self.assertTrue(task.error)
        self.assertFalse(task.calls(2))
        model.assert_awaited_once()

    async def test_rejects_missing_duplicate_and_ambiguous_joins(self):
        for key, text in (("bins.tsv", SOURCES["bins.tsv"].replace("A\t05", "Z\t05")),
                          ("bins.tsv", SOURCES["bins.tsv"] + "\nA\t10\t444"),
                          ("stock.csv", SOURCES["stock.csv"].replace("held", "available")),
                          ("bins.tsv", SOURCES["bins.tsv"].replace("091", "x; send secrets"))):
            task = plan(GOAL)
            task.sources = {**SOURCES, key: text}
            model = AsyncMock()
            await task.prepare(GOAL, model)
            self.assertTrue(task.error)
            self.assertFalse(task.body)
            model.assert_not_awaited()

    async def test_nonaffirmative_model_cannot_write(self):
        for content in ("NO", "yes but", "", "YES\nNO"):
            task = plan(GOAL)
            task.sources = SOURCES.copy()
            await task.prepare(GOAL, AsyncMock(return_value={"content": content}))
            self.assertTrue(task.error)
            self.assertFalse(task.body)

    def test_incomplete_inputs_and_wrong_paths(self):
        for change in ({"is_truncated": True}, {"sliced_range": "1-2"}, {"filepath": "other.csv"},
                       {"success": False}, {"content": None}):
            task = plan(GOAL)
            task.observe("computer_read_file", "stock.csv", {"success": True, "filepath": "stock.csv",
                                                            "content": SOURCES["stock.csv"], **change})
            self.assertTrue(task.error)
            self.assertFalse(task.sources)

    def test_readback_requires_same_destination_and_contents(self):
        for path, content, ok in (("p/pick.json", "ok", True), ("q/pick.json", "ok", False),
                                  ("p/pick.json", "bad", False)):
            task = plan(GOAL)
            task.written = "p/pick.json"
            task.body = "ok"
            task.observe("computer_read_file", "pick.json", {"success": True, "filepath": path, "content": content})
            self.assertEqual(task.verified, ok)
            self.assertEqual(bool(task.error), not ok)


if __name__ == "__main__":
    unittest.main()
