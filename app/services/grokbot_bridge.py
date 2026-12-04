"""
SUPERSEDED as the delivery mechanism (owner correction, 2026-12-02
21:11 PT: "xod is meant to click them just like muse"). The live
mechanism is the presser surface in app/services/grokbot_app.py
(Partner side: partner/grokbot_ax.py): Xod reads Bible's cards in
the Grok Bot app window itself and presses Post / Reply / Send
there, exactly as it presses Muse's cards — Bible submits nothing
to Xod and Grok executes nothing on Xod's behalf. This bridge is
kept, not deleted: its HTTP intake stays available for any future
caller, and the gate it exercises
(app/services/grokbot_approvals.py) is the same gate the presser
enforces before every press, so its tests stay valid.

Grokbot bridge: the wiring that makes Grok Bot / Bible cards REAL
(owner directive, 2026-12-02, after the live mock-card test).

WHY THIS EXISTS
Proven live on 2026-12-02: Bible/Grok Bot can DRAW approval cards —
X post cards in the morning, a Mail "Test from Bible" card in the
evening — but pressing Post / Send on a drawn card executes nothing.
The Mail test card was checked end to end: Gmail held zero trace of
the email and Muse held zero pending approvals, while the same
email sent through the real route landed in the owner's inbox
unread minutes later. A card drawn in a chat is a picture of an
approval, not an approval. This bridge is the real thing behind
the picture:

  1. INTAKE — Grok Bot / Bible POSTs a proposed card here instead
     of drawing a mock (POST /api/grokbot/cards). The card lands in
     the grokbot approval queue (services/grokbot_approvals.py) and
     passes every gate BEFORE it can be shown: the postcheck
     privacy gate on the exact social text, the X thread reply
     cap, the daily counter. Email cards carry From / To / Subject /
     Body exactly as the screenshot card showed them.
  2. DECISION — the owner's tap is recorded through the decision
     endpoint (POST /api/grokbot/cards/{id}/decide). Discard means
     never executed, logged as owner_discard, same as the gate.
  3. EXECUTOR DISPATCH — approval is the only thing that executes:
       * EMAIL cards go through this tree's REAL existing mail send
         path: app.services.agent_mail.send, bound at the single
         seam _mail_send_fn below. This module invents no mailer.
       * X cards go to Grok's execution queue ONLY, through the
         gate module's own handoff. There is no X posting code in
         this module, and the gate's live handoff still defaults
         OFF (setting grokbot_live_posting) under the owner's
         standing 2026-11-30 X stop.
  4. READ-BACK — a card is done only on destination proof:
       * X: Grok returns the destination URL (record_grok_result
         in the gate module); a verified read-back marks it done.
       * EMAIL: the send returns a thread reference; the sent
         message is read back from Agent Mail's own store
         (agent_mail.thread, an out row with status "sent") and
         only that marks the card verified.

THE EMAIL BINDING, NAMED PLAINLY
_mail_send_fn(to, text, subject=...) defaults to
app.services.agent_mail.send — Xod's Agent Mail, the only mail
send path in this tree. It is async and returns
{"success": bool, "sent_to": [...], "thread": str, ...}.
Agent Mail delivers to agent addresses (its ADDRESS_RE accepts
ordinary address shapes, e.g. cloudtheboy@gmail.com parses), but
delivery to a plain Gmail inbox is the relay's business, not a
guarantee this bridge makes: a send the path reports as failed or
queued leaves the card email_sent/unknown, never verified, until
the read-back finds a sent row. If a Gmail-backed sender is ever
bound, it is bound at THIS seam and nowhere else.

Card kinds accepted at intake (payload "kind"):
  "x_reply" / "reply"   -> gate KIND_REPLY  (button: Reply)
  "x_quote" / "quote_post" -> gate KIND_QUOTE (button: Post)
  "x_post" / "post"     -> gate KIND_POST   (button: Post)
  "email"               -> EmailCard        (button: Send)

The queue is in-memory (same as ApprovalQueue): a backend restart
drops un-decided cards, and Grok Bot must re-submit them. Decided
cards are in the decision logs, which survive.

Seams for tests (module-level, same pattern as the gate module):
  _mail_send_fn(to, text, subject=...) -> dict or awaitable dict;
      the default binds agent_mail.send on first use
  _mail_readback_fn(sent_ref) -> True when the sent message reads
      back from Agent Mail's store; default uses agent_mail.thread
"""
import asyncio
import hashlib
import json
import logging
import time
from dataclasses import dataclass
from typing import Any, Callable, Dict, List, Optional, Tuple

from app.services import grokbot_approvals as gate

logger = logging.getLogger("xod.grokbot_bridge")

KIND_EMAIL = "email"
EMAIL_BUTTON = "Send"

# Email card states reuse the gate's vocabulary, plus one:
EMAIL_SENT = "email_sent"        # executor accepted it, awaiting read-back
                                 # (the email analogue of gate.GROK_POSTED)
BRIDGE_DECISIONS = ("submit", "tap_send", "discard", "gate_block",
                    "email_sent", "verified")

_X_KINDS = {"x_reply": gate.KIND_REPLY, "reply": gate.KIND_REPLY,
            "x_quote": gate.KIND_QUOTE, "quote_post": gate.KIND_QUOTE,
            "x_post": gate.KIND_POST, "post": gate.KIND_POST}

# Test seams (see module docstring).
_mail_send_fn: Optional[Callable[..., Any]] = None
_mail_readback_fn: Optional[Callable[[str], Optional[bool]]] = None
_address_validator_fn: Optional[Callable[[str], Any]] = None


def _validate_address(addr: str) -> Any:
    """The send path's own address rule (agent_mail.parse_address),
    behind a seam so tests do not drag the mail stack's imports in.
    An ImportError here means the validator itself is unavailable in
    this environment, which is NOT a recipient rejection."""
    if _address_validator_fn is not None:
        return _address_validator_fn(addr)
    from app.services import agent_mail
    return agent_mail.parse_address(addr)


# ------------------------------------------------------------------ email card
@dataclass
class EmailCard:
    """One proposed email, exactly as the screenshot card showed it:
    From, To, Subject, Body — word for word, no edits at press time."""
    from_addr: str
    to: List[str]
    subject: str
    body: str
    card_id: str = ""
    state: str = gate.HELD
    gate_detail: str = ""
    sent_ref: Optional[str] = None       # thread id returned by the send path

    def __post_init__(self):
        if not self.card_id:
            seed = "|".join([self.from_addr, ",".join(self.to),
                             self.subject, self.body, str(time.time_ns())])
            self.card_id = "grok-" + hashlib.sha256(
                seed.encode()).hexdigest()[:16]

    def render_data(self) -> Dict[str, Any]:
        return {
            "card_id": self.card_id,
            "kind": KIND_EMAIL,
            "mail": {"from": self.from_addr, "to": list(self.to),
                     "subject": self.subject, "body": self.body},
            "text": self.body,
            "buttons": [EMAIL_BUTTON, "Discard"],
            "state": self.state,
        }


# ------------------------------------------------------------------ bridge log
def _log(card_id: str, kind: str, decision: str, detail: str = "",
         sent_ref: Optional[str] = None) -> Dict[str, Any]:
    """One JSON line per bridge event, beside the gate's own log.
    A failed write is logged and swallowed: the log must never
    break the bridge (same rule as grokbot_approvals.log_decision)."""
    if decision not in BRIDGE_DECISIONS:
        raise ValueError(f"unknown bridge decision '{decision}'")
    rec = {"ts": time.time(), "card_id": card_id, "kind": kind,
           "decision": decision, "detail": detail, "sent_ref": sent_ref}
    try:
        with open(gate._dir() / "bridge_decisions.jsonl", "a") as fh:
            fh.write(json.dumps(rec, default=str) + "\n")
    except Exception as e:  # pragma: no cover - filesystem failure only
        logger.warning(f"grokbot bridge log write failed: {e}")
    return rec


# ------------------------------------------------------------------ email gates
def gate_email(card: EmailCard) -> Tuple[bool, str]:
    """Email gates, in order. The postcheck privacy gate is a SOCIAL
    gate and deliberately does NOT run here — an email the owner
    taps Send on is the owner's own mail, gated by the tap itself.
    What runs instead is the send path's own shape, checked before
    the card is ever shown, so an un-sendable card never pretends:
      - From, To, Subject and Body all present and non-empty;
      - every recipient parses under Agent Mail's address rule
        (agent_mail.parse_address, the executor's own validator);
      - size inside the send path's caps (subject 200, text 20000 —
        the same caps agent_mail.send applies, checked here so the
        card the owner approves is the email that goes out, exact)."""
    if not (card.from_addr or "").strip():
        return False, "email gate: From is empty"
    if not card.to:
        return False, "email gate: To is empty"
    if not (card.subject or "").strip():
        return False, "email gate: Subject is empty"
    if not (card.body or "").strip():
        return False, "email gate: Body is empty"
    if len(card.subject) > 200:
        return False, "email gate: Subject over the send path's 200-char cap"
    if len(card.body) > 20000:
        return False, "email gate: Body over the send path's 20000-char cap"
    try:
        for addr in card.to:
            _validate_address(addr)
    except ImportError as e:
        return False, f"email gate: address validator unavailable: {e}"
    except Exception as e:
        return False, f"email gate: recipient rejected by the send path: {e}"
    return True, "gates pass"


# ------------------------------------------------------------------ executor seams
def _bind_mail_send() -> Callable[..., Any]:
    """The named binding: the tree's real mail send path.
    app.services.agent_mail.send(to, text, subject=..., origin=...)
    — async, returns {"success": bool, "sent_to": [...],
    "thread": str, ...}. Bound lazily so importing this module
    never drags the mail stack in before it is needed."""
    global _mail_send_fn
    if _mail_send_fn is None:
        from app.services import agent_mail
        _mail_send_fn = agent_mail.send
    return _mail_send_fn


def _mail_readback(sent_ref: str) -> Optional[bool]:
    """Default email read-back: the sent message must be findable in
    Agent Mail's own store — an out row, status "sent", on the
    thread the send returned. Anything else is not proof."""
    if _mail_readback_fn is not None:
        return _mail_readback_fn(sent_ref)
    try:
        from app.services import agent_mail
        rows = agent_mail.thread(sent_ref, mark_read=False)
    except Exception as e:
        logger.warning(f"grokbot email read-back failed: {e}")
        return None
    return any(r.get("direction") == "out" and r.get("status") == "sent"
               for r in rows) or None


async def _call_mail_send(to: List[str], text: str, subject: str) -> Dict[str, Any]:
    fn = _bind_mail_send()
    res = fn(to, text, subject=subject, origin="grokbot")
    if asyncio.iscoroutine(res):
        res = await res
    return res or {}


# ------------------------------------------------------------------ intake parsing
def card_from_payload(payload: Dict[str, Any]):
    """One intake payload -> a gate Card or an EmailCard.
    Raises ValueError on a kind or shape this bridge does not take:
    a malformed proposal is refused at the door, never half-shown."""
    kind_in = str(payload.get("kind") or "").strip().lower()
    if kind_in == KIND_EMAIL:
        to = payload.get("to") or []
        if isinstance(to, str):
            to = [to]
        return EmailCard(
            from_addr=str(payload.get("from") or payload.get("from_addr") or ""),
            to=[str(a) for a in to],
            subject=str(payload.get("subject") or ""),
            body=str(payload.get("body") or payload.get("text") or ""))
    if kind_in not in _X_KINDS:
        raise ValueError(f"unknown grokbot card kind '{kind_in}'")
    src = payload.get("source") or {}
    source = None
    if src:
        source = gate.SourcePost(
            author=str(src.get("author") or ""), handle=str(src.get("handle") or ""),
            text=str(src.get("text") or ""), url=str(src.get("url") or ""),
            verified=bool(src.get("verified")), age=str(src.get("age") or ""))
    return gate.Card(
        kind=_X_KINDS[kind_in],
        text=str(payload.get("text") or ""),
        context_label=str(payload.get("context_label") or ""),
        source=source,
        slider=bool(payload.get("slider")),
        thread_id=str(payload.get("thread_id") or ""))


# ------------------------------------------------------------------ the bridge
class Bridge:
    """Holds the live queue: gate Cards for X, EmailCards for mail,
    one decision surface for both. Presenters (Xod UI, and Grok Bot
    itself when it wants a real card) read render_data() from here —
    never from a chat drawing."""

    def __init__(self):
        self.queue = gate.ApprovalQueue()
        self.email_cards: Dict[str, EmailCard] = {}

    # ------------------------------------------------ intake
    def submit(self, payload: Dict[str, Any]) -> Dict[str, Any]:
        """POST a proposed card. It is gated on arrival: a blocked
        card comes back gate_blocked and can never be decided into
        existence. Returns the card's render data + state."""
        card = card_from_payload(payload)
        if isinstance(card, EmailCard):
            ok, detail = gate_email(card)
            card.gate_detail = detail
            if not ok:
                card.state = gate.BLOCKED
                _log(card.card_id, KIND_EMAIL, "gate_block", detail)
            self.email_cards[card.card_id] = card
            _log(card.card_id, KIND_EMAIL, "submit", f"state={card.state}")
            return {**card.render_data(), "gate_detail": detail}
        self.queue.enqueue(card)          # gates run inside enqueue
        _log(card.card_id, card.kind, "submit", f"state={card.state}")
        return {**card.render_data(), "gate_detail": card.gate_detail}

    def submit_batch(self, payloads: List[Dict[str, Any]]) -> Dict[str, Any]:
        """A batch the way the screenshot presented it, with the
        daily-counter summary line over the X cards in it."""
        rendered = [self.submit(p) for p in payloads]
        x_cards = [c for c in self.queue.cards]
        return {"cards": rendered,
                "summary": gate.batch_summary(x_cards, gate.posts_today())}

    # ------------------------------------------------ decision
    async def decide(self, card_id: str, approve: bool) -> Dict[str, Any]:
        """The owner's tap, recorded. X cards delegate to the gate
        queue (approve = handoff to Grok's queue only, under the
        live-posting switch; discard = never queued). Email cards
        dispatch through the mail seam on approve and ONLY on
        approve; discard never calls the executor."""
        if card_id in self.email_cards:
            return await self._decide_email(self.email_cards[card_id], approve)
        rec = self.queue.decide(card_id, approve)   # raises KeyError if unknown
        return {"card_id": card_id, **rec}

    async def _decide_email(self, card: EmailCard, approve: bool) -> Dict[str, Any]:
        if card.state != gate.HELD:
            return {"card_id": card.card_id, "skipped": f"state is {card.state}",
                    "state": card.state}
        if not approve:
            card.state = gate.DISCARDED
            rec = _log(card.card_id, KIND_EMAIL, "discard", "owner_discard")
            return {"card_id": card.card_id, **rec}
        _log(card.card_id, KIND_EMAIL, "tap_send", "owner tap")
        res = await _call_mail_send(card.to, card.body, card.subject)
        if not res.get("success"):
            card.state = gate.UNKNOWN
            return {"card_id": card.card_id, "state": card.state,
                    "detail": f"mail send path refused: {res.get('error') or res}"}
        card.sent_ref = res.get("thread")
        card.state = EMAIL_SENT
        _log(card.card_id, KIND_EMAIL, "email_sent",
             "send path accepted; awaiting read-back", sent_ref=card.sent_ref)
        self.verify_email(card)
        return {"card_id": card.card_id, "state": card.state,
                "sent_ref": card.sent_ref}

    # ------------------------------------------------ read-back
    def record_result(self, card_id: str,
                      destination_url: Optional[str] = None,
                      sent_ref: Optional[str] = None) -> Dict[str, Any]:
        """The executor's report-back, one door for both kinds.
        X: Grok's destination URL, handed to the gate module's own
        record_grok_result. Email: the send thread reference (also
        recorded automatically at dispatch); verification reads the
        sent message back from Agent Mail's store."""
        if card_id in self.email_cards:
            card = self.email_cards[card_id]
            if sent_ref:
                card.sent_ref = sent_ref
                if card.state == gate.HELD:
                    card.state = EMAIL_SENT
            self.verify_email(card)
            return {"card_id": card_id, "state": card.state,
                    "sent_ref": card.sent_ref}
        return gate.record_grok_result(self.queue, card_id, destination_url)

    def verify_email(self, card: EmailCard) -> str:
        """Only a positive read-back of the sent message marks an
        email card verified (done). Anything else leaves it
        email_sent — sent per the executor, not yet proven."""
        if card.state != EMAIL_SENT or not card.sent_ref:
            return card.state
        if _mail_readback(card.sent_ref):
            card.state = gate.VERIFIED
            _log(card.card_id, KIND_EMAIL, "verified",
                 "sent message read back from the mail store",
                 sent_ref=card.sent_ref)
        return card.state

    # ------------------------------------------------ presenter reads
    def pending(self) -> List[Dict[str, Any]]:
        out = [c.render_data() for c in self.queue.pending()]
        out += [c.render_data() for c in self.email_cards.values()
                if c.state == gate.HELD]
        return out

    def process_turbo(self) -> List[Dict[str, Any]]:
        """Turbo Mode pass-through: slider X replies hit as Reply
        into Grok's queue, exactly as the gate defines it. Email
        cards are never turbo — mail always takes the owner's tap."""
        return self.queue.process_turbo()

    def status(self) -> Dict[str, Any]:
        return {**gate.status(),
                "email_cards_held": sum(1 for c in self.email_cards.values()
                                        if c.state == gate.HELD),
                "email_cards_total": len(self.email_cards),
                "pending_cards": len(self.pending())}


BRIDGE = Bridge()


# ------------------------------------------------------------------ routes
def register_routes(app) -> None:
    """The HTTP surface, in app/main.py's conventions (routes are
    plain @app functions there; the registration call sits beside
    the Agent Mail routes). Localhost-only like every Xod route —
    Grok Bot / Bible call it on this machine, nowhere else."""
    from fastapi import HTTPException
    from pydantic import BaseModel

    class CardIn(BaseModel):
        kind: str
        text: Optional[str] = None
        body: Optional[str] = None
        context_label: Optional[str] = ""
        source: Optional[Dict[str, Any]] = None
        slider: bool = False
        thread_id: Optional[str] = ""
        from_addr: Optional[str] = None
        to: Any = None
        subject: Optional[str] = ""

    class DecideIn(BaseModel):
        approve: bool

    class ResultIn(BaseModel):
        destination_url: Optional[str] = None
        sent_ref: Optional[str] = None

    class SecretIn(BaseModel):
        name: str
        value: str

    @app.post("/api/grokbot/cards")
    async def grokbot_submit(req: CardIn):
        payload = req.model_dump()
        if payload.get("from_addr"):
            payload["from"] = payload.pop("from_addr")
        try:
            return BRIDGE.submit(payload)
        except ValueError as e:
            raise HTTPException(status_code=400, detail=str(e))

    @app.get("/api/grokbot/cards")
    async def grokbot_pending():
        return {"cards": BRIDGE.pending()}

    @app.post("/api/grokbot/cards/{card_id}/decide")
    async def grokbot_decide(card_id: str, req: DecideIn):
        try:
            return await BRIDGE.decide(card_id, req.approve)
        except KeyError:
            raise HTTPException(status_code=404, detail="No such grokbot card.")

    @app.post("/api/grokbot/cards/{card_id}/result")
    async def grokbot_result(card_id: str, req: ResultIn):
        try:
            return BRIDGE.record_result(card_id, req.destination_url,
                                        req.sent_ref)
        except KeyError:
            raise HTTPException(status_code=404, detail="No such grokbot card.")

    @app.post("/api/grokbot/turbo")
    async def grokbot_turbo():
        return {"results": BRIDGE.process_turbo()}

    @app.get("/api/grokbot/status")
    async def grokbot_status():
        return BRIDGE.status()

    @app.get("/api/grokbot/secrets")
    async def grokbot_secrets_list():
        """The codes Xod can fill for Bible (services/
        grokbot_secrets.py): registry names, labels, and whether
        a value is stored. Names only — a value is never read
        back out through any surface."""
        from app.services import grokbot_secrets
        return {"secrets": grokbot_secrets.describe()}

    @app.post("/api/grokbot/secrets")
    async def grokbot_secrets_set(req: SecretIn):
        """The owner's one-time entry of a code, inside Xod. The
        value goes straight into the Keychain-backed store; the
        answer carries the name and the stored flag, never the
        value. An empty value removes the stored code."""
        from app.services import grokbot_secrets
        try:
            grokbot_secrets.set_value(req.name, req.value)
        except ValueError as e:
            raise HTTPException(status_code=400, detail=str(e))
        return {"name": req.name,
                "stored": grokbot_secrets.has_value(req.name)}
