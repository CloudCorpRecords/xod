"""Evidence and continuation rules for incomplete inbox requests."""
import sys
import time
import unittest
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from app.services import mail_results as mail

URL = "https://mail.example.test/inbox"
GOAL = "I'm signed in as pat@example.test. Find that survey in my mail. I only remember the night bus."


def link(title, **kw):
    return dict(dict(index=1, text=title, tag="a", href="/message"), **kw)


class Mail(unittest.TestCase):
    def test_clues(self):
        self.assertEqual(mail.intent(GOAL), ("survey", {"night", "bus"}, False))
        self.assertEqual(mail.intent("Find the surveys in my email, I forgot the sender.")[0], "survey")
        for kind in ("invoice", "booking", "receipt", "statement"):
            self.assertEqual(mail.intent(f"Find that {kind} in my inbox today, I forgot the sender."), (kind, set(), True))

    def test_unrelated(self):
        for goal in ("Search mail for survey", "I forgot my invoice", "Compare all invoices in mail", "Delete that survey in mail, I forgot why"):
            self.assertIsNone(mail.intent(goal))

    def test_search(self):
        box = dict(index=5, type="search", label="Search mail")
        self.assertEqual(mail.search([box], mail.intent(GOAL)), dict(action="type", index=5, text="survey", press_enter=True))
        for boxes in ([box, box], [dict(box, value="other")], [dict(box, label="Search web")], [dict(box, is_disabled=True)]):
            self.assertIsNone(mail.search(boxes, mail.intent(GOAL)))

    def test_match(self):
        title = "Night bus survey"
        choices = [link(title), link("Night train survey"), link("Night bus"), link("Expired " + title),
                   link(title, href="//other.test/"), link(title, href="javascript:void(0)"),
                   link(title, is_in_viewport=False), link(title, is_disabled=True), link(title, tag="button")]
        self.assertEqual(mail.candidates(URL, choices, mail.intent(GOAL)), [(1, title, "/message")])
        self.assertFalse(mail.candidates(URL, choices, mail.intent(GOAL + " Today.")))

    def test_distinct(self):
        for titles in ([], ["survey"] * 2, ["survey!", "SURVEY?"], [str(i) for i in range(10)]):
            self.assertNotIn("Open result", mail.question([(i, t, "/") for i, t in enumerate(titles)]))

    def test_binding(self):
        sb = SimpleNamespace(current_url=URL, active_tab_id="a", claimed_tab_id="a", browser_mode="sandbox")
        text = "Signed in as pat@example.test"
        key = mail.checkpoint(sb, GOAL, [(1, "A", "/a")], text)
        self.assertTrue(key)
        self.assertNotEqual(key, mail.checkpoint(sb, GOAL, [(1, "A", "/b")], text))
        self.assertIsNone(mail.checkpoint(sb, GOAL, [], text.replace("pat", "other")))
        sb.active_tab_id = "b"
        self.assertIsNone(mail.checkpoint(sb, GOAL, [], text))

    def test_reply(self):
        last = dict(status="needs_input", chat_owner="c", mission_id="m",
                    mail_results=dict(count=2, time=time.time(), digest="digest"))
        self.assertIsNone(mail.reply("continue", last))
        self.assertEqual(mail.reply("2", last)["number"], 2)
        self.assertIsNone(mail.reply("2", {}))
        self.assertEqual(mail.reply("Open result 2 and save as data.csv", last)["destination"], "data.csv")
        for bad in ("Open result 0", "Open result 3", "Open result 2 and send", "Open result 2 and save as ../data.csv"):
            self.assertEqual(mail.reply(bad, last), {})
        self.assertEqual(mail.reply("Open result 1", dict(last, chat_owner="")), {})
        last["mail_results"]["time"] -= 601
        self.assertEqual(mail.reply("Open result 1", last), {})


if __name__ == "__main__":
    unittest.main()
