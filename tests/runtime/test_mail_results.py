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
    def test_direct_topic_request(self):
        goal="Search my email signed in as pat@example.test for a survey about night bus. Open it."
        self.assertEqual(mail.intent(goal), ("survey",{"night","bus"},False))
        for variant in ("Do not open it.","Open it only if safe.","Open it if it is from Pat.",
                        "Open it and forward it.","Do you know the sender?"):
            self.assertIsNone(mail.intent(goal.replace("Open it.",variant)))
        self.assertIsNone(mail.intent(goal.replace("night bus","night bus or hotel")))
        self.assertIsNone(mail.intent(goal.replace("night bus","night bus from Pat")))

    def test_selected_draft(self):
        goal=GOAL+" Follow the survey link. Fill in Cedar for Neighborhood and leave it as a draft."
        anchor=link("Open survey",href="https://transit.example.test/feedback")
        def resolve(text, elements=None):
            return mail.linked_draft(text,mail.intent(text),elements or [anchor],1)
        self.assertEqual(resolve(goal),(anchor["href"],{"neighborhood":"Cedar"}))
        visible = dict(anchor, is_in_viewport=True)
        def plan(*items):
            return mail.draft_link_plan(goal, mail.intent(goal), list(items))
        self.assertEqual(plan(visible), dict(action="click", index=1))
        self.assertIsNone(plan(visible, dict(visible,index=2)))
        for change in (dict(is_disabled=True), dict(is_in_viewport=False), dict(href="javascript:void(0)"),
                       dict(href="https://user@survey.test/"), dict(text="Submit survey")):
            self.assertIsNone(plan(dict(visible, **change)))
        self.assertIsNone(resolve(goal,[anchor,dict(anchor,index=2)]))
        self.assertIsNone(resolve(goal,[dict(anchor,index=2)]))
        self.assertIsNone(resolve(goal,[dict(anchor,text="Submit survey")]))
        for change in ("Do not follow the survey link","Follow the survey link at example.org",
                       "Follow the survey link only if it is approved","Open another site"):
            self.assertIsNone(resolve(goal.replace("Follow the survey link",change)))
        self.assertIsNone(resolve(goal.replace("Cedar","Cedar or Pine")))
        self.assertIsNone(resolve(goal.replace("Neighborhood","Password")))

    def test_survey_edit_list(self):
        anchor = link("Open survey", href="https://transit.example.test/feedback")
        def resolve(edits):
            goal = GOAL + " Follow the survey link. " + edits + " and leave it as a draft. Don't submit."
            return mail.linked_draft(goal, mail.intent(goal), [anchor], 1)
        expected = {"neighborhood": "Cedar", "route": "12", "district": "North"}
        for edits in ("Enter Cedar for Neighborhood. Enter 12 for Route. Enter North for District",
                      "Enter Cedar for Neighborhood, enter 12 for Route, and enter North for District",
                      "Enter Cedar for Neighborhood and 12 for Route and North for District",
                      "Fill in Cedar for Neighborhood, 12 for ROUTE, and North for District"):
            self.assertEqual(resolve(edits), (anchor["href"], expected), edits)
        self.assertEqual(resolve("Type Cedar Grove into the Neighborhood Name and 012 for Route"),
                         (anchor["href"], {"neighborhood name": "Cedar Grove", "route": "012"}))
        comment = "The night bus helps me get home after work, and a later trip would make my commute easier."
        self.assertEqual(resolve(f'Enter "{comment}" for Comments'), (anchor["href"], {"comments": comment}))
        self.assertIsNone(resolve('Enter "unfinished for Comments'))
        self.assertIsNone(resolve('Enter "' + 'a'*151 + '" for Comments'))
        for invalid in ("12 for ROUTE and 13 for Route", "12 for Route or District", "12 or 13 for Route",
                        "enter 12", "don't enter 12 for Route", "12 for Route for District",
                        "12 for Password", "12 for Route, submit it", "12 for Route and North"):
            edits = "Enter Cedar for Neighborhood, " + invalid + ". Enter East for Zone"
            self.assertIsNone(resolve(edits), edits)

    def test_linked_combobox_requires_closed_unique_control_and_exact_value(self):
        from app.services.browser_draft import linked_fields
        edits={"district":"North End"}
        field=[URL,"1","district","","combobox","",False,True,None,None,None,None,"",["District"],None,
               ["text","regions","false",False]]
        state=[URL,"",[field]]
        self.assertEqual(linked_fields(state,edits,{}),{"district":1})
        for key, value in ((0,"password"),(1,None),(1,"a b"),(2,"true"),(3,True)):
            changed=field[15].copy()
            changed[key]=value
            self.assertIsNone(linked_fields([URL,"",[field[:15]+[changed]]],edits,{}))
        field[15][2]="true"
        self.assertIsNone(linked_fields(state,edits,{},resume_menu="route"))
        self.assertEqual(linked_fields(state,edits,{},resume_menu="district"),{"district":1})
        field[15][2]="false"
        field[5]="North"
        self.assertIsNone(linked_fields(state,edits,edits))
        field[5]="North End"
        self.assertIsNone(linked_fields(state,edits,{}))
        self.assertEqual(linked_fields(state,edits,edits),{"district":1})

    def test_dropdown_uses_displayed_option_and_verifies_its_code(self):
        from app.services.browser_draft import linked_fields
        goal=GOAL+" Follow the survey link. Choose North End for District. Leave it as a draft."
        edits={"district":"North End"}
        for verb in ("Choose", "Select", "Pick"):
            query=goal.replace("Choose",verb)
            self.assertEqual(mail.draft_values(query,mail.intent(query)), edits)
        menu=[URL,"1","district","","select-one","",False,False,None,None,None,None,"",["District"],None]
        target=["North End","N",False]
        def resolve(*options, current="", written=None):
            field=menu+[list(options)]
            field[5]=current
            return linked_fields([URL,"",[field]], edits, written or {})
        self.assertEqual(resolve(target), {"district":1})
        self.assertEqual(resolve(target,current="N",written=edits), {"district":1})
        self.assertIsNone(resolve(target,current="N"))
        self.assertIsNone(resolve(target,current="S",written=edits))
        self.assertIsNone(resolve(["North End","N",True]))
        self.assertIsNone(resolve(["North End East","N",False]))
        self.assertIsNone(resolve(["Other","North End",False]))
        self.assertIsNone(resolve(target,["North End","N2",False]))
        self.assertIsNone(resolve(target,["Other","N",False]))

    def test_multi_choice_is_separate_from_text_and_other_instructions(self):
        from app.services.browser_draft import linked_fields
        def parse(phrase):
            goal=GOAL+" Follow the survey link. "+phrase+" for District. Enter 12 for Route. Leave it as a draft."
            return mail.draft_values(goal,mail.intent(goal))
        expected={"district":("North End","South"),"route":"12"}
        for phrase in ("Select North End and South", "Choose both North End and South", 'Pick "North End" and South'):
            self.assertEqual(parse(phrase),expected)
        self.assertEqual(parse("Choose North End, South, and West")["district"],("North End","South","West"))
        self.assertEqual(parse('Enter "North End and South"')["district"], "North End and South")
        for phrase in ("Select South or North End","Choose South and South","Do not choose South and North End"):
            self.assertIsNone(parse(phrase))
        options=[["South","S",False],["West","W",False],["North End","N",False]]
        menu=[URL,"1","district","","select-multiple",[],False,False,None,None,None,None,"",["District"],None,options]
        edits={"district":expected["district"]}
        def resolve(written):
            return linked_fields([URL,"",[menu]],edits,written)
        self.assertEqual(resolve({}),{"district":1})
        menu[5]=["S","N"]
        self.assertEqual(resolve(edits),{"district":1})
        for selected in (["W"],["S"],["S","W","N"]):
            menu[5]=selected
            self.assertIsNone(resolve({}))
            self.assertIsNone(resolve(edits))
        menu[5]=[]
        menu[4]="select-one"
        self.assertIsNone(resolve({}))

    def test_linked_inventory(self):
        from app.services.browser_draft import linked_fields
        edits = {"area": "North End", "route": "12"}
        area = [URL, "1", "area", "", "text", "", False, False, None, None, None, "", "", ["Area"], None]
        route = [URL, "2", "route", "", "number", "", False, False, None, None, None, "", "", ["Route"], None]
        state = [URL, "", [area, route]]
        indices = {"area": 1, "route": 2}
        self.assertEqual(linked_fields(state, edits, {}), indices)
        area[5] = "North End"
        self.assertIsNone(linked_fields(state, edits, {}))
        prior = {"area": "North End"}
        self.assertEqual(linked_fields(state, edits, prior), indices)
        for pos, value in ((1, "1"), (1, "02"), (5, "12"), (6, True), (7, True),
                           (8, "true"), (9, "Area"), (10, "other"), (13, ["Area"])):
            changed = route.copy()
            changed[pos] = value
            self.assertIsNone(linked_fields([URL, "", [area, changed]], edits, prior))
        area[5] = "South"
        self.assertIsNone(linked_fields(state, edits, prior))

    def test_clues(self):
        self.assertEqual(mail.intent(GOAL), ("survey", {"night", "bus"}, False))
        self.assertEqual(mail.intent("Find the surveys in my email, I forgot the sender.")[0], "survey")
        for kind in ("invoice", "booking", "receipt", "statement"):
            self.assertEqual(mail.intent(f"Find that {kind} in my inbox today, I forgot the sender."), (kind, set(), True))

    def test_partial_subject_retains_sender(self):
        for goal in ("I'm signed in as pat@example.test. Find the survey from RIDERS@example.test in my inbox. I forgot the title.",
                     "Search my email for surveys from riders@example.test.",
                     "Find the survey in Gmail. I think it was from riders@example.test."):
            request = mail.intent(goal)
            self.assertEqual(request, ("survey", set(), False, "riders@example.test"), goal)
            row = dict(index=1, role="row", message_id="one", text="Bus survey", sender="riders@example.test")
            preview = dict(row, index=2, text="Bus survey riders@example.test", sender="driver@example.test")
            self.assertFalse(mail.candidates(URL, [preview, link("Bus survey"), dict(row, sender="")], request))
            self.assertEqual(mail.candidates(URL, [preview, row], request), [(1, "Bus survey", ("row", "one", row["sender"]))])

    def test_sender_combines_with_topic_and_date(self):
        goal = "Find that receipt in my inbox today. I think it was from shop@example.test. Something about the train."
        self.assertEqual(mail.intent(goal), ("receipt", {"train"}, True, "shop@example.test"))

    def test_no_broadening_sender_instructions(self):
        for goal in ("Find a survey from riders@example.test or staff@example.test in Gmail.",
                     "Don't open the survey from riders@example.test in mail.",
                     "Find the private bus survey from riders@example.test in mail.",
                     "Find a survey in my mail. I think it was from staff@partial.",
                     "Find that survey in mail. I forgot the title. Not from riders@example.test.",
                     "Find the survey from riders@example.test in Gmail if it is safe."):
            self.assertIsNone(mail.intent(goal), goal)

    def test_named_title_and_date(self):
        goal = "Search my mail for survey. Open today’s Transit survey invitation, follow its link."
        request = mail.intent(goal)
        self.assertEqual(request, ("survey", "transit survey invitation", True))
        labels = ["Transit survey invitation – yesterday", "Transit survey invitation reminder today",
                  "Transit invitation survey today", "Transit survey invitation", "Transit survey invitation — Today"]
        choices = [link(t, index=i) for i, t in enumerate(labels, 1)]
        self.assertEqual(mail.candidates(URL, choices, request), [(5, labels[-1], "/message")])

    def test_named_rows_and_multiple_records(self):
        for q in ('Open "June hotel receipt" in Gmail.', "In my inbox, open the June hotel receipt.",
                  "Check my email and open “June hotel receipt” and tell me the total."):
            request = mail.intent(q)
            self.assertEqual(request, ("june hotel receipt", "june hotel receipt", False))
            row = dict(index=4, tag="tr", role="row", text="June hotel receipt", message_id="m1")
            found = mail.candidates(URL, [row, dict(row, index=5, message_id="m2")], request)
            self.assertEqual(len(found), 2)
            self.assertIn("identical", mail.question(found))

    def test_custom_subject_preserves_identifiers(self):
        request = mail.intent('Open the email titled "Kestrel A-23 handoff" in my inbox.')
        self.assertEqual(request, ("kestrel a-23 handoff", "kestrel a-23 handoff", False))
        self.assertEqual(mail.search([dict(index=1, type="search", label="Search mail")], request)["text"],
                         "kestrel a-23 handoff")
        self.assertFalse(mail.candidates(URL, [link("Kestrel A 23 handoff")], request))
        self.assertTrue(mail.candidates(URL, [link("Kestrel A-23 handoff")], request))

    def test_named_limits(self):
        for q in ("Don't open the Transit survey in my inbox.", "Open the survey in my inbox.",
                  "Open the Transit survey or hotel receipt from my mail.",
                  "Search my inbox for invoice. Open the Transit survey.",
                  "Open the transit survey in email from someone else.",
                  "Find a survey from transit in Gmail.", "Open all June receipts in my email.",
                  "Open the Transit survey in Gmail and forward it."):
            self.assertIsNone(mail.intent(q), q)

    def test_unrelated(self):
        for goal in ("Search mail for survey", "I forgot my invoice", "Compare all invoices in mail", "Delete that survey in mail, I forgot why"):
            self.assertIsNone(mail.intent(goal))

    def test_sender_selection_and_binding(self):
        row = dict(index=1, tag="tr", role="row", text="Night bus survey", message_id="one",
                   sender="dispatch@example.test")
        other = dict(row, index=2, message_id="two", sender="riders@example.test")
        rows = [row, other]
        found = mail.candidates(URL, rows, mail.intent(GOAL))
        self.assertIn("riders@example.test", mail.question(found))
        info = mail.pending(found, "digest")
        self.assertNotIn("example.test", str(info))
        last = dict(status="needs_input", chat_owner="chat", mission_id="abc", mail_results=info)
        for q in ("The one from RIDERS@example.test", "riders@example.test", "Open the message from riders@example.test."):
            self.assertEqual(mail.reply(q, last)["number"], 2)
        self.assertEqual(mail.reply("From riders@example.test and save as answers.csv", last)["destination"], "answers.csv")
        for q in ("From unknown@example.test", "From riders@example.test and send it"):
            self.assertEqual(mail.reply(q, last), {})
        sb = SimpleNamespace(current_url=URL, active_tab_id="a", claimed_tab_id="a", browser_mode="sandbox")
        def digest(items):
            return mail.checkpoint(sb, GOAL, items, "Signed in as pat@example.test")
        for changed in (dict(other, sender=row["sender"]), dict(other, sender=None)):
            new = mail.candidates(URL, [row, changed], mail.intent(GOAL))
            self.assertNotEqual(digest(found), digest(new))
            self.assertNotIn("Which message", mail.question(new))
            self.assertEqual(mail.reply("dispatch@example.test", dict(last, mail_results=mail.pending(new,"d"))), {})
        info["time"] -= 601
        self.assertEqual(mail.reply("riders@example.test", last), {})

    def test_explicit_sender(self):
        request = mail.intent("Open the Night bus survey from riders@example.test in my inbox.")
        self.assertEqual(request, ("night bus survey", "night bus survey", False, "riders@example.test"))
        row = dict(index=1, tag="tr", role="row", text="Night bus survey", message_id="one")
        for el in (row, dict(row, sender="riders@example.test.other"), link("Night bus survey", sender="riders@example.test")):
            self.assertFalse(mail.candidates(URL, [el], request))
        self.assertTrue(mail.candidates(URL, [dict(row, sender="Riders@example.test")], request))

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

    def test_rows(self):
        row = dict(index=72, tag="tr", role="row", text="Night bus survey", message_id="abcdef")
        self.assertEqual(mail.candidates(URL, [row], mail.intent(GOAL)), [(72, row["text"], ("row", "abcdef"))])
        for bad in (dict(row, message_id=None), dict(row, role="button"), dict(row, is_disabled=True)):
            self.assertFalse(mail.candidates(URL, [bad], mail.intent(GOAL)))

    def test_search_label(self):
        box = dict(index=2, tag="input", type="text", label="Search mail")
        self.assertTrue(mail.search([box], mail.intent(GOAL)))
        for bad in (dict(box, type="password"), dict(box, label="Email"), dict(box, tag="button")):
            self.assertIsNone(mail.search([bad], mail.intent(GOAL)))

    def test_header_identity(self):
        sb = SimpleNamespace(current_url=URL, active_tab_id="a", claimed_tab_id="a", browser_mode="sandbox")
        state = dict(url=URL, accounts=["pat@example.test"])
        self.assertTrue(mail.checkpoint(sb, GOAL, [], "", state=state))
        self.assertIsNone(mail.checkpoint(sb, GOAL, [], "Signed in as different@example.test", state=state))
        for bad in (dict(state, url=URL+"/other"), dict(state, busy=True), dict(state, accounts=[]),
                    dict(state, accounts=["pat@example.test", "other@example.test"])):
            self.assertIsNone(mail.checkpoint(sb, GOAL, [], "", state=bad))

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

    def test_remaining_tab(self):
        last = dict(chat_owner="session", status="needs_input", pending_tab=True, mission_id="m")
        query = "Continue with the remaining tab and save as answers.csv"
        self.assertEqual(mail.reply(query, last), dict(popup=True, mission="m", destination="answers.csv"))
        self.assertIsNone(mail.reply("Use the remaining tab", last)["destination"])
        for changed in (dict(chat_owner=""), dict(status="completed"), dict(pending_tab=False)):
            self.assertEqual(mail.reply(query, {**last, **changed}), {})
        for suffix in (" and submit", " and save as ../answers.csv", " and send"):
            self.assertFalse(mail.reply("Use the remaining tab" + suffix, last))

    def test_reply(self):
        last = dict(status="needs_input", chat_owner="c", mission_id="m",
                    mail_results=dict(count=2, time=time.time(), digest="digest"))
        self.assertIsNone(mail.reply("continue", last))
        self.assertEqual(mail.reply("2", last)["number"], 2)
        for phrase in ("the second one","Open the second email","second please","please read the second message"):
            self.assertEqual(mail.reply(phrase,last)["number"],2)
            self.assertIsNone(mail.reply(phrase,{}))
        self.assertEqual(mail.reply("the third one",last),{})
        for phrase in ("not the second one","the second one and send it","first or second"):
            self.assertFalse(mail.reply(phrase,last))
        self.assertIsNone(mail.reply("2", {}))
        self.assertEqual(mail.reply("Open result 2 and save as data.csv", last)["destination"], "data.csv")
        for bad in ("Open result 0", "Open result 3", "Open result 2 and send", "Open result 2 and save as ../data.csv"):
            self.assertEqual(mail.reply(bad, last), {})
        self.assertEqual(mail.reply("Open result 1", dict(last, chat_owner="")), {})
        last["mail_results"]["time"] -= 601
        self.assertEqual(mail.reply("Open result 1", last), {})


class Settle(unittest.IsolatedAsyncioTestCase):
    async def test_delayed(self):
        from unittest.mock import AsyncMock, patch
        sb = SimpleNamespace(active_tab_id="a", claimed_tab_id="a")
        old = dict(url=URL, busy=False, elements=[link("Night bus survey A")])
        new = dict(old, elements=[link("Night bus survey B")])
        busy = dict(new, busy=True)
        with patch.object(mail, "snapshot", AsyncMock(side_effect=[old, old, busy, busy, new, new])) as scan:
            self.assertEqual(await mail.settled(sb, old, mail.intent(GOAL)), new)
            self.assertEqual(scan.await_count, 6)

    async def test_timeout_and_tab_change(self):
        from unittest.mock import AsyncMock, patch
        sb = SimpleNamespace(active_tab_id="a", claimed_tab_id="a")
        state = dict(url=URL, busy=True, elements=[])
        with patch.object(mail, "snapshot", AsyncMock(return_value=state)):
            self.assertIsNone(await mail.settled(sb, None, mail.intent(GOAL), timeout=0))
            sb.active_tab_id = "b"
            self.assertIsNone(await mail.settled(sb, None, mail.intent(GOAL)))


if __name__ == "__main__":
    unittest.main()
