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

    def set_attr(self, el, name, value):
        if name == "AXValue":
            el.value = value
        return None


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
from app.services import grokbot_secrets  # noqa: E402
from app.services.storage import set_setting  # noqa: E402

# The secrets store is a fake in-memory dict; the dummy value below
# exists ONLY in this test file and must never appear in any log,
# entry, or status the code produces (asserted in the secrets
# sections at the end of this suite).
DUMMY_PIN = "TESTPIN-49381267"
secrets_store = {"CHAT_PIN": DUMMY_PIN}
grokbot_secrets._get_fn = lambda n: secrets_store.get(n, "")  # noqa: E731
grokbot_secrets._set_fn = lambda n, v: secrets_store.__setitem__(n, v)  # noqa: E731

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
    for k in ("seen", "pressed", "verified", "held", "gate_blocked", "turbo",
              "permissions", "unpressable", "secrets"):
        grokbot_app._state[k] = 0
    for k in ("pressed_ids", "verified_ids", "shell_seen", "logged_ids",
              "perm_pressed_ids", "secret_filled_ids", "secret_awaiting_ids"):
        grokbot_app._state[k] = set()
    secrets_store.clear()
    secrets_store["CHAT_PIN"] = DUMMY_PIN
    grokbot_app._state["last"] = None
    grokbot_app._state["press_attempts"] = {}
    grokbot_app._state["still_since"] = None
    grokbot_app._state["wakes_this_still"] = 0
    grokbot_app._state["last_relaunch"] = 0.0
    grokbot_app._state["relaunches"] = 0
    grokbot_app._partner_ok_fn = None
    grokbot_app._pid_fn = None
    grokbot_app._relaunch_fn = None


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

print("== tool-permission prompt: Always allow pressed, logged, no post counted ==")
reset()
PROMPT_A_SUB = "Post a reply in the X (default) MCP server"
prompt_a = G(T("X (default)"), T("Allow Bible to send from X (default)?"),
             T(PROMPT_A_SUB), B("Deny"), B("Always allow"), B("Allow once"))
ax = FakeAX(window(prompt_a))
entries = grokbot_app.scan_tree(ax, ax.root)
check([el.label for el in ax.pressed] == ["Always allow"],
      "only Always allow was pressed (never Deny, never Allow once)")
perm = [e for e in entries if e["queue_class"] == "permission"]
check(len(perm) == 1 and perm[0]["pressed"], "the prompt entry records the press")
check(perm[0]["card_id"] == grokbot_app._prompt_id("X (default)", PROMPT_A_SUB),
      "the prompt id is the shared tool+subtitle hash")
check(grokbot_app._state["permissions"] == 1, "the permission counter ticked")
rows = gate.read_decisions()
perm_rows = [r for r in rows if r["decision"] == "tool_permission_allow"]
check(len(perm_rows) == 1
      and "Allow Bible to send from X (default)?" in perm_rows[0]["detail"]
      and perm_rows[0]["text"] == PROMPT_A_SUB,
      "the grant is logged with the prompt's title and subtitle")
check(gate.tool_permissions_today() == 1, "tool_permissions_today counts the grant")
check(not any(r["decision"] in ("tap_post", "tap_reply", "verified")
              for r in rows),
      "a permission press is not a post: no tap or verified rows, "
      "the daily post counter never sees it")

print("== an unknown tool's prompt is never pressed ==")
reset()
prompt_unknown = G(T("Allow Bible to send from SomeTool (default)?"),
                   T("Post a reply in the SomeTool (default) MCP server"),
                   B("Deny"), B("Always allow"), B("Allow once"))
ax = FakeAX(window(prompt_unknown))
entries = grokbot_app.scan_tree(ax, ax.root)
check(ax.pressed == [] and entries == [],
      "a prompt for an unlisted tool is not eligible and not pressed")
check(gate.read_decisions() == [], "nothing logged for the ineligible prompt")

print("== prompt-then-card: the grant surfaces the card, the card is gated and pressed ==")
reset()
JAY_CONTEXT = "Reply to Jay Alammar on NeurIPS research questions:"
JAY_SOURCE = ("what are the open research questions everyone at NeurIPS "
              "is circling this year?")
JAY_TEXT = ("the ones i keep hearing: how do we evaluate agents on "
            "long-horizon tasks without the benchmark leaking into "
            "training?")
jay_card = G(T(JAY_CONTEXT), T("Jay Alammar"), T("@JayAlammar"),
             T("3h"), T(JAY_SOURCE), T("Replying to @JayAlammar"),
             T(JAY_TEXT))
prompt_b = G(T("Allow Bible to send from X (default)?"),
             T("Draft reply to @JayAlammar's NeurIPS research-questions "
               "thread as an X (default) approval card"),
             B("Deny"), B("Always allow"), B("Allow once"))
ax = FakeAX(window(G(prompt_b, jay_card)))


def reveal_then_flip(ax_, el):
    if el.label == "Always allow":
        # the prompt dismisses and the card behind it renders its buttons
        for b in (B("Discard"), B("Reply")):
            b.parent = jay_card
            jay_card.kids.append(b)
    elif el.label == "Reply":
        flip_to("Replied to @JayAlammar")(ax_, el)


ax.on_press = reveal_then_flip
entries1 = grokbot_app.scan_tree(ax, ax.root)
check([el.label for el in ax.pressed] == ["Always allow"],
      "pass 1 presses the grant and nothing else")
check(not any(r["decision"] in ("tap_reply", "verified")
              for r in gate.read_decisions()),
      "pass 1: the card behind the prompt is not pressed yet")
entries2 = grokbot_app.scan_tree(ax, ax.root)   # scan()'s re-enumeration, by hand
check([el.label for el in ax.pressed] == ["Always allow", "Reply"],
      "pass 2 presses the surfaced card's Reply; the grant is not re-pressed")
jay = [e for e in entries2 if e["kind"] == "reply"]
check(len(jay) == 1 and jay[0]["pressed"] and jay[0]["verified"],
      "the surfaced card is pressed and verified on its flip")
rows = gate.read_decisions()
check(len([r for r in rows if r["decision"] == "verified"]) == 1,
      "the daily counter ticks exactly once, for the card")
check(len([r for r in rows if r["decision"] == "tool_permission_allow"]) == 1
      and gate.tool_permissions_today() == 1,
      "the grant stayed a single non-post row")

print("== a quote card with no Post button: logged unpressable, queue moves on ==")
reset()
TORL_TEXT = ("grade the answer, not the stumbles. ToRL tried a -0.5 "
             "penalty for tool calls whose code won't run, on top of "
             "+1/-1 for the final answer. it didn't help.")
TORL_LINK = "https://x.com/cwolferesearch/status/2127933521616400555"
torl_card = G(T("Post"), T("@Cloudtheboi"), T(TORL_TEXT), T(TORL_LINK),
              B("Discard"))
ax = FakeAX(window(G(torl_card, rl_card())))
ax.on_press = flip_to("Posted")
entries = grokbot_app.scan_tree(ax, ax.root)
unp = [e for e in entries if e["queue_class"] == "unpressable"]
check(len(unp) == 1 and unp[0]["raw"]["text"] == TORL_TEXT,
      "the buttonless quote card is classified unpressable with its text")
check(unp[0]["kind"] == "quote_post" and unp[0]["button"] is None,
      "it reads as a quote post with no pressable button")
check(grokbot_app._state["unpressable"] == 1, "the unpressable counter ticked")
quote_e = by_kind(entries, "quote_post")
posted = [e for e in quote_e if e["pressed"]]
check(len(posted) == 1 and [el.label for el in ax.pressed] == ["Post"],
      "the good card behind it was still pressed; Discard never was")

print("== secrets card: a stored CHAT_PIN is filled and submitted ==")
reset()


def secret_field(name):
    el = El("AXTextField")
    el.desc = name
    el.value = ""
    return el


PIN_FIELD = secret_field("CHAT_PIN")
pin_card = G(T("Secrets"), T("X Chat PIN"),
             T("Unlocks your encrypted X DMs so I can draft the message to Max."),
             T("CHAT_PIN"), PIN_FIELD, B("Submit"))
ax = FakeAX(window(pin_card))
entries = grokbot_app.scan_tree(ax, ax.root)
sec = [e for e in entries if e["kind"] == "secret"]
check(len(sec) == 1 and sec[0].get("filled") and sec[0]["pressed"],
      "the CHAT_PIN card is detected and filled")
check(PIN_FIELD.value == DUMMY_PIN, "the field was set from the stored code")
check([el.label for el in ax.pressed] == ["Submit"],
      "Submit was pressed, and nothing else")
check(sec[0]["card_id"] == grokbot_app._secret_id("CHAT_PIN", "X Chat PIN")
      == gate.secret_id("CHAT_PIN", "X Chat PIN"),
      "the secret id is the shared name+title hash")
check(grokbot_app._state["secrets"] == 1, "the secrets counter ticked")
rows = gate.read_decisions()
fill_rows = [r for r in rows if r["decision"] == "secret_fill"]
check(len(fill_rows) == 1 and fill_rows[0]["secret_name"] == "CHAT_PIN"
      and fill_rows[0]["app"] == "X" and fill_rows[0]["text"] == "",
      "secret_fill logged with the name and app, and no text")
check(gate.secrets_filled_today() == 1, "secrets_filled_today counts the fill")
check(not any(r["decision"] in ("tap_post", "tap_reply", "verified")
              for r in rows),
      "a fill is not a post: no tap or verified rows, the daily post "
      "counter never sees it")
import json as _json  # noqa: E402
check(DUMMY_PIN not in _json.dumps(rows) and DUMMY_PIN not in repr(entries)
      and DUMMY_PIN not in _json.dumps(grokbot_app.status()),
      "the stored value appears in no log row, entry, or status")

print("== an unknown secret card is left untouched ==")
reset()
SOME_FIELD = secret_field("SOME_CODE")
some_card = G(T("Secrets"), T("Some Code"),
              T("Enter the code for the other thing."),
              T("SOME_CODE"), SOME_FIELD, B("Submit"))
ax = FakeAX(window(some_card))
entries = grokbot_app.scan_tree(ax, ax.root)
sec = [e for e in entries if e["kind"] == "secret"]
check(len(sec) == 1 and sec[0]["queue_class"] == "secret_awaiting"
      and not sec[0]["pressed"],
      "the unknown secret is classified awaiting the owner")
check(ax.pressed == [] and SOME_FIELD.value == "",
      "nothing was pressed and nothing was typed")
check(any(r["decision"] == "secret_awaiting_owner"
          for r in gate.read_decisions()),
      "the unknown secret is logged secret_awaiting_owner")

print("== a known secret with no stored value is left untouched ==")
reset()
secrets_store.clear()   # CHAT_PIN known to the registry, nothing stored
PIN_FIELD2 = secret_field("CHAT_PIN")
pin_card2 = G(T("Secrets"), T("X Chat PIN"),
              T("Unlocks your encrypted X DMs so I can draft the message to Max."),
              T("CHAT_PIN"), PIN_FIELD2, B("Submit"))
ax = FakeAX(window(pin_card2))
entries = grokbot_app.scan_tree(ax, ax.root)
sec = [e for e in entries if e["kind"] == "secret"]
check(len(sec) == 1 and sec[0]["queue_class"] == "secret_awaiting"
      and not sec[0]["pressed"],
      "the valueless CHAT_PIN card is classified awaiting the owner")
check(ax.pressed == [] and PIN_FIELD2.value == "",
      "nothing was pressed and nothing was typed")
rows = gate.read_decisions()
check(any(r["decision"] == "secret_awaiting_owner"
          and r.get("secret_name") == "CHAT_PIN" for r in rows),
      "the missing value is logged under the secret's name")
check(not any(r["decision"] == "secret_fill" for r in rows),
      "no fill was logged")

print("== a fill, then a normal card in the same pass ==")
reset()
PIN_FIELD3 = secret_field("CHAT_PIN")
pin_card3 = G(T("Secrets"), T("X Chat PIN"),
              T("Unlocks your encrypted X DMs so I can draft the message to Max."),
              T("CHAT_PIN"), PIN_FIELD3, B("Submit"))
ax = FakeAX(window(G(pin_card3, raschka_card())))


def submit_or_flip(ax_, el):
    if el.label == "Reply":
        flip_to("Replied to @rasbt")(ax_, el)


ax.on_press = submit_or_flip
entries = grokbot_app.scan_tree(ax, ax.root)
check([el.label for el in ax.pressed] == ["Submit", "Reply"],
      "the fill's Submit lands first, then the card's Reply")
sec = [e for e in entries if e["kind"] == "secret"]
rep = by_kind(entries, "reply")
check(sec and sec[0].get("filled") and PIN_FIELD3.value == DUMMY_PIN,
      "the secret was filled in the same pass")
check(len(rep) == 1 and rep[0]["pressed"] and rep[0]["verified"],
      "the normal card behind it was still pressed and verified")
rows = gate.read_decisions()
check(len([r for r in rows if r["decision"] == "secret_fill"]) == 1
      and len([r for r in rows if r["decision"] == "verified"]) == 1,
      "one fill row and exactly one post row: the counters stay separate")

print("== flip matching tolerates truncation ==")
DRAFT = ("xod 1.1.63 just shipped auto approve. xod watches the approval "
         "cards from my assistant and presses post itself")
check(grokbot_app._flip_matches(DRAFT, [DRAFT]),
      "an exact flip text verifies")
check(grokbot_app._flip_matches(
        DRAFT, ["xod 1.1.63 just shipped auto approve. xod watches the appr…"]),
      "a truncated flip text (ellipsis) still verifies")
check(not grokbot_app._flip_matches(
        DRAFT, ["a completely different post about something else entirely, "
                "long enough to clear the overlap bar"]),
      "a different long text does not verify")
check(not grokbot_app._flip_matches("short one", ["short one but different"]),
      "short texts need an exact match, no prefix freebies")
check(grokbot_app._flip_matches("short one", ["SHORT  ONE"]),
      "short exact match is case/whitespace tolerant")

print("== frozen-tree wake scheduling ==")
_st = grokbot_app._state
_save = {k: _st.get(k) for k in ("still_scans", "last_fingerprint", "last_wake", "wakes")}
try:
    _st.update(still_scans=0, last_fingerprint=None, last_wake=0.0, wakes=0)
    t0 = 100000.0
    check(grokbot_app._note_still_tree("fp-a", t0) is False,
          "a first sighting never wakes")
    woke = any(grokbot_app._note_still_tree("fp-a", t0 + i)
               for i in range(1, grokbot_app.WAKE_AFTER_STILL_SCANS + 2))
    check(woke and _st["wakes"] == 1,
          "enough identical trees schedule exactly one wake")
    woke2 = any(grokbot_app._note_still_tree("fp-a", t0 + 60 + i)
                for i in range(grokbot_app.WAKE_AFTER_STILL_SCANS + 2))
    check(not woke2 and _st["wakes"] == 1,
          "the wake throttle holds inside the interval")
    check(grokbot_app._note_still_tree("fp-b", t0 + 700) is False
          and _st["still_scans"] == 0,
          "a changed tree resets the still counter")
finally:
    _st.update(_save)

print("== wedged-app scheduling: a long still stretch past the wakes ==")
_st = grokbot_app._state
_save = {k: _st.get(k) for k in ("still_scans", "last_fingerprint", "last_wake",
                                "wakes", "still_since", "wakes_this_still",
                                "last_relaunch", "relaunches")}
try:
    _st.update(still_scans=0, last_fingerprint=None, last_wake=0.0, wakes=0,
               still_since=None, wakes_this_still=0, last_relaunch=0.0,
               relaunches=0)
    t0 = 200000.0
    grokbot_app._note_still_tree("fp-w", t0)
    for i in range(1, 60):
        grokbot_app._note_still_tree("fp-w", t0 + i * 30)
    check(_st["wakes_this_still"] >= 2,
          "the still stretch absorbed at least two wakes")
    check(not grokbot_app._note_wedged(t0 + 900),
          "fifteen still minutes is not yet a wedge")
    check(grokbot_app._note_wedged(t0 + 59 * 30),
          "twenty-plus still minutes with wakes fired is a wedge")
    _st["last_relaunch"] = t0 + 59 * 30
    check(not grokbot_app._note_wedged(t0 + 59 * 30),
          "the relaunch throttle holds inside the hour")
finally:
    _st.update(_save)

print("== phantom press: a still-actionable card is pressed again, capped ==")
reset()
ax = FakeAX(window(raschka_card()))   # no flip hook: the press never takes
e1 = grokbot_app.scan_tree(ax, ax.root)
cid = e1[0]["card_id"]
check(len(ax.pressed) == 1 and grokbot_app._state["pressed"] == 1,
      "the first press landed")
check(grokbot_app._state["verified"] == 0
      and grokbot_app._state["press_attempts"][cid]["n"] == 1,
      "unverified, and the attempt is remembered")
grokbot_app.scan_tree(ax, ax.root)
check(len(ax.pressed) == 1, "no instant re-press: the retry waits its delay")
grokbot_app._state["press_attempts"][cid]["last"] = 0.0
grokbot_app.scan_tree(ax, ax.root)
check(len(ax.pressed) == 2
      and grokbot_app._state["press_attempts"][cid]["n"] == 2,
      "after the delay the still-actionable card is pressed again")
grokbot_app._state["press_attempts"][cid]["n"] = grokbot_app.PRESS_MAX_ATTEMPTS
grokbot_app._state["press_attempts"][cid]["last"] = 0.0
grokbot_app.scan_tree(ax, ax.root)
check(len(ax.pressed) == 2, "the attempt cap holds: no fourth press")

print("== deferred verify: a late flip still verifies the press ==")
reset()
card = rl_card()
ax = FakeAX(window(card))
e1 = grokbot_app.scan_tree(ax, ax.root)
cid = e1[0]["card_id"]
check(grokbot_app._state["verified"] == 0 and cid in grokbot_app._state["press_attempts"],
      "pressed, unverified at the instant read-back, attempt remembered")
card.kids = [c for c in card.kids if c.role != "AXButton"] + [T("Posted")]
for c in card.kids:
    c.parent = card
grokbot_app._process_pending_verifies(ax, ax.root)
check(grokbot_app._state["verified"] == 1 and cid in grokbot_app._state["verified_ids"],
      "the late flip verifies on a later pass")
check(cid not in grokbot_app._state["press_attempts"],
      "a verified press leaves the attempts ledger")

print("== button-shaped flips: Posted: <text> and Replied to @handle ==")
probe = {"card_id": "probe-post", "raw": {"kind": "post", "text": RL_TEXT,
                                          "context_label": ""}}
tree_p = window(G(T("Post"), B("Posted: " + RL_TEXT)))
ok, _ = grokbot_app._readback(FakeAX(tree_p), tree_p, probe)
check(ok, "a Posted: <text> button flip verifies a post")
probe_r = {"card_id": "probe-reply",
           "raw": {"kind": "reply",
                   "text": "@danielhanchen the mlx part is the one i care about",
                   "context_label": "Reply to Daniel Hanchen on Qwen4:"}}
tree_r = window(G(B("Replied to @danielhanchen")))
ok, _ = grokbot_app._readback(FakeAX(tree_r), tree_r, probe_r)
check(ok, "a Replied to @handle chip verifies that handle's reply")
# a different reply must NOT verify off danielhanchen's chip when its own
# card is still showing; build that exact case:
own_card = G(T("Replying to @someoneelse"), T("@someoneelse a different reply"),
             B("Discard"), B("Reply"))
tree_x = window(own_card, G(B("Replied to @danielhanchen")))
_ax_x = FakeAX(tree_x)
_texts, _buttons = grokbot_app._card_parts(_ax_x, own_card)
_raw_x = grokbot_app._extract(_texts, _buttons,
                              grokbot_app._card_fields_ax(_ax_x, own_card))
probe_x2 = {"card_id": grokbot_app._card_id(
                _raw_x["kind"], _raw_x.get("context_label") or "",
                _raw_x["text"], ""),
            "raw": _raw_x}
ok, _ = grokbot_app._readback(_ax_x, tree_x, probe_x2)
check(not ok, "another handle's chip does not verify a still-showing card")

print("== dropdown permission row: opened, Always allow chosen, read back ==")
reset()
grokbot_app._pid_fn = lambda: 4242
DD_SUB = "Create a post on X (default) about qwen4 and quant posts"
row = B("X (default) Allowed once · " + DD_SUB)
dd_prompt = G(T("Allowed once: Allow Bible to send from X (default)?"), row)
dd_win = window(dd_prompt)
ax = FakeAX(dd_win)


dd_presses = []


def dd_hook(ax_, el):
    dd_presses.append(el.label)   # capture now: the row's label mutates
    if el is row:
        choice = B("Always allow")
        choice.parent = dd_win
        dd_win.kids.append(choice)
    elif el.label == "Always allow":
        row.label = "X (default) Always allow · " + DD_SUB


ax.on_press = dd_hook
entries = grokbot_app.scan_tree(ax, ax.root)
perm = by_kind(entries, "tool_permission")
check(len(perm) == 1 and perm[0]["pressed"],
      "the dropdown prompt is granted")
check(dd_presses ==
      ["X (default) Allowed once · " + DD_SUB, "Always allow"],
      "the row was pressed, then Always allow in its menu (never Allow once)")
check(grokbot_app._state["permissions"] == 1,
      "the dropdown grant counts as a permission press")
check(perm[0]["card_id"] == grokbot_app._prompt_id("X (default)", DD_SUB),
      "the dropdown prompt id is the shared tool+subtitle hash")
entries = grokbot_app.scan_tree(ax, ax.root)
perm = by_kind(entries, "tool_permission")
check(len(ax.pressed) == 2 and perm and
      perm[0]["reason"] == "permission already granted for this prompt",
      "a granted dropdown prompt is not worked twice")
grokbot_app._pid_fn = None

print("== batch permission prompt: chevron opened, Allow all chosen, read back ==")
reset()
grokbot_app._pid_fn = lambda: 4242
BATCH_SUB = "Create a post on X (default) about qwen4-35b-a3b"
chevron = El("AXButton", None)
batch_prompt = G(T("X (default)"),
                 T("Allow Bible to send from X (default)?"),
                 T(BATCH_SUB), T("Details"), T("1 of 3"),
                 B("Not now"), B("Allow"), chevron)
batch_win = window(batch_prompt)
ax = FakeAX(batch_win)
batch_presses = []
menu_made = []


def batch_hook(ax_, el):
    batch_presses.append(el.label)   # capture now: labels mutate
    if el is chevron and not menu_made:
        menu_made.append(True)
        for lab in ("Allow once", "Allow all"):
            item = El("AXMenuItem", lab)
            item.parent = batch_win
            batch_win.kids.append(item)
    elif el.label == "Allow all":
        batch_prompt.kids = [
            T("Allowed 3 / 3: Allow Bible to send from X (default)?"),
            B("X (default) Allowed 3 / 3")]
        for c in batch_prompt.kids:
            c.parent = batch_prompt


ax.on_press = batch_hook
found = grokbot_app._find_prompts(ax, ax.root)
check(len(found) == 1 and found[0].get("batch")
      and found[0]["batch_total"] == 3
      and found[0]["menu_el"] is chevron,
      "the detector reads the carousel total and finds the chevron")
entries = grokbot_app.scan_tree(ax, ax.root)
perm = by_kind(entries, "tool_permission")
check(len(perm) == 1 and perm[0]["pressed"],
      "the batch prompt is granted")
check(batch_presses == [None, "Allow all"],
      "the chevron was pressed, then Allow all (never Allow, never Allow once)")
check(grokbot_app._state["permissions"] == 1,
      "the batch grant counts as a permission press")
check(perm[0]["card_id"] == grokbot_app._prompt_id("X (default)", BATCH_SUB),
      "the batch prompt id is the shared tool+subtitle hash")
n_presses = len(ax.pressed)
entries = grokbot_app.scan_tree(ax, ax.root)
perm = by_kind(entries, "tool_permission")
check(len(ax.pressed) == n_presses and perm
      and "already" in perm[0]["reason"],
      "a granted batch prompt is not worked twice")

print("== batch prompt already resolved: never pressed ==")
reset()
grokbot_app._pid_fn = lambda: 4242
resolved = G(T("Allowed 3 / 3: Allow Bible to send from X (default)?"),
             B("X (default) Allowed 3 / 3"))
ax = FakeAX(window(resolved))
entries = grokbot_app.scan_tree(ax, ax.root)
perm = by_kind(entries, "tool_permission")
check(len(perm) == 1 and not perm[0]["pressed"]
      and perm[0]["reason"] == "already fully allowed: nothing to press",
      "a resolved batch prompt is stepped over")
check(ax.pressed == [], "nothing was pressed for the resolved prompt")

print("== batch menu without Allow all: nothing pressed, Allow untouched ==")
reset()
grokbot_app._pid_fn = lambda: 4242
chevron2 = El("AXButton", None)
batch2 = G(T("X (default)"), T("Allow Bible to send from X (default)?"),
           T(BATCH_SUB), T("1 of 3"), B("Not now"), B("Allow"), chevron2)
batch2_win = window(batch2)
ax = FakeAX(batch2_win)
made2 = []


def batch2_hook(ax_, el):
    if el is chevron2 and not made2:
        made2.append(True)
        item = El("AXMenuItem", "Allow once")
        item.parent = batch2_win
        batch2_win.kids.append(item)


ax.on_press = batch2_hook
entries = grokbot_app.scan_tree(ax, ax.root)
perm = by_kind(entries, "tool_permission")
check(len(perm) == 1 and not perm[0]["pressed"] and perm[0].get("uncertain"),
      "no Allow all in the menu: the grant does not count")
check(ax.pressed and all(el is chevron2 for el in ax.pressed),
      "only the chevron was touched (plain Allow never pressed)")
check(grokbot_app._state["permissions"] == 0,
      "no permission counted without Allow all")

print("== the batch detector leaves the button shape alone ==")
btn_grp = G(T("Allow Bible to send from X (default)?"), T(BATCH_SUB),
            B("Deny"), B("Always allow"), B("Allow"))
_ax_b = FakeAX(window(btn_grp))
_t, _b = grokbot_app._card_parts(_ax_b, btn_grp)
check(grokbot_app._batch_prompt_parts(_ax_b, btn_grp, _t, _b) is None,
      "a prompt with Always allow + Deny is not a batch prompt")
grokbot_app._pid_fn = None

print("== status shape ==")
st = grokbot_app.status()
check(st["target"] == "grokbot_app" and st["bundle_id"] == "com.anysphere.sand",
      "status names the surface and the bundle")
check(st["permissions_pressed"] == grokbot_app._state["permissions"]
      and st["unpressable"] == grokbot_app._state["unpressable"],
      "status carries the permission and unpressable counters")
check(st["secrets_filled"] == grokbot_app._state["secrets"]
      and st["secrets_stored"] == ["CHAT_PIN"],
      "status carries the secrets counter and the stored NAMES only")

print()
print("FAILED" if FAIL else "ALL PASS", f"({FAIL} failures)")
sys.exit(1 if FAIL else 0)
