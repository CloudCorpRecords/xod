#!/usr/bin/env python3
"""Grok Bot presser surface tests (services/grokbot_app.py).

The corrected mechanism (the owner, 2026-12-02 21:11 PT): Xod presses
Bible's cards in the Grok Bot app itself, like it presses Muse's
cards — no bridge, no Grok execution. These tests fake the AX layer
in the FakeAX shape of the muse_app / muse_options suites and cover:
the three screenshot cards (Raschka reply, RL quote post, Mail
Send), the picker (Discard never an approve, body-text buttons
filtered), Turbo Mode (a slider reply card pressed as Reply with a
turbo_auto_reply decision), the gates (a postcheck block and a full
thread cap both leave the card standing, unpressed, logged), the
queue rules (expired / stuck cards stepped over, the rest of the
queue still worked), read-back (a press counts only when the
window shows the flip), and the Partner hand (delegated scan +
press + read-back through partner_client's Grok Bot routes).

Run: python3 tests/smoke/run_grokbot_app_test.py
"""
import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
TEST_TMP = Path(tempfile.mkdtemp(prefix="xod-grokbot-app-test-"))
os.environ["XOD_CONFIG_HOME"] = str(TEST_TMP / "config")
os.environ["XOD_DATA_DIR"] = str(TEST_TMP / "data")

FAIL = 0


def check(cond, msg):
    global FAIL
    if cond:
        print("  PASS", msg)
    else:
        FAIL += 1
        print("  FAIL", msg)


# ---------------------------------------------------------------- fakes
class El:
    """One fake accessibility element, muse_options-suite shape."""

    def __init__(self, role, label=None, children=()):
        self.role, self.label = role, label
        self.desc = None    # AXDescription when it differs from the label
        self.value = None   # AXValue when it differs from the label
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


class FakeAX:
    """Injectable AX bridge: attr / perform over the El tree, with a
    press hook so a fixture can flip its card the way the real app
    does (buttons leave, a Posted / Replied status arrives)."""

    def __init__(self, root):
        self.root = root
        self.pressed = []
        self.on_press = None

    def trusted(self):
        return True

    def create_app(self, pid):
        return self.root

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
        return None

    def perform(self, el, action):
        self.pressed.append(el)
        if self.on_press:
            self.on_press(self, el)
        return 0


def flip_to(status_text):
    """A press hook: the pressed button's card group loses its
    buttons and gains the status line, like the real app."""
    def hook(ax, el):
        card = el.parent
        card.kids = [c for c in card.kids if c.role != "AXButton"]
        card.kids.append(T(status_text))
        for c in card.kids:
            c.parent = card
    return hook


# ---------------------------------------------------------------- fixtures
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


def window(*kids):
    return El("AXWindow", "Grok Bot", kids)


# ---------------------------------------------------------------- setup
from app.services import grokbot_app, grokbot_approvals as gate, muse_app  # noqa: E402
from app.services.storage import set_setting  # noqa: E402

grokbot_app.READBACK_DELAY = 0
set_setting("muse_auto_approve", "always")
set_setting("muse_review_mode", "act")   # the shipped default: the stamp allows
set_setting("grokbot_identity", "@Cloudtheboi")
gate._postcheck_fn = lambda text: (  # noqa: E731 — hermetic privacy gate
    (False, "blocked phrase: planned parenthood")
    if "planned parenthood" in text.casefold() else (True, "PASS"))


def reset():
    try:
        gate.log_path().unlink()
    except FileNotFoundError:
        pass
    set_setting("muse_pending_presses", "[]")   # the shared intent journal
    muse_app._state["reviews"].clear()
    muse_app._state["pressed_ids"].clear()
    for k in ("seen", "pressed", "verified", "held", "gate_blocked", "turbo"):
        grokbot_app._state[k] = 0
    for k in ("pressed_ids", "verified_ids", "shell_seen", "logged_ids"):
        grokbot_app._state[k] = set()
    grokbot_app._state["last"] = None
    grokbot_app._partner_ok_fn = None
    grokbot_app._pid_fn = None


def by_kind(entries, kind):
    return [e for e in entries if e["kind"] == kind]


print("== the picker: Discard is never an approve ==")
check(grokbot_app._pick_grokbot_button(["Discard"]) is None,
      "a lone Discard picks nothing")
check(grokbot_app._pick_grokbot_button(["Discard", "Next"]) is None,
      "Discard + a nav button picks nothing")
check(grokbot_app._pick_grokbot_button(["Discard", "Reply"]) == "Reply",
      "Reply picked beside Discard")
check(grokbot_app._pick_grokbot_button(["Discard", "Post"]) == "Post",
      "Post picked beside Discard")
check(grokbot_app._pick_grokbot_button(["Discard", "Send"]) == "Send",
      "Send picked beside Discard")
long_body = "x" * 120
check(grokbot_app._pick_grokbot_button(["Discard", long_body, "Reply"]) == "Reply",
      "a body-text button is filtered like the Muse picker fix")

print("== the Raschka reply card: identified, gated, pressed, verified ==")
reset()
ax = FakeAX(window(G(T(BATCH_LINE), raschka_card())))
ax.on_press = flip_to("Replied to @rasbt")
entries = grokbot_app.scan_tree(ax, ax.root)
check(len(by_kind(entries, "reply")) == 1, "one reply card identified")
e = by_kind(entries, "reply")[0]
check(e["button"] == "Reply", "the primary verb is Reply")
check(e["raw"]["text"] == RASCHKA_TEXT, "proposed text extracted word for word")
check(e["raw"]["context_label"] == RASCHKA_CONTEXT, "context label extracted")
check((e["raw"]["source"] or {}).get("handle") == "@rasbt",
      "source handle extracted")
check(e["batch_total"] == 16, "the batch's daily counter line is read (16)")
check(e["pressed"] and e["verified"], "pressed and verified on the flip")
check("Replied to @rasbt" in e["readback"], "read-back names the flip")
rows = gate.read_decisions()
check(any(r["decision"] == "tap_reply" for r in rows), "tap_reply logged")
ver = [r for r in rows if r["decision"] == "verified"]
check(len(ver) == 1 and ver[0].get("readback_url", "").startswith("grokbot://card/"),
      "the verified row carries the window read-back proof")
gate_card = grokbot_app._gate_card(e["raw"])
check(gate.thread_cap_reached(gate_card, rows) is False,
      "one verified reply does not trip the cap of 2")

print("== the RL quote-post card: Post, link kept with the card ==")
reset()
ax = FakeAX(window(rl_card()))
ax.on_press = flip_to("Posted")
entries = grokbot_app.scan_tree(ax, ax.root)
e = by_kind(entries, "quote_post")[0]
check(e["button"] == "Post", "the primary verb is Post")
check(e["raw"]["text"] == RL_TEXT, "quote text extracted word for word")
check((e["raw"]["source"] or {}).get("url") == RL_LINK,
      "the quoted link rides the card (effective text carries it)")
check(e["pressed"] and e["verified"], "pressed and verified on Posted")
check(any(r["decision"] == "tap_post" for r in gate.read_decisions()),
      "tap_post logged")

print("== the Mail card: Send, and the social gate never sees it ==")
reset()
ax = FakeAX(window(mail_card()))
ax.on_press = flip_to("Sent")
entries = grokbot_app.scan_tree(ax, ax.root)
e = by_kind(entries, "email")[0]
check(e["button"] == "Send", "the primary verb is Send")
mail = e["raw"]["email"] or {}
check(mail.get("from") == "cloudtheboy@gmail.com"
      and mail.get("to") == "cloudtheboy@gmail.com",
      "From / To extracted from the card")
check(mail.get("subject") == "Test from Bible", "subject extracted")
check(mail.get("body") == MAIL_BODY, "body extracted word for word")
check(e["pressed"] and e["verified"], "pressed and verified")
check(gate.read_decisions() == [], "no social-gate rows for an email card")

print("== Turbo Mode: a slider reply card is hit as Reply, no slide ==")
reset()
front = G(T("Reply to Someone on Focus:"), T("Someone"), T("@someone"),
          T("1h"), T("a source post about focus"), T("Replying to @someone"),
          T("a front card reply"), B("Discard"), B("Reply"))
carousel = G(front, raschka_card(), B("Next"))
ax = FakeAX(window(carousel))
ax.on_press = flip_to("Replied to @rasbt")
entries = grokbot_app.scan_tree(ax, ax.root)
slider = [e for e in entries if e["raw"].get("slider")]
check(len(slider) == 1 and slider[0]["raw"]["context_label"] == RASCHKA_CONTEXT,
      "the card behind the front of the carousel is the slider card")
check(slider[0]["pressed"] and slider[0].get("turbo"),
      "the slider card was pressed as Reply automatically")
check(any(r["decision"] == "turbo_auto_reply" for r in gate.read_decisions()),
      "turbo_auto_reply logged for the slider press")
front_e = [e for e in entries if not e["raw"].get("slider")][0]
check(front_e["pressed"] and not front_e.get("turbo"),
      "the front card pressed normally, not as turbo")

print("== gate block: the card is left standing, unpressed, logged ==")
reset()
bad = G(T("Reply to Someone on Health:"), T("Someone"), T("@someone"),
        T("1h"), T("a source post"), T("Replying to @someone"),
        T("you should check planned parenthood for that"),
        B("Discard"), B("Reply"))
ax = FakeAX(window(bad))
entries = grokbot_app.scan_tree(ax, ax.root)
e = entries[0]
check(e["queue_class"] == "gate_blocked", "the blocked card is classified")
check(not e["pressed"] and ax.pressed == [], "nothing was pressed")
check("privacy gate" in e["reason"], "the block reason names the privacy gate")
check(any(r["decision"] == "gate_block" for r in gate.read_decisions()),
      "gate_block logged")

print("== thread cap: two verified replies in, the third is held ==")
reset()
for _ in range(2):
    ax = FakeAX(window(raschka_card()))
    ax.on_press = flip_to("Replied to @rasbt")
    grokbot_app.scan_tree(ax, ax.root)
    set_setting("muse_pending_presses", "[]")   # a new showing of the same card
    grokbot_app._state["pressed_ids"] = set()
    grokbot_app._state["verified_ids"] = set()
ax = FakeAX(window(raschka_card()))
entries = grokbot_app.scan_tree(ax, ax.root)
e = entries[0]
check(e["queue_class"] == "gate_blocked" and "thread reply cap" in e["reason"],
      "the third reply to the same person in the thread is gate-blocked")
check(ax.pressed == [], "the capped card was not pressed")

print("== the queue: expired and stuck cards stepped over, work goes on ==")
reset()
expired = G(T(RASCHKA_CONTEXT), T("Sebastian Raschka"), T("@rasbt"),
            T("2h"), T(RASCHKA_SOURCE), T("Replying to @rasbt"),
            T(RASCHKA_TEXT), T("This approval has expired"),
            B("Discard"), B("Reply"))
shell = G(T("Reply to Later Person on Patience:"), T("Later Person"),
          T("@later"), T("3h"), T("a source post with no controls yet"),
          T("Replying to @later"), T("a reply that cannot be pressed yet"))
ax = FakeAX(window(G(expired, shell, rl_card())))
ax.on_press = flip_to("Posted")
entries = grokbot_app.scan_tree(ax, ax.root)
exp_e = [e for e in entries if e["queue_class"] == "expired"]
check(len(exp_e) == 1 and exp_e[0]["button"] is None,
      "the expired card is classified and never offered a button")
quote_e = by_kind(entries, "quote_post")[0]
check(quote_e["pressed"], "the good card behind them was still pressed")
shell_e = [e for e in entries if e["queue_class"] in ("waiting", "stuck")]
check(len(shell_e) == 1, "the buttonless card is a shell, stepped over")
entries2 = grokbot_app.scan_tree(ax, ax.root)
stuck_e = [e for e in entries2 if e["queue_class"] == "stuck"]
check(len(stuck_e) == 1, "a second sighting with no controls marks it stuck")

print("== no read-back, no done: a press that changes nothing is unknown ==")
reset()
ax = FakeAX(window(raschka_card()))   # no press hook: the card never flips
entries = grokbot_app.scan_tree(ax, ax.root)
e = entries[0]
check(e["pressed"] and not e["verified"], "pressed but NOT verified")
check("still showing" in e["readback"], "the read-back says why")
check(not any(r["decision"] == "verified" for r in gate.read_decisions()),
      "no verified row without a read-back")

print("== dry run: identified and gated, never pressed ==")
reset()
grokbot_app.DRY_RUN = True   # the env var is read at import; flip the flag in-process
try:
    ax = FakeAX(window(raschka_card()))
    entries = grokbot_app.scan_tree(ax, ax.root)
    check(entries[0].get("decision") == "would_press" and ax.pressed == [],
          "dry run reports would_press and presses nothing")
finally:
    grokbot_app.DRY_RUN = False

print("== the Partner hand: delegated scan, press, read-back ==")
reset()
from app.services import partner_client  # noqa: E402

cid = grokbot_app._card_id("reply", RASCHKA_CONTEXT, RASCHKA_TEXT, "")
partner_card = {"card_id": cid, "kind": "reply",
                "context_label": RASCHKA_CONTEXT, "text": RASCHKA_TEXT,
                "source": {"author": "Sebastian Raschka", "handle": "@rasbt",
                           "text": RASCHKA_SOURCE, "url": "",
                           "verified": True, "age": "2h"},
                "email": None, "slider": False,
                "buttons": ["Discard", "Reply"], "button": "Reply",
                "expired": False, "batch_total": 16}
partner_state = {"posted": False, "press_calls": []}


def fake_status(force=False):
    return {"partner_trusted": True, "grokbot_surface": True}


def fake_scan(front=False):
    if partner_state["posted"]:
        return {"running": True, "cards": [], "shells": [],
                "flips": [{"head": "Replied to @rasbt",
                           "texts": [RASCHKA_CONTEXT, RASCHKA_TEXT],
                           "context": RASCHKA_CONTEXT}],
                "batch_total": 16}
    return {"running": True, "cards": [partner_card], "shells": [],
            "flips": [], "batch_total": 16}


def fake_press(card_id, front=False, away=False, button=None):
    partner_state["press_calls"].append((card_id, button))
    partner_state["posted"] = True
    return {"pressed": True, "card_id": card_id, "button": button}


partner_client.status, partner_client.grokbot_scan, partner_client.grokbot_press = (
    fake_status, fake_scan, fake_press)
grokbot_app._partner_ok_fn = lambda: True  # noqa: E731
grokbot_app._pid_fn = lambda: 4242  # noqa: E731
res = grokbot_app.scan()
e = [x for x in res["approved"] if x["card_id"] == cid][0]
check(partner_state["press_calls"] == [(cid, "Reply")],
      "the Partner was asked to press Reply on the named card")
check(e["pressed"] and e["verified"], "partner press verified on the re-scan flip")
check(any(r["decision"] == "verified" for r in gate.read_decisions()),
      "the partner-hand press lands in the same decision log")

print("== the real app's shape: a field-built Mail card buried deep in a transcript ==")
reset()


def F(role, name, value):
    el = El(role)
    el.desc = name
    el.value = value
    return el


real_mail_card = G(
    T("Mail"),
    F("AXTextField", "Subject", "Test from Bible"),
    T("From"), T("cloudtheboy@gmail.com"),
    T("To"), F("AXTextField", "To", "cloudtheboy@gmail.com"),
    T("Cc"), F("AXTextField", "Cc", ""),
    F("AXTextArea", "Message", MAIL_BODY),
    B("Discard"), B("Send"))
buried = real_mail_card
for _ in range(20):
    buried = G(buried)
transcript = G(
    G(T("Bible"), T("All 6 cards went out, so you're at 16 posts today, "
                    "which is the plan's daily cap. Posting more tonight "
                    "is where accounts start getting muted.")),
    G(T("You"), T("Well can u make a test just so we can test ur approval?")),
    buried)
ax = FakeAX(window(transcript))
ax.on_press = flip_to("Sent")
nodes = grokbot_app._find_card_nodes(ax, ax.root)
check(len(nodes) == 1 and nodes[0] is real_mail_card,
      "the tight card group is found at depth, not the transcript container")
entries = grokbot_app.scan_tree(ax, ax.root)
check(len(entries) == 1, "exactly one card in the deep tree")
e = entries[0]
mail = e["raw"]["email"] or {}
check(e["kind"] == "email" and e["button"] == "Send", "deep Mail card: Send")
check(mail.get("from") == "cloudtheboy@gmail.com",
      "From read from the label/value static pair")
check(mail.get("to") == "cloudtheboy@gmail.com",
      "To read from the To field's value")
check(mail.get("subject") == "Test from Bible",
      "subject read from the Subject field's value")
check(mail.get("body") == MAIL_BODY,
      "body read from the Message field, not the transcript text")
check(e["pressed"] and e["verified"], "deep Mail card pressed and verified")

print("== status shape ==")
st = grokbot_app.status()
check(st["target"] == "grokbot_app" and st["bundle_id"] == "com.anysphere.sand",
      "status names the surface and the bundle")

print()
print("FAILED" if FAIL else "ALL PASS", f"({FAIL} failures)")
sys.exit(1 if FAIL else 0)
