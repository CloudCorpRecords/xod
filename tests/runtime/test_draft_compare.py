"""Draft provenance, exact ledger totals and scope."""
import hashlib
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import AsyncMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
tmp = tempfile.TemporaryDirectory()
os.environ.update(XOD_DATA_DIR=tmp.name, HOME=tmp.name, XOD_NO_UPDATE_CHECK="1",
                  PYTHON_KEYRING_BACKEND="keyring.backends.null.Keyring")
from app.agent import draft_compare as reply
from app.services import activity, storage

storage.init_db()
QUERY = "Can you check that against payments.tsv?"
DRAFT = "Reference code,Net total\n001,0.30\n"
LEDGER = "reference_code\tnet_total\n001\t0.10\n001\t0.20\n1\t5.00\n"


class Draft(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.sid = storage.create_session()["id"]
        self.addCleanup(activity.origin.reset, activity.origin.set("chat:" + self.sid))
        first = storage.add_message(self.sid, "user", "Save as answers.csv")["id"]
        self.folder = Path(tempfile.mkdtemp(dir=tmp.name)).resolve()
        path = self.folder / "answers.csv"
        path.write_bytes(DRAFT.encode())
        digest = hashlib.sha256(DRAFT.encode()).hexdigest()
        self.op = dict(turn=first, exclusive=True, verified_path=str(path), path=str(path),
                       workspace=str(self.folder), verified_sha256=digest)
        latest = patch.object(reply.write_recovery, "latest", return_value=self.op)
        latest.start()
        self.addCleanup(latest.stop)
        events = [dict(type="tool_result", id=cid, name=f"computer_{name}_file",
                       data=dict(filepath=str(path), sha256=digest, success=True))
                  for cid, name in [("draft_write", "write"), ("draft_read_1", "read")]]
        storage.add_message(self.sid, "assistant", "Done", tool_events=events)
        current = storage.add_message(self.sid, "user", QUERY)["id"]
        self.addCleanup(activity.chat_turn.reset, activity.chat_turn.set(current))

    async def test_receipt(self):
        task, notice = await reply.resolve(QUERY, self.folder)
        self.assertFalse(notice)
        self.assertEqual(task["comparison_reply"].inputs, ["answers.csv", "payments.tsv"])
        for text in ("Don't check that against payments.tsv", "Does that match ../ledger.csv?",
                     "Does it match ledger.csv? Delete the export."):
            self.assertEqual(await reply.resolve(text, self.folder), (None, None))

    async def test_scope(self):
        with patch.object(reply.time, "time", return_value=9999999999):
            self.assertTrue((await reply.resolve(QUERY, self.folder))[1])
        self.assertTrue((await reply.resolve(QUERY, self.folder.parent))[1])
        for k, v in [("turn", "other"), ("exclusive", False), ("verified_sha256", "1"*64)]:
            with patch.dict(self.op, {k:v}):
                self.assertTrue((await reply.resolve(QUERY, self.folder))[1])
        storage.add_message(self.sid, "assistant", "Intervening reply")
        self.assertTrue((await reply.resolve(QUERY, self.folder))[1])

    async def compare(self, draft=DRAFT, ledger=LEDGER, review="YES", breakdown=False):
        task = reply.DraftComparison(["answers.csv", "payments.tsv"], "", [], "", [])
        task.breakdown = breakdown
        task.digest = hashlib.sha256(draft.encode()).hexdigest()
        task.sources.update(zip(task.inputs, (draft, ledger)))
        check = AsyncMock(return_value={"content":review})
        await task.prepare(QUERY, check)
        if check.called:
            self.assertNotIn("001", str(check.call_args))
        return task, check

    async def test_breakdown_request(self):
        for suffix in ("? Show me the math.", " and break it down", ", please show the calculation"):
            query = "Does that match payments.tsv" + suffix
            with patch.object(reply, "_receipt", return_value=("answers.csv", "a"*64)):
                plan, notice = await reply.resolve(query, self.folder)
                self.assertFalse(notice)
                self.assertTrue(plan["comparison_reply"].breakdown)
        self.assertEqual(await reply.resolve(QUERY + " Show the math and pay it.", self.folder), (None, None))

    async def test_math_filters_keys_and_preserves_negative_amounts(self):
        task, check = await self.compare(ledger=LEDGER + "001\t-0.01\n", breakdown=True)
        self.assertIn("0.10 + 0.20 - 0.01 = 0.29", task.body)
        self.assertNotIn("5.00", task.body)
        self.assertNotIn("0.29", str(check.call_args))
        task, _ = await self.compare(ledger=LEDGER.replace("0.10", "-0.20"), breakdown=True)
        self.assertIn("-0.20 + 0.20 = 0.00", task.body)

    async def test_many_entries_are_summarized_without_rounding(self):
        task, _ = await self.compare(ledger=LEDGER + "001\t-0.01\n"*701, breakdown=True)
        self.assertIn("703 matching entries", task.body)
        self.assertIn("0.30 - 7.01 = -6.71", task.body)
        self.assertLess(len(task.body), 500)

    async def test_split_and_credit(self):
        task, _ = await self.compare()
        self.assertIn("Match.", task.body)
        self.assertIn("lines 2, 3", task.body)
        task, _ = await self.compare(ledger=LEDGER+"001\t0.02\n001\t-0.01\n")
        self.assertIn("Draft minus ledger is -0.01", task.body)

    async def test_zero_and_missing(self):
        for ledger, expected in [(LEDGER.replace("001", "1"), "No matching"),
                                 (LEDGER+"001\t-0.30\n", "Match.")]:
            task, _ = await self.compare(DRAFT.replace("0.30", "0"), ledger)
            self.assertIn(expected, task.body)

    async def test_currency(self):
        typed = "ID,Currency,amount\nX,USD,5\n"
        task, _ = await self.compare(typed, "ID\tcurrency\tamount\nX\tEUR\t7\nX\tUSD\t5\n")
        self.assertIn("Match.", task.body)
        task, check = await self.compare(typed, "ID\tamount\nX\t5\n")
        check.assert_not_called()
        self.assertIn("currency", task.error)

    async def test_invalid_inputs(self):
        for draft, ledger in [(DRAFT+"001,1\n", LEDGER), (DRAFT, LEDGER+"001\t0.005\n"),
                              ("id,amount,total\nX,2,2\n", "id\tamount\ttotal\nX\t2\t2\n"),
                              (DRAFT, LEDGER.replace("net_total", "net_total\tNet Total"))]:
            task, check = await self.compare(draft, ledger)
            check.assert_not_called()
            self.assertTrue(task.error)

    async def test_changed_during_review(self):
        task, _ = await self.compare()
        for name, content in zip(task.inputs, (DRAFT, LEDGER + "001\t9.99\n")):
            task.observe("computer_read_file", name, {"success": True, "filepath": str(self.folder/name),
                                                    "content": content})
        self.assertFalse(task.verified)
        self.assertIn("changed during review", task.error)

    async def test_negative_review(self):
        task, _ = await self.compare(review="NO")
        self.assertTrue(task.error)
        self.assertFalse(task.body)


if __name__ == "__main__":
    unittest.main()
