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

print("== no app, no cards ==")
ax5 = FakeAx(El("AXWindow", "Grok Bot", []))
out5 = grokbot_ax.GrokWalk(ax5, lambda m: None, pid_of=lambda: None).scan()
check(out5["running"] is False and out5["cards"] == [],
      "Grok Bot not running reads as not running")

print()
print("FAILED" if FAIL else "ALL PASS", f"({FAIL} failures)")
sys.exit(1 if FAIL else 0)
