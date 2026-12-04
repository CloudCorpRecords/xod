#!/usr/bin/env python3
"""Partner Grok Bot walk tests (partner/grokbot_ax.py).

The Partner half of the corrected Grokbot mechanism (the owner,
2026-12-02 21:11 PT): when the Partner build carries this walk it
advertises grokbot_surface and serves reads + presses of Bible's
cards in the Grok Bot app (com.anysphere.sand); every decision
stays in Xod. Covered here, in the FakeAx style of
run_partner_ax_test.py: the three screenshot cards identified with
the right kinds and buttons, card ids identical to Xod's own walk
(the two hands must agree on a card), Discard never picked — not
even alone — a slider card flagged in a carousel, and press_by_id
re-picking at press time (a drifted expected button refuses).

Run from anywhere: python3 tests/partner/run_partner_grokbot_ax_test.py
"""
import sys
from pathlib import Path

HERE = Path(__file__).resolve()
sys.path.insert(0, str(HERE.parents[2]))            # repo root (for app.*)
sys.path.insert(0, str(HERE.parents[2] / "partner"))

FAIL = 0


def check(cond, msg):
    global FAIL
    if cond:
        print("  PASS", msg)
    else:
        FAIL += 1
        print("  FAIL", msg)


class El:
    def __init__(self, role, label=None, children=()):
        self.role, self.label = role, label
        self.desc = None    # AXDescription when it differs from the label
        self.value = None   # AXValue when set (a filled field)
        self.kids = list(children)
        for c in self.kids:
            c.parent = self
        self.parent = None


def T(text):
    return El("AXStaticText", text)


def B(label):
    return El("AXButton", label)


def G(*kids):
    return El("AXGroup", None, kids)


class FakeAx:
    """The partner_ax bridge shape: attr / create / perform."""

    def __init__(self, window):
        self.window = window
        self.app = El("AXApplication", "Grok Bot", [window])
        window.parent = self.app
        self.pressed = []

    def create_app(self, pid):
        return self.app

    def attr(self, el, name):
        if name == "AXRole":
            return el.role
        if name == "AXDescription" and el.desc is not None:
            return el.desc
        if name == "AXValue" and el.value is not None:
            return el.value
        if name in ("AXTitle", "AXDescription", "AXValue"):
            return el.label
        if name == "AXChildren":
            return list(el.kids)
        if name == "AXParent":
            return el.parent
        if name == "AXWindows":
            return [self.window] if el is self.app else None
        if name == "AXFocusedWindow":
            return self.window if el is self.app else None
        return None

    def set_frontmost(self, app):
        return None

    def perform(self, el, action):
        self.pressed.append(el.label)
        return 0

    def set_attr(self, el, name, value):
        if name == "AXValue":
            el.value = value
        return None


RASCHKA_CONTEXT = "Reply to Sebastian Raschka on RSI:"
RASCHKA_SOURCE = ("The one issue I have with RSI discussion is that it "
                  "assumes once someone reached RSI, it's game over for "
                  "the other labs.")
RASCHKA_TEXT = ('the measurement problem seems like the hard part. how '
                'would anyone outside a lab tell whether a model-improved '
                'model beat what ai-assisted engineers would have shipped '
                'with the same compute? without that baseline, "we hit '
                'rsi" is just a claim.')
RL_TEXT = ("part 2 of learning RL without a phd. in async RL the model "
           "writing answers and the one being trained drift apart, so "
           "their logprobs don't match. most fixes patch the numbers "
           "after the fact. this one changes the forward pass so you "
           "take the gradient of the sampler itself. what does it cost?")
RL_LINK = "https://x.com/natolambert/status/2127933521616400554"
MAIL_BODY = ("Hey, this is a test email from Bible to check the approval "
             "card.\n\nIf you're reading this in your inbox, pressing "
             "Send worked.\n\n- Cloud")
BATCH_LINE = ("Here are 6 cards: 3 posts that quote someone else's post "
              "and 3 replies. Tap Post or Reply on each one you want. "
              "If you post all 6, you'll be at 16 for the day.")


def raschka_card():
    return G(T(RASCHKA_CONTEXT), T("Sebastian Raschka"), T("@rasbt"),
             T("2h"), T(RASCHKA_SOURCE), T("Replying to @rasbt"),
             T(RASCHKA_TEXT), B("Discard"), B("Reply"))


def rl_card():
    return G(T("Post"), T("@Cloudtheboi"), T(RL_TEXT), T(RL_LINK),
             B("Discard"), B("Post"))


def mail_card():
    return G(T("Mail"), T("Test from Bible"),
             T("From cloudtheboy@gmail.com"), T("To cloudtheboy@gmail.com"),
             T(MAIL_BODY), B("Discard"), B("Send"))


import grokbot_ax  # noqa: E402
from app.services import grokbot_app  # noqa: E402 — for the shared card id

print("== scan: the three screenshot cards ==")
win = El("AXWindow", "Grok Bot",
         [G(T(BATCH_LINE), raschka_card(), rl_card(), mail_card())])
ax = FakeAx(win)
walk = grokbot_ax.GrokWalk(ax, lambda m: None, pid_of=lambda: 777)
out = walk.scan()
check(out["running"] is True, "the app reads as running")
check(out["batch_total"] == 16, "the batch counter line is read (16)")
cards = {c["kind"]: c for c in out["cards"]}
check(set(cards) == {"reply", "quote_post", "email"},
      "reply, quote_post and email cards identified")
check(cards["reply"]["button"] == "Reply", "reply card picks Reply")
check(cards["reply"]["text"] == RASCHKA_TEXT, "reply text word for word")
check(cards["quote_post"]["button"] == "Post", "quote card picks Post")
check((cards["quote_post"]["source"] or {}).get("url") == RL_LINK,
      "the quoted link rides the quote card")
check(cards["email"]["button"] == "Send", "mail card picks Send")
check((cards["email"]["email"] or {}).get("subject") == "Test from Bible",
      "mail subject extracted")

print("== the two hands agree on a card's id ==")
check(cards["reply"]["card_id"] == grokbot_app._card_id(
    "reply", RASCHKA_CONTEXT, RASCHKA_TEXT, ""),
    "reply card id matches Xod's own walk")
check(cards["quote_post"]["card_id"] == grokbot_app._card_id(
    "quote_post", "", RL_TEXT, RL_LINK),
    "quote card id matches Xod's own walk")

print("== Discard is never picked ==")
check(grokbot_ax._pick_grokbot_button(["Discard"]) is None,
      "a lone Discard picks nothing")
check(grokbot_ax._pick_grokbot_button(["Discard", "Next"]) is None,
      "Discard + Next picks nothing")
lonely = G(T(RASCHKA_CONTEXT), T("Sebastian Raschka"), T("@rasbt"),
           T("2h"), T(RASCHKA_SOURCE), T("Replying to @rasbt"),
           T(RASCHKA_TEXT), B("Discard"))
ax2 = FakeAx(El("AXWindow", "Grok Bot", [lonely]))
out2 = grokbot_ax.GrokWalk(ax2, lambda m: None, pid_of=lambda: 777).scan()
check(out2["cards"] == [], "a Discard-only group is not a card at all")

print("== carousel: the card behind the front is the slider ==")
front = G(T("Reply to Someone on Focus:"), T("Someone"), T("@someone"),
          T("1h"), T("a source post about focus"), T("Replying to @someone"),
          T("a front card reply"), B("Discard"), B("Reply"))
carousel = G(front, raschka_card(), B("Next"))
ax3 = FakeAx(El("AXWindow", "Grok Bot", [carousel]))
out3 = grokbot_ax.GrokWalk(ax3, lambda m: None, pid_of=lambda: 777).scan()
sliders = [c for c in out3["cards"] if c["slider"]]
check(len(sliders) == 1
      and sliders[0]["context_label"] == RASCHKA_CONTEXT,
      "exactly the rear card is flagged slider")

print("== press_by_id: re-picked at press time, drift refuses ==")
ax4 = FakeAx(El("AXWindow", "Grok Bot", [raschka_card()]))
walk4 = grokbot_ax.GrokWalk(ax4, lambda m: None, pid_of=lambda: 777)
cid = walk4.scan()["cards"][0]["card_id"]
r = walk4.press_by_id(cid, expected_button="Post")
check(r["pressed"] is False and ax4.pressed == [],
      "an expected button that no longer matches refuses the press")
r = walk4.press_by_id(cid, expected_button="Reply")
check(r["pressed"] is True and ax4.pressed == ["Reply"],
      "the matching press lands on Reply and only Reply")
r = walk4.press_by_id("grokbot-nope", expected_button="Reply")
check(r["pressed"] is False, "an unknown card id presses nothing")

PROMPT_A_SUB = "Post a reply in the X (default) MCP server"
PROMPT_B_SUB = ("Draft reply to @JayAlammar's NeurIPS research-questions "
                "thread as an X (default) approval card")
PROMPT_TITLE = "Allow Bible to send from X (default)?"


def prompt_a():
    return G(T("X (default)"), T(PROMPT_TITLE), T(PROMPT_A_SUB),
             B("Deny"), B("Always allow"), B("Allow once"))


def prompt_b():
    return G(T(PROMPT_TITLE), T(PROMPT_B_SUB),
             B("Deny"), B("Always allow"), B("Allow once"))


print("== tool-permission prompts: both shapes read, ids agree ==")
ax6 = FakeAx(El("AXWindow", "Grok Bot", [prompt_a()]))
out6 = grokbot_ax.GrokWalk(ax6, lambda m: None, pid_of=lambda: 777).scan()
check(len(out6["prompts"]) == 1, "shape (a) prompt detected")
p = out6["prompts"][0]
check(p["tool"] == "X (default)" and p["title"] == PROMPT_TITLE
      and p["subtitle"] == PROMPT_A_SUB,
      "shape (a): tool, title and subtitle read")
check(p["prompt_id"] == grokbot_ax._prompt_id("X (default)", PROMPT_A_SUB)
      == grokbot_app._prompt_id("X (default)", PROMPT_A_SUB),
      "prompt id matches Xod's own walk")
ax7 = FakeAx(El("AXWindow", "Grok Bot", [prompt_b()]))
out7 = grokbot_ax.GrokWalk(ax7, lambda m: None, pid_of=lambda: 777).scan()
check(len(out7["prompts"]) == 1
      and out7["prompts"][0]["subtitle"] == PROMPT_B_SUB,
      "shape (b) prompt detected with its draft-reply subtitle")
check(out7["cards"] == [], "a prompt is not a card")

print("== an unknown tool's prompt is not eligible ==")
unknown = G(T("Allow Bible to send from SomeTool (default)?"),
            T("Post a reply in the SomeTool (default) MCP server"),
            B("Deny"), B("Always allow"), B("Allow once"))
ax8 = FakeAx(El("AXWindow", "Grok Bot", [unknown]))
walk8 = grokbot_ax.GrokWalk(ax8, lambda m: None, pid_of=lambda: 777)
out8 = walk8.scan()
check(out8["prompts"] == [], "an unlisted tool's prompt is never offered")
r = walk8.press_prompt_by_id("grokbot-perm-nope")
check(r["pressed"] is False and ax8.pressed == [],
      "an unknown prompt id presses nothing")

print("== press_prompt_by_id: Always allow and only Always allow ==")
ax9 = FakeAx(El("AXWindow", "Grok Bot", [prompt_b()]))
walk9 = grokbot_ax.GrokWalk(ax9, lambda m: None, pid_of=lambda: 777)
pid9 = walk9.scan()["prompts"][0]["prompt_id"]
r = walk9.press_prompt_by_id(pid9)
check(r["pressed"] is True and r["button"] == "Always allow"
      and ax9.pressed == ["Always allow"],
      "the grant lands on Always allow; Deny and Allow once untouched")

print("== prompt in front of a card: both listed, card unchanged ==")
ax10 = FakeAx(El("AXWindow", "Grok Bot", [G(prompt_b(), raschka_card())]))
out10 = grokbot_ax.GrokWalk(ax10, lambda m: None, pid_of=lambda: 777).scan()
check(len(out10["prompts"]) == 1 and len(out10["cards"]) == 1
      and out10["cards"][0]["button"] == "Reply",
      "the prompt and the card behind it are both read")

print("== a quote card with no Post button: unpressable, not a card ==")
TORL_TEXT = ("grade the answer, not the stumbles. ToRL tried a -0.5 "
             "penalty for tool calls whose code won't run, on top of "
             "+1/-1 for the final answer. it didn't help.")
TORL_LINK = "https://x.com/cwolferesearch/status/2127933521616400555"
torl = G(T("Post"), T("@Cloudtheboi"), T(TORL_TEXT), T(TORL_LINK),
         B("Discard"))
ax11 = FakeAx(El("AXWindow", "Grok Bot", [torl]))
out11 = grokbot_ax.GrokWalk(ax11, lambda m: None, pid_of=lambda: 777).scan()
check(out11["cards"] == [], "the buttonless quote card is not a card")
check(len(out11["unpressables"]) == 1
      and out11["unpressables"][0]["text"] == TORL_TEXT
      and out11["unpressables"][0]["kind"] == "quote_post",
      "it is listed unpressable with its text, as a quote post")

DUMMY_PIN = "TESTPIN-49381267"   # test-only dummy; scans must never carry it


def secret_card(field_label="CHAT_PIN", heading="X Chat PIN"):
    field = El("AXTextField", field_label)
    field.value = ""
    card = G(T("Secrets"), T(heading),
             T("Unlocks your encrypted X DMs so I can draft the message to Max."),
             T(field_label), field, B("Submit"))
    return card, field


print("== secrets card: read with name and id only, filled on request ==")
card_s, field_s = secret_card()
ax12 = FakeAx(El("AXWindow", "Grok Bot", [card_s]))
walk12 = grokbot_ax.GrokWalk(ax12, lambda m: None, pid_of=lambda: 777)
out12 = walk12.scan()
check(len(out12["secrets"]) == 1, "the CHAT_PIN secrets card is detected")
s = out12["secrets"][0]
check(s["name"] == "CHAT_PIN" and s["title"] == "X Chat PIN"
      and s["app"] == "X",
      "the scan carries the secret's name, title and app")
check(s["secret_id"] == grokbot_ax._secret_id("CHAT_PIN", "X Chat PIN")
      == grokbot_app._secret_id("CHAT_PIN", "X Chat PIN"),
      "secret id matches Xod's own walk")
import json as _json  # noqa: E402
check(DUMMY_PIN not in _json.dumps(out12) and out12["cards"] == [],
      "a secrets card is not a card, and no value rides the scan")
r = walk12.fill_secret_by_id(s["secret_id"], DUMMY_PIN)
check(r["filled"] is True and r["button"] == "Submit"
      and ax12.pressed == ["Submit"],
      "the fill sets the field and presses Submit, nothing else")
check(field_s.value == DUMMY_PIN, "the field holds the filled value")
check(DUMMY_PIN not in _json.dumps(r),
      "the fill answer never echoes the value")

print("== an unknown secret card is never filled ==")
card_u, field_u = secret_card("SOME_CODE", "Some Code")
ax13 = FakeAx(El("AXWindow", "Grok Bot", [card_u]))
walk13 = grokbot_ax.GrokWalk(ax13, lambda m: None, pid_of=lambda: 777)
out13 = walk13.scan()
check(len(out13["secrets"]) == 1 and out13["secrets"][0]["name"] is None,
      "the unknown secret is listed with name None for Xod to log")
r = walk13.fill_secret_by_id(out13["secrets"][0]["secret_id"], DUMMY_PIN)
check(r["filled"] is False and ax13.pressed == [] and field_u.value == "",
      "an unknown secret is never filled and never submitted")
r = walk13.fill_secret_by_id("grokbot-secret-nope", DUMMY_PIN)
check(r["filled"] is False and ax13.pressed == [],
      "an unknown secret id fills nothing")

print("== no app, no cards ==")
ax5 = FakeAx(El("AXWindow", "Grok Bot", []))
out5 = grokbot_ax.GrokWalk(ax5, lambda m: None, pid_of=lambda: None).scan()
check(out5["running"] is False and out5["cards"] == [],
      "Grok Bot not running reads as not running")

print()
print("FAILED" if FAIL else "ALL PASS", f"({FAIL} failures)")
sys.exit(1 if FAIL else 0)
