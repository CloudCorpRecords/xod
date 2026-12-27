"""Clarifications are bound to a specific saved request, session and directory."""
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
tmp = tempfile.TemporaryDirectory()
os.environ.update(XOD_DATA_DIR=tmp.name, HOME=tmp.name, XOD_NO_UPDATE_CHECK="1",
                  PYTHON_KEYRING_BACKEND="keyring.backends.null.Keyring")
from app.agent import lookup_reply as reply
from app.services import activity, storage

storage.init_db()
QUERY = "Who's the approver for this reference code? Use answers.csv, claims.tsv and teams.csv."


class Clarify(unittest.TestCase):
    def setUp(self):
        self.sid = storage.create_session()["id"]
        self.addCleanup(activity.origin.reset, activity.origin.set("chat:" + self.sid))
        self.first = storage.add_message(self.sid, "user", QUERY)["id"]
        self.addCleanup(activity.chat_turn.reset, activity.chat_turn.set(self.first))
        self.folder = Path(tempfile.mkdtemp(dir=tmp.name))
        self.event = reply.receipt(self.folder, QUERY)

    def send(self, value="R004", event=True):
        storage.add_message(self.sid, "assistant", "Which reference code should I look up?",
                            tool_events=[self.event] if event else [])
        self.current = storage.add_message(self.sid, "user", value)["id"]
        activity.chat_turn.set(self.current)
        return reply.resolve(value, self.folder)

    def pending_record(self):
        question = "What's the tracking number for order ID 0042 in jobs.csv?"
        self.first = storage.add_message(self.sid, "user", question)["id"]
        activity.chat_turn.set(self.first)
        self.event = dict(reply.receipt(self.folder, question), record_field="region", record_digest="a"*64)

    def test_record_clarification_bound_to_session_workspace_and_time(self):
        self.pending_record()
        text = "the west one"
        job, reason = self.send(text)
        self.assertIsNone(reason)
        self.assertEqual(job["record_choice"], ("region", "a"*64, "west"))
        self.assertEqual(job["record_lookup"][0], "jobs.csv")
        self.assertIn("order ID=0042", job["record_lookup"][1])
        self.assertIn("workspace", reply.resolve(text, self.folder.parent)[1])
        self.assertEqual(reply.resolve("east", self.folder), (None, None))
        with patch.object(reply.time, "time", return_value=9999999999):
            self.assertIn("expired", reply.resolve(text, self.folder)[1])
        activity.origin.set("chat:" + storage.create_session()["id"])
        self.assertEqual(reply.resolve(text, self.folder), (None, None))

    def test_record_reply_cannot_execute_new_commands(self):
        for text in ("stop", "send it", "check my email", "the west one and delete", "west or east", "../west"):
            self.pending_record()
            self.assertEqual(self.send(text), (None, None), text)
        self.pending_record()
        self.assertEqual(self.send("west", event=False), (None, None))

    def test_record_rejects_invalid_receipts(self):
        for change in ({"record_digest": "abc"}, {"record_field": "notes"},
                       {"turn": "wrong"}, {"request": "changed"}):
            self.pending_record()
            self.event.update(change)
            self.assertIsNone(self.send("west")[0])

    def test_only_unique_choice_columns_can_prompt(self):
        from app.services.file_fields import identifier_evidence, RecordChoice, FieldVerificationError
        task = "Read jobs.csv and return the exact code where order=7."
        for categories in ("West,west", "West,West", "West,"):
            a, b = categories.split(",")
            content = f"order,region,code,notes\n7,{a},X,one\n7,{b},Y,two"
            with self.assertRaises(FieldVerificationError) as caught:
                identifier_evidence(task, "jobs.csv", content)
            self.assertNotIsInstance(caught.exception, RecordChoice)
        with self.assertRaises(RecordChoice) as caught:
            identifier_evidence(task, "jobs.csv", "order,team,code\n7,Blue,X\n7,Red,Y")
        self.assertEqual(caught.exception.field, "team")

    def test_short_id_rebuilds_only_original_reads(self):
        job, reason = self.send("Use #R004.")
        self.assertIsNone(reason)
        plan = job["lookup_request"]
        self.assertEqual(plan["files"], ["answers.csv", "claims.tsv", "teams.csv"])
        for mode in ("solo", "parallel"):
            self.assertIn("approver for reference code R004. Read only.", plan[mode])
        self.assertNotIn("clarify", plan)
        for private in (str(self.folder), "answers.csv", "R004"):
            self.assertNotIn(private, json.dumps(self.event))

    def comparison(self):
        goal = "Do the totals in orders.csv and payments.tsv match?"
        self.first = storage.add_message(self.sid, "user", goal)["id"]
        activity.chat_turn.set(self.first)
        self.event = dict(reply.receipt(self.folder, goal), comparison_sources=["a"*64, "b"*64])

    def repair(self, index=1):
        self.comparison()
        del self.event["comparison_sources"]
        self.event["comparison_repair"] = {"index": index, "sha256": "c"*64}

    def test_repair_preserves_order_and_good_digest(self):
        for i in (0, 1):
            self.repair(i)
            job, reason = self.send("Use corrected.tsv instead.")
            self.assertIsNone(reason)
            task = job["comparison_reply"]
            self.assertEqual(task.retained, (1-i, "c"*64))
            self.assertEqual(task.inputs[i], "corrected.tsv")
            self.assertFalse(task.output)
            self.assertIn("corrected.tsv", job["goal"])

    def test_repair_not_a_general_command(self):
        for text in ("Use ../new.csv", "Use payment.csv and delete it", "Retry and save it"):
            self.repair()
            self.assertEqual(self.send(text), (None, None))
        for text in ("Use orders.csv", "Use -t.csv"):
            self.repair()
            job, reason = self.send(text)
            self.assertFalse(job)
            self.assertIn("distinct", reason)

    def test_repair_rejects_stale_scope(self):
        self.repair()
        job, reason = self.send("Try again")
        self.assertIsNone(reason)
        self.assertEqual(job["comparison_reply"].inputs, ["orders.csv", "payments.tsv"])
        self.assertIn("workspace", reply.resolve("Try again", self.folder.parent)[1])
        with patch.object(reply.time, "time", return_value=9999999999):
            self.assertIn("expired", reply.resolve("Try again", self.folder)[1])
        activity.origin.set("chat:" + storage.create_session()["id"])
        self.assertEqual(reply.resolve("Try again", self.folder), (None, None))

    def test_invalid_repair_record(self):
        for i in (True, "1", -1, 2):
            self.repair(i)
            self.assertIsNone(self.send("Retry")[0])

    def test_column_answers_recover_only_bound_inputs(self):
        for text, fields in (("amount", ("amount",)), ("Use net_amount.", ("net_amount",)),
                             ("Please use order_id and total", ("order_id", "total")),
                             ("sum amount by order_id", ("amount", "order_id"))):
            self.comparison()
            job, reason = self.send(text)
            self.assertIsNone(reason)
            task = job["comparison_reply"]
            self.assertEqual(task.inputs, ["orders.csv", "payments.tsv"])
            self.assertEqual(task.selection, fields)
            self.assertEqual(task.expected_sources, self.event["comparison_sources"])
            self.assertFalse(task.output)

    def test_column_answers_ignore_new_actions(self):
        for text in ("Use Chrome", "cancel", "Use amount and email it", "stop and cancel", "Use R004"):
            self.comparison()
            self.assertEqual(self.send(text), (None, None))

    def test_column_answers_scoped_to_folder_chat_and_time(self):
        self.comparison()
        self.send("amount")
        self.assertIn("workspace", reply.resolve("amount", tmp.name)[1])
        with patch.object(reply.time, "time", return_value=reply.time.time() + reply.TTL + 1):
            self.assertIn("expired", reply.resolve("amount", self.folder)[1])
        activity.origin.set("chat:" + storage.create_session()["id"])
        self.assertEqual(reply.resolve("amount", self.folder), (None, None))

    def test_no_receipt_no_action(self):
        self.assertEqual(self.send(event=False), (None, None))

    def test_expired_receipt(self):
        self.send()
        with patch.object(reply.time, "time", return_value=reply.time.time() + reply.TTL + 10):
            job, reason = reply.resolve("R004", self.folder)
        self.assertIsNone(job)
        self.assertIn("expired", reason)

    def test_other_chat_current_turn_and_changed_reply(self):
        self.send()
        self.assertEqual(reply.resolve("R005", self.folder), (None, None))
        activity.chat_turn.set(self.first)
        self.assertEqual(reply.resolve("R004", self.folder), (None, None))
        activity.chat_turn.set(self.current)
        activity.origin.set("chat:" + storage.create_session()["id"])
        self.assertEqual(reply.resolve("R004", self.folder), (None, None))

    def test_changed_workspace(self):
        self.send()
        for folder in (None, tmp.name, "relative"):
            job, reason = reply.resolve("R004", folder)
            self.assertIsNone(job)
            self.assertIn("workspace", reason)

    def test_edited_request(self):
        self.event["request"] = reply._digest(QUERY.replace("teams.csv", "different.csv"))
        job, reason = self.send()
        self.assertIsNone(job)
        self.assertIn("changed", reason)

    def test_no_replay_after_another_turn(self):
        self.send()
        activity.chat_turn.set(storage.add_message(self.sid, "user", "R005")["id"])
        self.assertEqual(reply.resolve("R005", self.folder), (None, None))

    def test_new_command_not_consumed(self):
        self.assertEqual(self.send("R004 and write it to other.csv"), (None, None))

    def test_retry_is_not_an_identifier(self):
        self.assertEqual(self.send("try again"), (None, None))

    def test_no_command_on_unrelated_word(self):
        self.assertEqual(self.send("cancel"), (None, None))


if __name__ == "__main__":
    unittest.main()
