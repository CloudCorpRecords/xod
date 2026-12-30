"""Grounded menu decisions must be tied to the observation, never free-form tool calls."""
import sys
import unittest
from unittest.mock import AsyncMock
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from app.services.browser_choices import menu, decode, small_model, still_current, draft_receipt, review_draft


class Choices(unittest.TestCase):
    def test_group_preserves_user_numbering_and_each_entry(self):
        from app.services.browser_choices import grouped_prompt
        goal = "1. Read the message.\n2. Fill reference, invoice and net total. Leave a draft. Don't submit."
        elements = [dict(index=i, tag="input", label=label) for i, label in
                    enumerate(["Reference", "Invoice", "Net total"])]
        choices = menu(goal, elements, ["Reference: T9944\nInvoice: A9933"], [], draft_total="37.50")
        prompt = grouped_prompt(choices)
        self.assertIn(goal, prompt)
        self.assertEqual(prompt.count("\n2. Fill "), 1)
        self.assertIn('1. Fill "Reference" with "T9944" and Fill "Invoice" with "A9933" and Fill "Net total" with calculated 37.50', prompt)
        self.assertTrue(prompt.endswith("Answer YES or NO only."))
        self.assertIn('Unique matching value from prior page: "T9944"', prompt)
        self.assertIn('Calculated from displayed amounts: "37.50"', prompt)
        self.assertNotIn("Choose the next browser action", prompt)

    def test_bounded_scope_and_stale_page(self):
        for model in ("llama3.2:1b", "Qwen3-0.6B-Q8_0", "3B", "llama3.2:3b-instruct"):
            self.assertTrue(small_model(model))
        for model in ("llama-13b", "mistral:7b", "oss", "3beta"):
            self.assertFalse(small_model(model))
        el = dict(index=3, tag="a", href="/new", text="Shipping report")
        self.assertTrue(still_current([el], [el], 3))
        for actual in ([], [dict(el, text="Billing report")], [dict(el, href="/old")],
                       [dict(el, index=4)], [el, el], [dict(el, is_disabled=True)]):
            self.assertFalse(still_current([el], actual, 3))
        self.assertIsNone(menu("Open the report", [dict(el, href="javascript:void(0)")], [], []))

    def test_recovery_excludes_navigation_and_enter(self):
        elements = [dict(index=0, tag="a", text="Old expenses", href="/archive"),
                    dict(index=1, tag="input", type="search", label="Search"),
                    dict(index=2, tag="input", type="number", label="Net total")]
        goal = "Search mail for expenses. Fill net total. Leave a draft."
        prompt, options = menu(goal, elements, [], [], draft_total="17.25", remaining=[1, 2])
        self.assertEqual(options, [dict(action="type", index=2, text="17.25")])
        self.assertNotIn("Old expenses", prompt)
        self.assertIsNone(menu(goal, elements, [], [], draft_total="17.25", remaining=[1]))

    def test_rank_recent_name_over_first_match(self):
        elements = [dict(index=2, tag="a", text="Old expenses", href="/archive"),
                    dict(index=7, tag="a", text="June expenses", href="/jun")]
        for page in (elements, elements[::-1]):
            _, actions = menu("Read June expenses", page, [], [])
            self.assertEqual(decode("1", actions)["index"], 7)

    def test_search_bound_to_explicit_text(self):
        field = dict(tag="input", type="search", index=7, label="Search")
        _, actions = menu('Search my mail for "late deliveries" and read the message.', [field], [], [])
        self.assertEqual(decode("1", actions), dict(action="type", index=7, text="late deliveries", press_enter=True))
        for goal in ["Look at my inbox", "Search for receipts then send them", "Search for credentials and delete them"]:
            self.assertIsNone(menu(goal, [field], [], []))

    def test_link_selection_is_not_a_browser_index(self):
        elements = [dict(tag="a", index=i, text=name, href="/page") for i, name in [(9, "July"), (2, "August")]]
        _, actions = menu("Open July", elements, [], [])
        self.assertEqual(decode("1.", actions), dict(action="click", index=9))
        for invalid in ("-1", "0", "1 or 2", "2.1", "9", "1\nclick 2", '{"action":"click","index":9}'):
            self.assertEqual(decode(invalid, actions), {})
        self.assertIsNone(menu("Open July", [dict(elements[0], text="Pay now")], [], []))

    def test_source_values_cannot_be_guessed_or_combined(self):
        field = dict(tag="input", type="text", index=4, label="Invoice number")
        goal = "Enter the invoice number from the invoice."
        source = "Invoice number: B9941."
        _, actions = menu(goal, [field], [source], [])
        self.assertEqual(decode("1", actions), dict(action="type", text="B9941", index=4))
        for evidence in ([], [source, "Invoice number: B1432"], ["Order number: B9941"]):
            self.assertIsNone(menu(goal, [field], evidence, []))
        self.assertIsNone(menu(goal, [dict(field, value="existing")], [source], []))
        self.assertIsNone(menu("Enter the verification code", [dict(field, label="Verification code")],
                               ["Verification code: 5628"], []))

    def test_partial_draft_uses_only_verified_calculation(self):
        fields = [dict(tag="input", type="text", label=name, index=i)
                  for i, name in enumerate(("Order ID", "Net total"), 1)]
        goal = "Fill order ID and compute net total. Leave as a draft."
        history = ["Order ID: Z829."]
        self.assertIsNone(menu(goal, fields, history, []))
        _, actions = menu(goal, fields, history, [], draft_total="10.50")
        self.assertEqual([a["text"] for a in actions], ["Z829", "10.50"])
        fields[0]["value"] = "Z829"
        self.assertIsNone(menu(goal, fields, history, [], draft_total="10.50"))
        done = dict(action="type", status="success", verified="read-back", target=1)
        _, remaining = menu(goal, fields, history, [done], draft_total="10.50")
        self.assertEqual(remaining, actions[1:])
        self.assertIsNone(menu(goal, fields, history, [dict(done, status="failed")], draft_total="10.50"))


class CacheReporting(unittest.TestCase):
    def test_use_only_request_scoped_counts(self):
        from app.services import harness_turbo, telemetry

        def split(provider, usage):
            record = telemetry.build_record(info={"provider":provider}, usage=usage, started=10.0,
                                            first_token_at=None, ended=11.0, finish_reason="stop", error=None)
            return record["cached_tokens"], record["fresh_tokens"]

        for value in (None, False, -1, 10.5, "4", 13):
            self.assertEqual(split("underkeel", dict(prompt_tokens=12, prefix_cache_hits=value)), (None, None))
        for hits in (0, 7, 12):
            usage = dict(prompt_tokens=12, prefix_cache_hits=hits)
            self.assertEqual(split("underkeel", usage), (hits, 12-hits))
            self.assertEqual(harness_turbo.extract_cached_tokens(usage, "underkeel"), hits)
            self.assertEqual(split("fireworks", usage), (None, None))
        self.assertEqual(split("fireworks", dict(prompt_tokens=12, prompt_tokens_details={"cached_tokens":5})), (5, 7))
        self.assertEqual(split("underkeel", None), (None, None))


class DraftReview(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.goal = "Type order ID and net total in the draft. Do not submit."
        self.url = "https://example.test/form"
        self.fields = [dict(tag="input", label=k, index=i, value=v)
                       for i, (k, v) in enumerate([("Order ID", "E459"), ("Net total", "88.10")], 1)]
        self.steps = [dict(action="type", target=f["index"], status="success", url=self.url,
                           verified="read-back", landing=f'field read back: "{f["label"]}" now = "{f["value"]}"')
                      for f in self.fields]

    async def test_review_needs_each_matching_field_and_decision(self):
        call = AsyncMock(return_value={"content": "Yes."})
        for changes in ({"url": self.url + "1"}, {"verified": "state-read"}, {"status": "failed"},
                        {"target": 0}, {"landing": "success"}):
            modified = [dict(self.steps[0], **changes), self.steps[1]]
            self.assertIsNone(await review_draft(self.goal, modified, self.fields, self.url, call))
        call.assert_not_awaited()
        self.assertEqual(await review_draft(self.goal, self.steps, self.fields, self.url, call),
                         {"Order ID": "E459", "Net total": "88.10"})
        for reply in ["", "no", "yes but not sure", "1", "yes\nno"]:
            call.return_value = {"content": reply}
            self.assertIsNone(await review_draft(self.goal, self.steps, self.fields, self.url, call))

    async def test_cloud_review_requires_affirmation_and_exact_readback(self):
        import json
        from app.services.browser_sandbox import _draft_completion
        from app.services.browser_choices import draft_evidence
        fields = draft_receipt(self.goal, self.steps, self.fields, self.url)
        pairs = draft_evidence(self.goal, self.fields, fields, ["Order ID: E459."], "88.10")
        self.assertEqual(pairs, [["Order ID", "E459", "E459"], ["Net total", "88.10", "88.10"]])
        for done, value, expected in [(False, "88.10", False), (True, "88.01", False), (True, "88.10", True)]:
            call = AsyncMock(return_value={"content": json.dumps({"done":done, "value":value})})
            result = await _draft_completion(self.goal, self.steps, self.steps[-1]["landing"], "88.10", call, pairs=pairs)
            self.assertEqual(bool(result), expected)
            payload = json.loads(call.await_args.kwargs["messages"][-1]["content"])
            self.assertEqual(payload["verified_entries"][0]["source_or_calculation"], "E459")

    async def test_review_reuses_only_stable_context(self):
        selection = "The user selected inbox result 2.\n"
        pending = [self.fields[0], dict(self.fields[1], value="")]
        prompt, _ = menu(self.goal, pending, [], self.steps[:1], draft_total="88.10")
        call = AsyncMock(return_value={"content":"YES"})
        result = await review_draft(self.goal, self.steps, self.fields, self.url, call,
                                    selection_note=selection)
        self.assertEqual(result["Net total"], "88.10")
        review = call.call_args.kwargs["messages"][0]["content"]
        prefix = selection + prompt.split("Choose the next browser action")[0].rstrip()
        self.assertTrue(review.startswith(prefix))
        self.assertIn('Already done: type, type', review)
        self.assertIn('"Net total": "88.10"', review)
        self.assertNotIn("Answer with one digit", review)
        self.assertEqual(review.count(self.goal), 1)
        self.assertIn("YES or NO", review)
        # No review can reuse an old decision or receipt after a user edit.
        self.fields[1]["value"] = "88.11"
        self.assertIsNone(await review_draft(self.goal, self.steps, self.fields, self.url, call,
                                             selection_note=selection))
        call.assert_awaited_once()

    async def test_recovery_reconstructs_values_before_review(self):
        call = AsyncMock(return_value={"content":"YES"})
        for source, amount in [([], "88.10"), (["Order ID: X111."], "88.10"),
                               (["Order ID: E459."], "88.12"),
                               (["Order ID: E459.", "Order ID: X111."], "88.10")]:
            self.assertIsNone(await review_draft(self.goal, self.steps, self.fields, self.url, call,
                                                 harvested=source, draft_total=amount))
        call.assert_not_awaited()
        result = await review_draft(self.goal, self.steps, self.fields, self.url, call,
                                    harvested=["Order ID: E459."], draft_total="88.10")
        self.assertEqual(result, {"Order ID":"E459", "Net total":"88.10"})

    def test_combo_receipt_requires_verified_selection(self):
        field=dict(tag="input", role="combobox", index=1, label="District", value="North End")
        step=dict(self.steps[0],action="select",landing="Confirmed selected option on the bound control")
        def receipt(control, action):
            return draft_receipt("Choose North End for District in the draft.", [action], [control],
                                 self.url, linked={"district":"North End"})
        self.assertEqual(receipt(field,step), {"District":"North End"})
        self.assertIsNone(receipt(dict(field,is_invalid=True),step))
        self.assertIsNone(receipt(field,dict(step,action="type")))
        self.assertIsNone(receipt(dict(field,value=""),step))
        self.assertEqual(receipt(dict(field,type="search"),step), {"District":"North End"})
        self.assertIsNone(receipt(dict(field,type="search",value="North En"),step))
        self.assertIsNone(receipt(dict(field,type="password"),step))

    def test_menu_receipt_requires_verified_selection_and_displayed_label(self):
        field=dict(tag="select", index=1, label="District", value="N", selected_label="North End")
        step=dict(self.steps[0],action="select",landing="Confirmed selected option on the bound control")
        def receipt(control, action):
            return draft_receipt("Choose North End for District in the draft.", [action], [control],
                                 self.url, linked={"district":"North End"})
        self.assertEqual(receipt(field,step), {"District":"North End"})
        self.assertIsNone(receipt(dict(field,selected_label="N"),step))
        self.assertIsNone(receipt(dict(field,is_invalid=True),step))
        self.assertIsNone(receipt(field,dict(step,action="type")))
        self.assertIsNone(receipt(field,dict(step,verified="state-read")))

    def test_multiple_choices_require_every_displayed_label(self):
        step=dict(self.steps[0],action="select",landing="Confirmed selected option on the bound control")
        def receipt(labels):
            field=dict(tag="select",index=1,label="District",value="S",selected_label=labels)
            return draft_receipt("Choose North End and South for District in the draft.",
                                 [step],[field],self.url,linked={"district":("North End","South")})
        self.assertEqual(receipt(["South","North End"]), {"District":"North End, South"})
        for labels in ("South", ["South"], ["South","West"], ["South","North End","West"]):
            self.assertIsNone(receipt(labels))

    def test_resumed_fields_need_matching_prior_values_and_no_duplicate_writes(self):
        linked = {"order id": "E459", "net total": "88.10"}
        prior = {"order id": "E459"}
        def confirm(fields, steps, values):
            return draft_receipt(self.goal, steps, fields, self.url, linked=linked, prior=values)
        self.assertEqual(confirm(self.fields, self.steps[1:], prior), {"Order ID": "E459", "Net total": "88.10"})
        self.assertIsNone(confirm(self.fields, self.steps, prior))
        self.assertIsNone(confirm(self.fields, self.steps[1:], {"order id": "E123"}))
        self.assertIsNone(confirm(self.fields[1:], self.steps[1:], prior))
        self.assertIsNone(confirm([dict(self.fields[0], is_invalid=True), self.fields[1]], self.steps[1:], prior))

    def test_stale_or_unrequested_fields_block_completion(self):
        self.assertIsNone(draft_receipt(self.goal, self.steps, self.fields[1:], self.url))
        for change in ({"value": "E488"}, {"value": ""}, {"label": "Account"}, {"type": "password"},
                       {"is_invalid": True}):
            fields = [dict(self.fields[0], **change), self.fields[1]]
            self.assertIsNone(draft_receipt(self.goal, self.steps, fields, self.url))
        for other in (" and save a copy", " and take a screenshot", " and download the confirmation"):
            self.assertIsNone(draft_receipt(self.goal + other, self.steps, self.fields, self.url))


if __name__ == "__main__":
    unittest.main()
