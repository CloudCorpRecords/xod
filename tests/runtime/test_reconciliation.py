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
from app.agent.reconciliation import question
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

    def test_question_routes(self):
        from app.agent import worker
        for q in ("Do the totals in a.csv and b.tsv match?",
                  "Compare a.csv with b.tsv and show me the differences.",
                  "Can you check a.csv against b.tsv? Which orders don't match?"):
            self.assertEqual(question(q).inputs, ["a.csv", "b.tsv"])
            self.assertEqual(worker.route(q, [])["kind"], "computer")
            self.assertIsNone(plan(q))
        for q in ("Don't " + q, q + " Then email them.", q.replace("a.csv", "../a.csv"), QUERY):
            self.assertIsNone(question(q))
        self.assertTrue(question("Do totals in a.csv and A.csv match?").error)

    async def test_question_scope_and_review(self):
        q = "Do totals in a.csv and b.tsv match?"
        task = question(q)
        execute = AsyncMock()
        with tempfile.TemporaryDirectory() as root:
            read = task.bind(execute, root)
            for name, path in (("computer_write_file", "a.csv"), ("computer_read_file", "c.csv")):
                self.assertFalse((await read(name, {"filepath":path}))["success"])
            execute.assert_not_awaited()
        task.sources = {"a.csv": A, "b.tsv": B}
        check = AsyncMock(return_value={"content":"YES"})
        await task.prepare(q, check)
        self.assertNotIn("001", str(check.await_args))
        self.assertFalse(task.verified)
        for path, content in task.sources.items():
            task.observe("computer_read_file", path, dict(success=True, filepath=path, content=content))
        self.assertTrue(task.verified)
        self.assertFalse(task.calls(2))
        answer = task.summary(task.body)
        self.assertIn("3 discrepancies", answer)
        self.assertNotIn("001", answer)
        self.assertIn("-0.01 vs -0.02 (difference 0.01)", answer)

    async def test_question_ambiguous(self):
        q = "Do totals in a.csv and b.tsv match?"
        for headers in ("id,order_id,amount", "id,total,amount", "id,price", "sku,sku,amount", "id,amount,currency"):
            task = question(q)
            task.sources = {"a.csv": headers, "b.tsv": headers.removesuffix(",currency").replace(",", "\t")}
            check = AsyncMock()
            await task.prepare(q, check)
            check.assert_not_awaited()
            self.assertTrue(task.error)
            self.assertFalse(task.calls(2))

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

    async def test_multi_column_totals(self):
        for q in (QUERY.replace("by id", "by id, region and currency"),
                  "Reconcile a.csv with b.tsv by id, region, and currency. Sum amount per group then save differences to gaps.csv."):
            task = plan(q)
            self.assertEqual(task.fields, ["id", "region", "currency", "amount"])
            task.sources = {"a.csv": "id,region,currency,amount\nA_B,C,USD,1\nA,B_C,USD,2\nA,B_C,USD,-0.1",
                            "b.tsv": "Currency\tID\tamount\tRegion\nUSD\tA_B\t1.90\tC\nUSD\tA\t1\tB_C"}
            review = AsyncMock(return_value={"content": "YES"})
            await task.prepare(q, review)
            self.assertNotIn("A_B", str(review.call_args))
            self.assertEqual(list(csv.reader(io.StringIO(task.body))), [
                ["id", "region", "currency", "a.csv", "b.tsv", "difference", "status"],
                ["A", "B_C", "USD", "1.90", "1.00", "0.90", "changed"],
                ["A_B", "C", "USD", "1.00", "1.90", "-0.90", "changed"]])
            self.assertIn("2 discrepancies by id, region, currency", task.summary(task.body))

    async def test_bad_dimensions(self):
        for keys in ("id and ID", "id and amount", "id and difference", "id and status"):
            self.assertTrue(plan(QUERY.replace("by id", "by " + keys)).error)
        self.assertIsNone(plan(QUERY.replace("by id", "by id, a, b, c and d")))
        q = QUERY.replace("by id", "by id and region")
        for data in (A, "id,amount,region\nx,2,\n", "id,amount,region\nx,2,=cmd\n"):
            task = plan(q)
            task.sources = {"a.csv": data, "b.tsv": B}
            review = AsyncMock()
            await task.prepare(q, review)
            review.assert_not_awaited()
            self.assertFalse(task.body)
            self.assertTrue(task.error)

    def test_worker_receipts(self):
        def receipt(path):
            return dict(success=True, verification="complete_read", evidence=[
                dict(tool="computer_read_file", ok=True, args={"filepath": path})])
        a, b = receipt("a.csv"), receipt("b.tsv")
        for results in ([], [a], [a,a], [b,a], [a, dict(b, needs_approval=True)],
                        [a, dict(b, success=False)], [a, dict(b, verification="worker_report")]):
            task = plan(QUERY)
            task.reads = {"a.csv": {}, "b.tsv": {}}
            task.collect(results)
            self.assertTrue(task.error)
            self.assertFalse(task.sources)
            self.assertFalse(task.calls(1))

    async def test_totals(self):
        task, check = await self.make("\ufeff" + A)
        self.assertNotIn("0.30", str(check.call_args))
        self.assertEqual(list(csv.reader(io.StringIO(task.body)))[1:], [
            ["Y", "0.00", "", "0.00", "left_only"],
            ["x", "-0.01", "-0.02", "0.01", "changed"],
            ["y", "", "-2.75", "2.75", "right_only"]])
        self.assertIn("3 discrepancies", task.summary(task.body))

    async def test_explanation_edges(self):
        task, _ = await self.make()
        self.assertIn("line 4 (-0.01)", task.explain(("x",), task.body))
        self.assertIn("b.tsv has no matching rows", task.explain(("Y",), task.body))
        self.assertIn("a.csv has no matching rows", task.explain(("y",), task.body))
        self.assertIn("No discrepancy", task.explain(("001",), task.body))
        with self.assertRaises(ValueError):
            task.explain(("x",), task.body.replace("0.01,changed", "0.10,changed"))
        with self.assertRaises(ValueError):
            task.explain(("x",), task.body.replace("difference", "unexpected"))

    async def test_explanation_limit_and_multiline_rows(self):
        task, _ = await self.make('id,amount,note\nX,0.01,"abc\ndef"\n' + 'X,0.01,ok\n'*15, "id\tamount\nX\t0.15")
        trace = task.explain(("X",), task.body)
        self.assertIn("line 2 (0.01), line 4 (0.01)", trace)
        self.assertIn("4 more rows", trace)
        self.assertIn("totals 0.16", trace)
        self.assertNotIn("abc", trace)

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
