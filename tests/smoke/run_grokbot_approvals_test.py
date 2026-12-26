"""
The Grokbot approval gate + Turbo Mode (services/grokbot_approvals.py),
owner directives 2026-12-02: Xod presents grokbot's proposed X actions
as Muse-style approval cards; the owner taps Post / Reply or Discard;
slider (carousel) cards in Turbo Mode hit as Reply without a slide or
a tap; Xod NEVER posts itself — approved cards hand off to Grok's
execution queue, Grok posts through its own route, and a card is done
only when the destination URL Grok returns verifies at the
destination. Fixtures mirror the two screenshots that ordered the
build: the Sebastian Raschka RSI reply card, and the 6-card batch
(3 quote posts + 3 replies, fchollet and omar links, "you'll be at 16
for the day"). No test posts anywhere: the Grok queue and the
read-back are injected fakes.
  .venv/bin/python tests/smoke/run_grokbot_approvals_test.py
"""
import os
os.environ.setdefault("PYTHON_KEYRING_BACKEND", "tests.support.filekeyring.FileKeyring")
import json
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
TMP = Path(tempfile.mkdtemp(prefix="xod-grokbot-"))
os.environ.setdefault("XOD_SPEECH", "off")
os.environ.update({"HOME": str(TMP), "XOD_DATA_DIR": str(TMP / "data"), "XOD_NO_UPDATE_CHECK": "1"})
(TMP / "data").mkdir()
sys.path.insert(0, str(ROOT))
results = []


def check(name, ok, detail=""):
    results.append((name, ok))
    print(f"  {'✓' if ok else '✗'} {name}" + (f"  {detail}" if detail and not ok else ""), flush=True)


from app.services import grokbot_approvals as g  # noqa: E402
from app.services import grokbot_secrets as gs  # noqa: E402
from app.services.storage import set_setting  # noqa: E402

# ------------------------------------------------------------ fixtures
RASCHKA_TEXT = ("the measurement problem seems like the hard part. how would "
                "anyone outside a lab tell whether a model-improved model beat "
                "what ai-assisted engineers would have shipped with the same "
                "compute? without that baseline, \"we hit rsi\" is just a claim.")
RASCHKA_SOURCE = g.SourcePost(
    author="Sebastian Raschka", handle="@rasbt", verified=True, age="2h",
    text=("The one issue I have with RSI discussion is that it assumes once "
          "someone reached RSI, it's game over for the other labs."),
    url="https://x.com/rasbt/status/0000000000000000001")


def raschka_card(**kw):
    base = dict(kind=g.KIND_REPLY, text=RASCHKA_TEXT,
                context_label="Reply to Sebastian Raschka on RSI:",
                source=RASCHKA_SOURCE, thread_id="thread-rsi-1")
    base.update(kw)
    return g.Card(**base)


def test_same_tick():
    from unittest.mock import patch
    with patch.object(time, "time_ns", return_value=1):
        cards = [raschka_card(thread_id=f"batch-{n}") for n in range(32)]
    check("identical text in the same clock tick has independent decisions",
          len({card.card_id for card in cards}) == len(cards))


test_same_tick()


def six_card_batch():
    """The screenshot batch: 3 quote posts + 3 replies."""
    cards = []
    for i, url in enumerate([
            "https://x.com/fchollet/status/212784408302050932",
            "https://x.com/omar/status/0000000000000000024",
            "https://x.com/rasbt/status/0000000000000000001"]):
        cards.append(g.Card(
            kind=g.KIND_QUOTE, text=f"quote take {i}",
            source=g.SourcePost(author="A", handle="@a", text="orig",
                                url=url)))
    for i in range(3):
        cards.append(g.Card(
            kind=g.KIND_REPLY, text=f"reply take {i}",
            source=g.SourcePost(author="B", handle="@b", text="orig",
                                url="https://x.com/b/status/1"),
            thread_id=f"thread-{i}"))
    return cards


# Fake seams: privacy gate passes clean text, blocks the marker word;
# the Grok queue is a list; read-back verifies only "good" URLs.
grok_queue = []
g._postcheck_fn = lambda t: (False, "BLOCK [test]: matched") if "BLOCKME" in t else (True, "PASS")
g._grok_enqueue_fn = lambda rec: grok_queue.append(rec)
g._readback_fn = lambda url: "good" in url
set_setting("grokbot_identity", "@Cloudtheboi")

# ------------------------------------------------------------ card contract
print("== card contract (Raschka fixture) ==")
d = raschka_card().render_data()
check("context label shown", d["context_label"] == "Reply to Sebastian Raschka on RSI:")
check("source author/handle/verified", d["source"]["author"] == "Sebastian Raschka"
      and d["source"]["handle"] == "@rasbt" and d["source"]["verified"] is True)
check("exact text, word for word", d["text"] == RASCHKA_TEXT)
check("two buttons only: Reply + Discard", d["buttons"] == ["Reply", "Discard"])
check("posting identity shown", d["identity"] == "@Cloudtheboi")
q = six_card_batch()[0]
check("quote post carries the quoted link at the end",
      q.effective_text().endswith(q.source.url) and q.text != q.effective_text())
check("quote approve button is Post", q.approve_button == "Post")

# ------------------------------------------------------------ daily counter
print("== daily counter math (6-card batch) ==")
batch = six_card_batch()
summary = g.batch_summary(batch, current_today=10)
check("batch summary counts 3 quotes + 3 replies",
      summary.startswith("Here are 6 cards: 3 posts that quote someone else's post and 3 replies."))
check("projected total 10 + 6 = 16 for the day",
      summary.endswith("you'll be at 16 for the day.") and g.projected_total(10, batch) == 16)
batch[0].state = g.BLOCKED
check("blocked cards never count toward the projection",
      g.projected_total(10, batch) == 15)
g._destination_count_fn = lambda: 42
check("counter reads back from the destination when bound",
      g.posts_today(local_count=10) == 42)
g._destination_count_fn = lambda: None
check("unreadable destination falls back to the local count",
      g.posts_today(local_count=10) == 10)
g._destination_count_fn = None

# ------------------------------------------------------------ gates
print("== gates ==")
q1 = g.ApprovalQueue()
blocked = q1.enqueue(raschka_card(text=" BLOCKME draft"))
check("privacy-gate BLOCK is final: card blocked", blocked.state == g.BLOCKED)
rows = g.read_decisions()
check("gate block is logged with exact text",
      any(r["decision"] == "gate_block" and r["card_id"] == blocked.card_id for r in rows))
cap_rows = [{"decision": "grok_posted", "readback_url": "https://x.com/i/status/1",
             "thread_id": "thread-rsi-1", "thread_person": "@rasbt",
             "card_id": "a"},
            {"decision": "verified", "readback_url": "https://x.com/i/status/2",
             "thread_id": "thread-rsi-1", "thread_person": "@rasbt",
             "card_id": "b"}]
ok, detail = g.gate_pipeline(raschka_card(), decisions=cap_rows)
check("thread cap: 2 posted replies to same person/thread blocks a third",
      not ok and "thread reply cap" in detail)
ok, _ = g.gate_pipeline(raschka_card(), decisions=cap_rows[:1])
check("thread cap: one posted reply still allows a second", ok)

# ------------------------------------------------- live handoff OFF (default)
print("== live handoff off by default: approval never reaches Grok ==")
check("live posting defaults OFF", g.live_posting() is False)
q2 = g.ApprovalQueue()
c = q2.enqueue(raschka_card())
q2.decide(c.card_id, approve=True)
check("approved card is recorded, not queued", c.state == g.APPROVED_HELD)
check("nothing entered Grok's queue while off", len(grok_queue) == 0)

# ------------------------------------------------- Grok handoff lifecycle
print("== approved -> queued_for_grok -> grok_posted -> verified ==")
set_setting("grokbot_live_posting", "true")
q3 = g.ApprovalQueue()
c = q3.enqueue(raschka_card())
rec = q3.decide(c.card_id, approve=True)
check("tap logs tap_reply", rec["decision"] == "tap_reply")
check("approved card is queued for Grok", c.state == g.QUEUED_FOR_GROK)
check("handoff record carries the exact effective text",
      len(grok_queue) == 1 and grok_queue[0]["text"] == RASCHKA_TEXT
      and grok_queue[0]["card_id"] == c.card_id)
out = g.record_grok_result(q3, c.card_id, "https://x.com/Cloudtheboi/status/good1")
check("Grok's URL + verifying read-back marks the card verified (done)",
      out["state"] == g.VERIFIED and c.readback_url.endswith("good1"))
rows = g.read_decisions()
check("grok_posted and verified are both in the decision log",
      any(r["decision"] == "grok_posted" and r["card_id"] == c.card_id for r in rows)
      and any(r["decision"] == "verified" and r["card_id"] == c.card_id for r in rows))

c2 = q3.enqueue(raschka_card())
q3.decide(c2.card_id, approve=True)
out = g.record_grok_result(q3, c2.card_id, None)
check("Grok returns no URL: unknown, not done",
      out["state"] == g.UNKNOWN and c2.state == g.UNKNOWN)

c3 = q3.enqueue(raschka_card())
q3.decide(c3.card_id, approve=True)
out = g.record_grok_result(q3, c3.card_id, "https://x.com/Cloudtheboi/status/unseen1")
check("URL returned but read-back cannot verify: stays grok_posted, not done",
      out["state"] == g.GROK_POSTED)
g._readback_fn = lambda url: True
check("later read-back verifies it", q3.verify_pending() == [c3.card_id]
      and c3.state == g.VERIFIED)
g._readback_fn = lambda url: "good" in url

# ------------------------------------------------------------ discard
print("== discard ==")
before = len(grok_queue)
q4 = g.ApprovalQueue()
c = q4.enqueue(raschka_card(thread_id="thread-discard-1"))
rec = q4.decide(c.card_id, approve=False)
check("discard is logged as owner_discard", rec["detail"] == "owner_discard")
check("discarded card never enters Grok's queue",
      c.state == g.DISCARDED and len(grok_queue) == before)

# ------------------------------------------------------------ Turbo Mode
print("== turbo mode: slider cards hit as Reply ==")
q5 = g.ApprovalQueue()
slider = q5.enqueue(raschka_card(slider=True, thread_id="thread-turbo-1"))
plain = q5.enqueue(raschka_card(thread_id="thread-turbo-2"))
before = len(grok_queue)
out = q5.process_turbo()
check("slider card auto-replies (turbo_auto_reply logged)",
      any(r.get("decision") == "turbo_auto_reply" and r["card_id"] == slider.card_id for r in out))
check("slider card went to Grok's queue without a tap",
      slider.state == g.QUEUED_FOR_GROK and len(grok_queue) == before + 1)
check("non-slider card still waits for the owner's tap",
      plain.state == g.HELD and plain in q5.pending())

q6 = g.ApprovalQueue()
bad_slider = q6.enqueue(raschka_card(slider=True, text="BLOCKME", thread_id="thread-turbo-3"))
before = len(grok_queue)
out = q6.process_turbo()
check("gate-blocked slider card never auto-replies, never queues",
      bad_slider.state == g.BLOCKED and len(grok_queue) == before
      and not any(r.get("decision") == "turbo_auto_reply" for r in out))

set_setting("grokbot_turbo_mode", "false")
q7 = g.ApprovalQueue()
s2 = q7.enqueue(raschka_card(slider=True, thread_id="thread-turbo-4"))
q7.process_turbo()
check("turbo off: slider card holds for a tap like any card", s2.state == g.HELD)
set_setting("grokbot_turbo_mode", "true")

# ------------------------------------------------- queue-aware skipping
print("== queue-aware: stuck/expired never block the queue ==")
q8 = g.ApprovalQueue()
stuck = q8.enqueue(raschka_card(slider=True, thread_id="thread-queue-1"))
stuck.state = g.STUCK
expired = q8.enqueue(raschka_card(slider=True, expires_at=time.time() - 5, thread_id="thread-queue-2"))
behind = q8.enqueue(raschka_card(slider=True, thread_id="thread-queue-3"))
out = q8.process_turbo()
check("stuck and expired slider cards are skipped and reported",
      any(r.get("skipped") == "stuck" and r["card_id"] == stuck.card_id for r in out)
      and any(r.get("skipped") == "expired" and r["card_id"] == expired.card_id for r in out))
check("the card behind them still auto-replies",
      behind.state == g.QUEUED_FOR_GROK)
check("expired card is marked expired, not pending",
      expired.state == g.EXPIRED and expired not in q8.pending())
res = q8.decide(expired.card_id, approve=True)
check("deciding an expired card is a skip, not a post", res.get("skipped") == "expired")

# ------------------------------------------------- secrets store + log
print("== secrets: the store, the registry, the fill log ==")
DUMMY_PIN = "TESTPIN-49381267"   # test-only dummy; must never reach a log
fake_store = {}
gs._get_fn = lambda n: fake_store.get(n, "")
gs._set_fn = lambda n, v: fake_store.__setitem__(n, v)
check("the registry knows CHAT_PIN by name and by both labels",
      gs.known_name("CHAT_PIN") is not None
      and gs.match_secret("X Chat PIN")["name"] == "CHAT_PIN"
      and gs.match_secret("chat_pin")["name"] == "CHAT_PIN")
check("an unknown label matches nothing",
      gs.match_secret("SOME_CODE") is None and gs.known_name("SOME_CODE") is None)
try:
    gs.set_value("SOME_CODE", DUMMY_PIN)
    check("storing an unknown name is refused", False)
except ValueError:
    check("storing an unknown name is refused", True)
gs.set_value("CHAT_PIN", DUMMY_PIN)
check("a stored value reads back through the store seam only",
      gs.get_value("CHAT_PIN") == DUMMY_PIN and gs.has_value("CHAT_PIN"))
check("stored_names and describe carry names, never values",
      gs.stored_names() == ["CHAT_PIN"]
      and gs.describe()[0]["stored"] is True
      and DUMMY_PIN not in json.dumps(gs.describe()))
before_fills = g.secrets_filled_today()
g.log_secret_fill("CHAT_PIN", "X Chat PIN", "X")
g.log_secret_awaiting("CHAT_PIN", "X Chat PIN", "X", "test awaiting row")
rows = g.read_decisions()
fill = [r for r in rows if r["decision"] == "secret_fill"]
check("secret_fill is logged with name, app, and empty text",
      len(fill) == 1 and fill[0]["secret_name"] == "CHAT_PIN"
      and fill[0]["app"] == "X" and fill[0]["text"] == "")
check("secrets_filled_today counts fills, not awaiting rows",
      g.secrets_filled_today() == before_fills + 1)
check("the dummy value appears in no decision row",
      DUMMY_PIN not in json.dumps(rows))
st = g.status()
check("gate status shows stored secret names and the fill counter",
      st["secrets_stored"] == ["CHAT_PIN"]
      and st["secrets_filled_today"] == g.secrets_filled_today()
      and DUMMY_PIN not in json.dumps(st))

# ------------------------------------------------------------ postcheck path resolution
_saved_fn, _saved_pc = g._postcheck_fn, g.POSTCHECK
try:
    g._postcheck_fn = None
    g.POSTCHECK = g.Path("/nonexistent-workspace/hard-guards/postcheck.py")
    check("postcheck_path falls back to the bundled checker when the "
          "workspace gate is absent",
          g.postcheck_path() == g.BUNDLED_POSTCHECK and g.BUNDLED_POSTCHECK.exists())
    ok, _ = g.run_postcheck("shipping a small fix today, build is green")
    check("the bundled checker passes a clean post", ok)
    ok, detail = g.run_postcheck("my planned parenthood appointment went fine")
    check("the bundled checker blocks a private-life post",
          not ok and "BLOCK" in detail)
finally:
    g._postcheck_fn, g.POSTCHECK = _saved_fn, _saved_pc

# ------------------------------------------------------------ summary
failed = [n for n, ok in results if not ok]
print(f"\n{len(results) - len(failed)}/{len(results)} checks passed")
if failed:
    print("FAILED:", *failed, sep="\n  ")
    sys.exit(1)
