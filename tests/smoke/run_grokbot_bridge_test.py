"""
The Grokbot bridge (services/grokbot_bridge.py), owner directive
2026-12-02 after the live mock-card test: a card Bible/Grok Bot DRAWS
in a chat executes nothing (the Mail "Test from Bible" card left zero
trace in Gmail and zero pending approvals). The bridge is what makes
a card real: intake POST -> gates -> the owner's recorded tap ->
executor dispatch (email through the tree's real mail send path,
bound at the bridge's _mail_send_fn seam; X cards to Grok's queue
only) -> destination read-back before anything counts as done.

Fixtures mirror the screenshots: the Mail test card (From/To
cloudtheboy@gmail.com, subject "Test from Bible", the exact body
Bible drafted) and the Sebastian Raschka RSI reply card. The mail
executor and both read-backs are injected fakes: nothing sends,
nothing posts, anywhere.
  .venv/bin/python tests/smoke/run_grokbot_bridge_test.py
"""
import os
os.environ.setdefault("PYTHON_KEYRING_BACKEND", "tests.support.filekeyring.FileKeyring")
import asyncio
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
TMP = Path(tempfile.mkdtemp(prefix="xod-grokbot-bridge-"))
os.environ.setdefault("XOD_SPEECH", "off")
os.environ.update({"HOME": str(TMP), "XOD_DATA_DIR": str(TMP / "data"), "XOD_NO_UPDATE_CHECK": "1"})
(TMP / "data").mkdir()
sys.path.insert(0, str(ROOT))
results = []


def check(name, ok, detail=""):
    results.append((name, ok))
    print(f"  {'✓' if ok else '✗'} {name}" + (f"  {detail}" if detail and not ok else ""), flush=True)


from app.services import grokbot_approvals as g  # noqa: E402
from app.services import grokbot_bridge as b  # noqa: E402
from app.services.storage import set_setting  # noqa: E402

# ------------------------------------------------------------ fixtures
EMAIL_BODY = ("Hey, this is a test email from Bible to check the "
              "approval card.\n\nIf you're reading this in your inbox, "
              "pressing Send worked.\n\n- Cloud")
EMAIL_PAYLOAD = {"kind": "email", "from": "cloudtheboy@gmail.com",
                 "to": "cloudtheboy@gmail.com", "subject": "Test from Bible",
                 "body": EMAIL_BODY}
RASCHKA_PAYLOAD = {
    "kind": "x_reply", "thread_id": "thread-bridge-rsi",
    "context_label": "Reply to Sebastian Raschka on RSI:",
    "text": ("the measurement problem seems like the hard part. how would "
             "anyone outside a lab tell whether a model-improved model beat "
             "what ai-assisted engineers would have shipped with the same "
             "compute? without that baseline, \"we hit rsi\" is just a claim."),
    "source": {"author": "Sebastian Raschka", "handle": "@rasbt",
               "verified": True, "age": "2h",
               "text": "The one issue I have with RSI discussion is that it "
                       "assumes once someone reached RSI, it's game over.",
               "url": "https://x.com/rasbt/status/0000000000000000001"}}

# Fake seams: privacy gate passes clean text, blocks the marker word;
# the mail executor records its calls; read-backs are switchable.
mail_calls = []
grok_queue = []
readback_ok = {"mail": True}


def fake_mail_send(to, text, subject="", origin=None, **kw):
    mail_calls.append({"to": list(to), "text": text, "subject": subject,
                       "origin": origin})
    return {"success": True, "sent_to": list(to), "thread": "thread-test-1"}


g._postcheck_fn = lambda t: (False, "BLOCK [test]: matched") if "BLOCKME" in t else (True, "PASS")
g._grok_enqueue_fn = lambda rec: grok_queue.append(rec)
g._readback_fn = lambda url: "good" in url
b._mail_send_fn = fake_mail_send
b._address_validator_fn = lambda a: (_ for _ in ()).throw(ValueError("bad address")) if ("@" not in a or " " in a) else a
b._mail_readback_fn = lambda ref: True if readback_ok["mail"] and ref == "thread-test-1" else None
set_setting("grokbot_identity", "@Cloudtheboi")
set_setting("grokbot_live_posting", "true")

# ------------------------------------------------------------ email: intake -> gates -> card
print("== email card intake (the 'Test from Bible' card, made real) ==")
br = b.Bridge()
rendered = br.submit(dict(EMAIL_PAYLOAD))
check("email card renders From/To/Subject/Body exactly",
      rendered["mail"] == {"from": "cloudtheboy@gmail.com",
                           "to": ["cloudtheboy@gmail.com"],
                           "subject": "Test from Bible", "body": EMAIL_BODY})
check("email card buttons are Send + Discard",
      rendered["buttons"] == ["Send", "Discard"])
check("email card is held for the owner's tap, and pending shows it",
      rendered["state"] == g.HELD
      and any(c["card_id"] == rendered["card_id"] for c in br.pending()))
check("intake alone never calls the mail executor", mail_calls == [])
email_id = rendered["card_id"]

# ------------------------------------------------------------ email: approve -> dispatch -> verified
print("== email approve dispatches through the real mail seam, exact ==")
out = asyncio.run(br.decide(email_id, approve=True))
check("executor called once, with the exact To / Body / Subject",
      len(mail_calls) == 1 and mail_calls[0]["to"] == ["cloudtheboy@gmail.com"]
      and mail_calls[0]["text"] == EMAIL_BODY
      and mail_calls[0]["subject"] == "Test from Bible")
check("read-back of the sent message marks the card verified (done)",
      out["state"] == g.VERIFIED and br.email_cards[email_id].state == g.VERIFIED)

# ------------------------------------------------------------ email: read-back not yet provable
print("== email read-back pending: sent is not done ==")
readback_ok["mail"] = False
br2 = b.Bridge()
cid = br2.submit(dict(EMAIL_PAYLOAD))["card_id"]
out = asyncio.run(br2.decide(cid, approve=True))
check("executor accepted but read-back cannot prove it: stays email_sent",
      out["state"] == b.EMAIL_SENT and br2.email_cards[cid].state == b.EMAIL_SENT)
readback_ok["mail"] = True
out = br2.record_result(cid, sent_ref="thread-test-1")
check("later read-back verifies it", out["state"] == g.VERIFIED)

# ------------------------------------------------------------ email: discard + gates
print("== email discard and gates: the executor is never called ==")
br3 = b.Bridge()
before = len(mail_calls)
cid = br3.submit(dict(EMAIL_PAYLOAD))["card_id"]
out = asyncio.run(br3.decide(cid, approve=False))
check("discard is logged owner_discard and never dispatches",
      out.get("detail") == "owner_discard" and len(mail_calls) == before
      and br3.email_cards[cid].state == g.DISCARDED)
bad = br3.submit({**EMAIL_PAYLOAD, "body": "   "})
check("empty-body email card is gate_blocked at intake",
      bad["state"] == g.BLOCKED)
out = asyncio.run(br3.decide(bad["card_id"], approve=True))
check("a gate-blocked email card cannot be decided into a send",
      out.get("skipped") is not None and len(mail_calls) == before)
bad2 = br3.submit({**EMAIL_PAYLOAD, "to": "not an address"})
check("a recipient the send path rejects is gate_blocked at intake",
      bad2["state"] == g.BLOCKED and len(mail_calls) == before)

print("== email executor refusal: unknown, not done ==")
b._mail_send_fn = lambda to, text, subject="", origin=None, **kw: {"success": False, "error": "nope"}
br4 = b.Bridge()
cid = br4.submit(dict(EMAIL_PAYLOAD))["card_id"]
out = asyncio.run(br4.decide(cid, approve=True))
check("send path refusal leaves the card unknown, never verified",
      out["state"] == g.UNKNOWN and br4.email_cards[cid].state == g.UNKNOWN)
b._mail_send_fn = fake_mail_send

# ------------------------------------------------------------ X: queue only, never the mailer
print("== X card through the bridge: Grok's queue only ==")
br5 = b.Bridge()
before_mail, before_grok = len(mail_calls), len(grok_queue)
rendered = br5.submit(dict(RASCHKA_PAYLOAD))
check("X reply card renders with Reply + Discard and is held",
      rendered["buttons"] == ["Reply", "Discard"] and rendered["state"] == g.HELD)
out = asyncio.run(br5.decide(rendered["card_id"], approve=True))
check("approval hands the X card to Grok's queue and nothing else",
      len(grok_queue) == before_grok + 1 and len(mail_calls) == before_mail
      and grok_queue[-1]["card_id"] == rendered["card_id"])
out = br5.record_result(rendered["card_id"],
                        destination_url="https://x.com/good/status/1")
check("Grok's URL + verified read-back marks the X card done",
      out["state"] == g.VERIFIED)
br6 = b.Bridge()
cid = br6.submit(dict(RASCHKA_PAYLOAD))["card_id"]
before_grok = len(grok_queue)
asyncio.run(br6.decide(cid, approve=False))
check("discarded X card never enters Grok's queue",
      len(grok_queue) == before_grok)

print("== intake refuses a kind it does not take ==")
try:
    br6.submit({"kind": "sms", "text": "hi"})
    check("unknown kind raises at the door", False)
except ValueError:
    check("unknown kind raises at the door", True)

# ------------------------------------------------- secrets entry routes
print("== secrets entry: the owner enters a code once, inside Xod ==")
from app.services import grokbot_secrets as gs  # noqa: E402
from types import SimpleNamespace  # noqa: E402
import json  # noqa: E402

DUMMY_PIN = "TESTPIN-49381267"   # test-only dummy; routes never echo it
fake_store = {}
gs._get_fn = lambda n: fake_store.get(n, "")
gs._set_fn = lambda n, v: fake_store.__setitem__(n, v)


class FakeApp:
    """register_routes' shape: @app.get/@app.post decorators."""

    def __init__(self):
        self.handlers = {}

    def _reg(self, method, path):
        def deco(fn):
            self.handlers[(method, path)] = fn
            return fn
        return deco

    def get(self, path):
        return self._reg("GET", path)

    def post(self, path):
        return self._reg("POST", path)


fake_app = FakeApp()
b.register_routes(fake_app)
set_secret = fake_app.handlers[("POST", "/api/grokbot/secrets")]
list_secrets = fake_app.handlers[("GET", "/api/grokbot/secrets")]
out = asyncio.run(set_secret(SimpleNamespace(name="CHAT_PIN", value=DUMMY_PIN)))
check("entering CHAT_PIN stores it and answers name + stored only",
      out == {"name": "CHAT_PIN", "stored": True}
      and DUMMY_PIN not in json.dumps(out))
out = asyncio.run(list_secrets())
check("the list surface shows the registry with stored flags, no values",
      out["secrets"][0]["name"] == "CHAT_PIN"
      and out["secrets"][0]["stored"] is True
      and DUMMY_PIN not in json.dumps(out))
try:
    asyncio.run(set_secret(SimpleNamespace(name="SOME_CODE", value=DUMMY_PIN)))
    check("entering an unknown name is refused at the route", False)
except Exception as e:
    check("entering an unknown name is refused at the route",
          getattr(e, "status_code", None) == 400)

# ------------------------------------------------------------ summary
failed = [n for n, ok in results if not ok]
print(f"\n{len(results) - len(failed)}/{len(results)} checks passed")
if failed:
    print("FAILED:")
    for n in failed:
        print(f"  - {n}")
    sys.exit(1)
