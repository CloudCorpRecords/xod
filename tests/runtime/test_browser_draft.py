"""Check draft eligibility, account and tab binding, and late changes."""
import json
import os
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
tmp = tempfile.TemporaryDirectory()
os.environ.update(XOD_DATA_DIR=tmp.name, HOME=tmp.name, XOD_NO_UPDATE_CHECK="1",
                  PYTHON_KEYRING_BACKEND="keyring.backends.null.Keyring")
from app.services import activity, browser_draft as draft, storage

storage.init_db()
GOAL = "I'm signed in as owner@example.test. Fill reference and net total. Leave a draft. Don't submit."
TEXT = "Signed in as owner@example.test\nTotal $13.75"


class Draft(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.sid = storage.create_session()["id"]
        self.addCleanup(activity.origin.reset, activity.origin.set("chat:" + self.sid))
        self.turn = storage.add_message(self.sid, "user", GOAL)["id"]
        self.elements = [dict(index=1, tag="input", label="Reference", value="Z2345"),
                         dict(index=2, tag="input", label="Net total", value="")]
        self.sb = SimpleNamespace(active_tab_id="target", claimed_tab_id="target", browser_mode="sandbox",
                                  current_url="https://example.test/form?token=sensitive",
                                  observe=AsyncMock(return_value={"elements": self.elements}),
                                  _page_text_snapshot=AsyncMock(return_value=TEXT))
        self.steps = [dict(url=self.sb.current_url, action="type", target=1, verified="read-back",
                           status="success", landing='field read back: "Reference" now = "Z2345"')]

    async def test_dispatch_requires_current_dom_observation(self):
        receipt = await draft.snapshot(self.sb, GOAL, self.steps)
        self.assertTrue(receipt)
        self.assertFalse(await draft.validate(self.sb, GOAL, receipt, guard={}))
        for url, text in ((self.sb.current_url + "x", TEXT), (self.sb.current_url, TEXT + "x")):
            self.assertFalse(await draft.validate(self.sb, GOAL, receipt, guard={"state":[url, text, []]}))
        guard = {"state":[self.sb.current_url, TEXT, []], "tab":"target"}
        self.assertTrue(await draft.validate(self.sb, GOAL, receipt, guard=guard))
        self.assertNotIn("state", receipt)

    async def test_batch_revalidates_every_entry(self):
        self.elements[0]["value"] = ""
        opts = [dict(action="type", index=1, text="Z2345"), dict(action="type", index=2, text="13.75")]
        batch = draft.DraftBatch.propose(self.sb, GOAL, self.elements, TEXT, opts)
        self.assertTrue(await batch.valid(self.sb, GOAL))
        batch.advance()
        self.assertFalse(await batch.valid(self.sb, GOAL))
        self.elements[0]["value"] = "Z2345"
        self.assertTrue(await batch.valid(self.sb, GOAL))
        for idx, key, value in ((0, "value", "manual"), (1, "value", "2"), (1, "label", "Other"),
                                (1, "is_disabled", True), (1, "is_in_viewport", False)):
            original = self.elements[idx]
            self.elements[idx] = dict(original, **{key: value})
            self.assertFalse(await batch.valid(self.sb, GOAL))
            self.elements[idx] = original
        self.sb._page_text_snapshot.return_value = TEXT.replace("13.75", "19.75")
        self.assertFalse(await batch.valid(self.sb, GOAL))
        self.sb._page_text_snapshot.return_value = TEXT.replace("owner", "other")
        self.assertFalse(await batch.valid(self.sb, GOAL))
        self.sb._page_text_snapshot.return_value = TEXT
        self.sb.active_tab_id = self.sb.claimed_tab_id = "replacement"
        self.assertFalse(await batch.valid(self.sb, GOAL))
        self.sb.active_tab_id = self.sb.claimed_tab_id = "target"
        self.assertTrue(await batch.valid(self.sb, GOAL))
        batch.started -= 301
        self.assertFalse(await batch.valid(self.sb, GOAL))

    def test_batch_requires_exact_blank_draft(self):
        self.elements[0]["value"] = ""
        opts = [dict(action="type", index=1, text="Z2345"), dict(action="type", index=2, text="13.75")]
        for options in (opts[:1], opts[::-1], [opts[0], opts[0]], [opts[0], dict(opts[1], press_enter=True)],
                        [opts[0], dict(opts[1], action="click")]):
            self.assertIsNone(draft.DraftBatch.propose(self.sb, GOAL, self.elements, TEXT, options))
        for goal in (GOAL.replace("Don't submit.", "Submit."), GOAL.replace("reference", "details")):
            self.assertIsNone(draft.DraftBatch.propose(self.sb, goal, self.elements, TEXT, opts))
        self.assertIsNone(draft.fingerprint(self.sb, GOAL, self.elements, TEXT, []))
        self.elements[0]["value"] = "prefilled"
        self.assertIsNone(draft.DraftBatch.propose(self.sb, GOAL, self.elements, TEXT, opts))

    async def test_live_checkpoint_for_final_review(self):
        self.assertIsNone(await draft.snapshot(self.sb, GOAL, self.steps, complete=True))
        self.elements[1]["value"] = "13.75"
        self.assertIsNone(await draft.snapshot(self.sb, GOAL, self.steps, complete=True))
        self.steps.append(dict(url=self.sb.current_url, action="type", target=2, verified="read-back",
                               status="success", landing='field read back: "Net total" now = "13.75"'))
        item = await draft.snapshot(self.sb, GOAL, self.steps, complete=True)
        self.assertTrue(await draft.validate(self.sb, GOAL, item, complete=True))
        self.assertIsNone(await draft.validate(self.sb, GOAL, item))
        self.assertIsNone(draft.load())
        self.elements[0]["value"] = "REPLACED"
        self.assertIsNone(await draft.validate(self.sb, GOAL, item, complete=True))

    async def test_no_draft_checkpoint_for_submission(self):
        for goal in (GOAL.replace("Don't submit.", "Submit."), GOAL.replace("draft", "note")):
            self.assertIsNone(await draft.snapshot(self.sb, goal, self.steps))

    async def test_receipt_does_not_duplicate_sensitive_data(self):
        item = await draft.capture(self.sb, GOAL, self.steps, self.turn)
        self.assertTrue(item)
        for word in ("example.test", "Z2345", "sensitive", "13.75"):
            self.assertNotIn(word, json.dumps(item))
        self.assertEqual(draft.load()["goal"], GOAL)
        with patch.object(draft.time, "time", return_value=item["ts"] + draft.TTL + 1):
            self.assertIsNone(draft.load())
            self.assertIsNone(await draft.validate(self.sb, GOAL, item))
        draft.forget("other")
        self.assertIsNotNone(draft.load())
        draft.forget("target")
        self.assertIsNone(draft.load())

    async def test_tab_url_profile_identity_and_text_must_match(self):
        item = await draft.capture(self.sb, GOAL, self.steps, self.turn)
        self.assertTrue(await draft.validate(self.sb, GOAL, item))
        for key in ("active_tab_id", "claimed_tab_id", "browser_mode", "current_url"):
            with patch.object(self.sb, key, "different"):
                self.assertIsNone(await draft.validate(self.sb, GOAL, item))
        for text in ("", "Account: other@example.test", TEXT.replace("13.75", "23.75")):
            self.sb._page_text_snapshot.return_value = text
            self.assertIsNone(await draft.validate(self.sb, GOAL, item))

    async def test_final_review_rechecks_other_fields(self):
        item = await draft.capture(self.sb, GOAL, self.steps, self.turn)
        self.elements[1]["value"] = "13.75"
        self.assertTrue(await draft.validate(self.sb, GOAL, item, (2, "13.75")))
        self.assertIsNone(await draft.validate(self.sb, GOAL, item, (2, "23.75")))
        self.elements[0]["value"] = "EDITED"
        self.assertIsNone(await draft.validate(self.sb, GOAL, item, (2, "13.75")))

    async def test_unverified_and_sensitive_fields_are_ineligible(self):
        for change in ({"type": "password"}, {"label": "Reference"}, {"index": 1}, {"value": "human"}):
            elements = [self.elements[0], dict(self.elements[1], **change)]
            self.assertIsNone(draft.fingerprint(self.sb, GOAL, elements, TEXT, [1]))
        self.steps[0]["verified"] = "unknown"
        self.assertIsNone(await draft.capture(self.sb, GOAL, self.steps, self.turn))


if __name__ == "__main__":
    unittest.main()
