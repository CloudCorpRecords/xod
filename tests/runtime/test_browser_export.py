"""Browser-to-workspace boundaries and evidence checks."""
import asyncio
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
from app.agent import browser_export as export
from app.agent.researcher import AgenticResearcher
from app.services import browser_draft, storage

storage.init_db()
ROOT = Path(tmp.name).resolve()
GOAL = "I'm signed in as owner@example.test. Fill reference. Leave a draft. Don't submit."


class Export(unittest.IsolatedAsyncioTestCase):
    def test_destination(self):
        for name in ("../out.csv", "/out.json", "sub/file.json", "CON.csv", "out.txt", "x:stream.csv"):
            self.assertIsNone(export.destination(ROOT, name))
        self.assertIsNone(export.destination(None, "out.csv"))
        self.assertEqual(export.destination(ROOT, "out.csv"), ROOT / "out.csv")

    def test_explicit_draft(self):
        tail = " Save the filled fields as out.csv."
        self.assertEqual(export.split(GOAL + tail), (GOAL, "out.csv"))
        self.assertIsNone(export.split("Submit this draft." + tail))

    def test_resume_file_is_a_fresh_explicit_request(self):
        for command in ("Finish my draft and save it as answers.csv.",
                        "Continue the browser draft. Save the filled fields to answers.csv",
                        "Please resume that draft, then export the answers as answers.csv"):
            self.assertEqual(export.resume_destination(command), "answers.csv")
        for command in ("Continue my draft", "Save it as answers.csv",
                        "Don't finish my draft and save it as answers.csv"):
            self.assertIsNone(export.resume_destination(command))

    def test_no_partial_filename_authorization(self):
        for suffix in ("../out.csv", "out.csv and submit", "out.csv\nDon't actually save it", "out.exe"):
            name = export.resume_destination("Finish my draft and save it as " + suffix)
            self.assertIsNotNone(name)
            self.assertIsNone(export.destination(ROOT, name))

    def test_verified_user_turn_only(self):
        from app.services import activity
        sid = storage.create_session()["id"]
        self.addCleanup(activity.origin.reset, activity.origin.set("chat:" + sid))
        goal = storage.add_message(sid, "user", GOAL)
        query = "Continue my draft and save it as a.csv"
        current = storage.add_message(sid, "user", query)
        self.addCleanup(activity.chat_turn.reset, activity.chat_turn.set(current["id"]))
        with patch.object(browser_draft, "load", return_value={"turn": goal["id"], "goal": GOAL}):
            self.assertTrue(export.confirmed_resume(query, goal["id"], GOAL))
            self.assertFalse(export.confirmed_resume(query.replace("a.csv", "b.csv"), goal["id"], GOAL))
            self.assertFalse(export.confirmed_resume(query, current["id"], GOAL))
            self.assertFalse(export.confirmed_resume(query, goal["id"], GOAL + "Submit"))
            activity.origin.set("chat:another")
            self.assertFalse(export.confirmed_resume(query, goal["id"], GOAL))

    async def test_conflict_retry_binds_the_original_chat_folder_and_turn(self):
        from app.services import activity
        sid = storage.create_session()["id"]
        self.addCleanup(activity.origin.reset, activity.origin.set("chat:" + sid))
        turn = storage.add_message(sid, "user", GOAL)["id"]
        self.addCleanup(activity.chat_turn.reset, activity.chat_turn.set(turn))
        sb = SimpleNamespace(latest_mission=dict(mission_id="task", chat_owner=sid))
        checkpoint = dict(mission="task", fields={"Reference":"Z2345"})
        self.assertTrue(export.remember_conflict(sb, checkpoint, ROOT / "original.csv"))
        pending = sb.pending_draft_export
        self.assertNotIn("Z2345", str(pending))
        execute = AsyncMock()
        async def attempt(request, folder=ROOT):
            events = [e async for e in export.retry_conflict(sb, pending, request, str(folder), execute)]
            self.assertEqual([e["type"] for e in events], ["content"])
        query = "Finish my draft and save it as fresh.csv"
        with patch.object(browser_draft, "export_guard") as guard:
            await attempt(query)
            def ask(text):
                activity.chat_turn.set(storage.add_message(sid, "user", text)["id"])
            for name in ("original.csv", "../out.csv", "test.csv and submit"):
                invalid = query.replace("fresh.csv", name)
                ask(invalid)
                await attempt(invalid)
            ask("Save it as fresh.csv")
            await attempt("Save it as fresh.csv")
            ask(query)
            await attempt(query, ROOT.parent)
            await attempt(query.replace("fresh", "other"))
            activity.origin.set("chat:unrelated")
            await attempt(query)
            activity.origin.set("chat:" + sid)
            pending["created"] -= browser_draft.TTL + 1
            await attempt(query)
            guard.assert_not_called()
        execute.assert_not_awaited()

    def test_csv(self):
        for value in ("=1", " +2", "@foo", "-cmd"):
            self.assertIsNone(export.serialize({"Field": value}, "x.csv"))
        self.assertEqual(export.serialize({"Amount": "-2.25"}, "x.csv"), "Amount\n-2.25\n")

    def test_scope(self):
        write = "computer_write_file"
        def allowed(name, path):
            return export.permitted(name, {"filepath": path}, ROOT, ROOT / "out.csv")
        self.assertTrue(allowed(write, "out.csv"))
        self.assertFalse(allowed(write, "other.csv"))
        self.assertFalse(allowed("computer_run_command", "out.csv"))
        self.assertFalse(allowed(write, "../out.csv"))
        self.assertFalse(allowed(write, None))

    def test_paths(self):
        for path in (r"C:\work\answer.txt", "/tmp/answer.txt", "folder/answer.txt"):
            match = AgenticResearcher._FOLLOW_ON_RE.search("Write the result to " + path + ".")
            self.assertEqual(match[1], path)

    async def test_hold(self):
        with patch.object(export.obs, "execute_tool", AsyncMock(return_value={"needs_approval": True})):
            events = [e async for e in export.deliver(ROOT / "hold.csv", {"A": "1"}, None)]
        self.assertEqual([e["type"] for e in events], ["tool_call", "tool_result", "approval_hold", "file_failed"])

    async def test_export_checks_page_again_and_releases_on_cancel(self):
        from unittest.mock import Mock
        text = "Signed in as owner@example.test"
        element = dict(index=1, tag="input", label="Reference", value="Z2345")
        sb = SimpleNamespace(active_tab_id="t", claimed_tab_id="t", browser_mode="sandbox",
                             current_url="https://example.test/form", _invalid_form_fields=AsyncMock(return_value=[]),
                             observe=AsyncMock(return_value={"elements": [element]}),
                             _page_text_snapshot=AsyncMock(return_value=text), _mission_lock=asyncio.Lock(),
                             _mission_steers=[], pending_submit=None, claim_owner=None)
        steps = [dict(url=sb.current_url, action="type", target=1, verified="read-back",
                      status="success", landing='field read back: "Reference" now = "Z2345"')]
        sb.latest_mission = dict(mission_id="original", status="completed", steps=steps)
        receipt = {}
        await browser_draft.completed_fields(sb, GOAL, steps, checkpoint=receipt)
        self.assertEqual(receipt["fields"], {"Reference":"Z2345"})
        def release():
            sb.claim_owner = sb.claimed_tab_id = None
        async def claim(tab, owner):
            sb.claim_owner, sb.claimed_tab_id = owner, tab
            return {"success":True}
        sb.claim_tab = AsyncMock(side_effect=claim)
        sb.release_tab_claim = Mock(side_effect=release)
        release()
        with self.assertRaises(asyncio.CancelledError):
            async with browser_draft.export_guard(sb, receipt) as current:
                self.assertTrue(current)
                self.assertTrue(sb._mission_lock.locked())
                raise asyncio.CancelledError()
        self.assertIsNone(sb.claimed_tab_id)
        self.assertFalse(sb._mission_lock.locked())
        for altered in (text + " New amount", text.replace("owner", "other")):
            sb._page_text_snapshot.return_value = altered
            async with browser_draft.export_guard(sb, receipt) as current:
                self.assertFalse(current)
            self.assertIsNone(sb.claimed_tab_id)
        sb.claim_tab.reset_mock()
        sb._page_text_snapshot.return_value = text
        sb.latest_mission["mission_id"] = "another"
        async with browser_draft.export_guard(sb, receipt) as current:
            self.assertFalse(current)
        sb.claim_tab.assert_not_called()

    async def test_changed_account(self):
        text = "Signed in as owner@example.test"
        element = dict(index=1, tag="input", label="Reference", value="Z2345")
        sb = SimpleNamespace(active_tab_id="t", claimed_tab_id="t", browser_mode="sandbox",
                             current_url="https://example.test/form", _invalid_form_fields=AsyncMock(return_value=[]),
                             observe=AsyncMock(return_value={"elements": [element]}),
                             _page_text_snapshot=AsyncMock(return_value=text))
        steps = [dict(url=sb.current_url, action="type", target=1, verified="read-back",
                      status="success", landing='field read back: "Reference" now = "Z2345"')]
        self.assertEqual(await browser_draft.completed_fields(sb, GOAL, steps), {"Reference": "Z2345"})
        sb._page_text_snapshot.side_effect = [text, text.replace("owner", "another")]
        self.assertIsNone(await browser_draft.completed_fields(sb, GOAL, steps))
        element["value"] = "Z2346"
        self.assertIsNone(await browser_draft.completed_fields(sb, GOAL, steps))


if __name__ == "__main__":
    unittest.main()
