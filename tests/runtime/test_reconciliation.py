"""Check arithmetic, request scope, byte integrity and failure behavior."""
import csv
import hashlib
import io
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import AsyncMock

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from app.agent.record_export import plan
from app.agent.tabular_evidence import joint_read

QUERY = "Compare amount totals by id across a.csv and b.tsv. Save the differences to gaps.csv."
A = "id,amount\n001,0.10\n001,0.20\nx,-0.01\nY,0\n"
B = "AMOUNT\tID\n0.30\t001\n-0.02\tx\n-2.75\ty\n"


class Reconcile(unittest.IsolatedAsyncioTestCase):
    def test_requests(self):
        for q in (QUERY, "Please reconcile a.csv with b.tsv by ID. Sum amount per ID then save mismatches to gaps.csv.",
                  "Can you compare a.csv and b.tsv by id, compare amount totals and write differences to gaps.csv?"):
            task = plan(q)
            self.assertEqual(task.inputs, ["a.csv", "b.tsv"])
            self.assertEqual(task.output, "gaps.csv")
        for q in ("Don't " + QUERY, QUERY + " Then email it.", QUERY.replace("a.csv", "../a.csv"),
                  QUERY.replace("amount totals", "unit prices"), QUERY.replace("Save", "If approved, save")):
            self.assertIsNone(plan(q), q)

    def test_collisions(self):
        for bad in (QUERY.replace("gaps.csv", "A.csv"), QUERY.replace("b.tsv", "A.csv"),
                    QUERY.replace("amount totals", "id totals"), QUERY.replace("a.csv", "-a.csv")):
            self.assertTrue(plan(bad).error)

    async def make(self, a=A, b=B, verdict="YES"):
        task = plan(QUERY)
        task.sources = dict(zip(task.inputs, [a, b]))
        check = AsyncMock(return_value={"content":verdict})
        await task.prepare(QUERY, check)
        return task, check

    async def test_totals(self):
        task, check = await self.make("\ufeff" + A)
        self.assertNotIn("0.30", str(check.call_args))
        self.assertEqual(list(csv.reader(io.StringIO(task.body)))[1:], [
            ["Y", "0.00", "", "0.00", "left_only"],
            ["x", "-0.01", "-0.02", "0.01", "changed"],
            ["y", "", "-2.75", "2.75", "right_only"]])
        self.assertIn("3 discrepancies", task.summary(task.body))

    async def test_exact_large(self):
        task, _ = await self.make("id,amount\n001,999999999999999.99\n001,0.01", "id\tamount\n001\t0.01")
        self.assertIn("001,1000000000000000.00,0.01,999999999999999.99,changed", task.body)

    async def test_all_match(self):
        task, _ = await self.make("id,amount\n001,0.30", "id\tamount\n001\t0.2\n001\t0.10")
        self.assertIn("0 discrepancies", task.summary(task.body))
        self.assertEqual(len(task.body.splitlines()), 1)

    async def test_bad_data_before_review(self):
        for bad in ("id,amount\n001,1e2", "id,amount\nx,1.234", "id,amount\n001,+9", "id,amount\n,2",
                    "id,amount\n=1,5", "id,amount\n001,2,extra", "id,amount,ID\n001,2,3",
                    'id,amount\n"oops,1', "id\nA", "id,amount\n001,\ufffd", "x" * 60001):
            task, check = await self.make(bad)
            self.assertTrue(task.error, bad[:40])
            self.assertEqual(task.body, "")
            check.assert_not_awaited()

    async def test_size_limit(self):
        task, check = await self.make("id,amount\n" + "".join(f"{i},2\n" for i in range(4000)))
        self.assertIn("limit", task.error)
        check.assert_not_awaited()

    async def test_rejected(self):
        for answer in ("", "NO", "YES but no", "UNKNOWN"):
            task, _ = await self.make(verdict=answer)
            self.assertFalse(task.body)
            self.assertFalse(task.calls(1))

    async def test_integrity(self):
        with tempfile.TemporaryDirectory() as root:
            task = plan(QUERY)
            async def execute(name, args):
                self.assertEqual(joint_read.get(), "a.csv")
                return dict(success=True, filepath=str(Path(root).resolve()/"a.csv"), content=A,
                            sha256=hashlib.sha256(B.encode()).hexdigest())
            scoped = task.bind(execute, root)
            res = await scoped("computer_read_file", {"filepath":"a.csv"})
            self.assertFalse(res["success"])
            self.assertIsNone(joint_read.get())
            self.assertFalse(task.reads)


if __name__ == "__main__":
    unittest.main()
