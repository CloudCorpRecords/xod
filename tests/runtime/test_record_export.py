"""File exports must be grounded in complete local evidence before any write."""
import json
from pathlib import Path
import sys
import unittest
from unittest.mock import AsyncMock

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from app.agent.record_export import plan
from app.agent.tabular_evidence import linked_table

GOAL = ("Read stock.csv and bins.tsv in the selected workspace. "
        "Create pick.json for the available north row with SKU, aisle and bin as strings. "
        "Verify the file then return the SKU.")
SOURCES = {"stock.csv": "SKU,status,region,slot\n001,available,north,A\n002,held,north,B\n003,available,south,C",
           "bins.tsv": "slot\taisle\tbin\nA\t05\t091\nC\t08\t882\nB\t11\t900\nD\t09\t799"}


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
        args = json.loads(task.calls(1)[0]["function"]["arguments"])
        self.assertTrue(args["create_only"])
        self.assertEqual(args["filepath"], "pick.json")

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
