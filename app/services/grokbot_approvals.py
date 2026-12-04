"""
Grokbot approval gate + Turbo Mode (owner directive, 2026-12-02).

Spec: ~/workspace/xod-eval/GROKBOT-APPROVAL-TURBO-2026-12-02.md

WHAT THIS IS
The approval-card system Muse already uses in chat, now in Xod for
"grokbot": grokbot proposes X actions as individual cards, the owner taps
Post / Reply to approve or Discard to kill each one, and nothing goes out
without a decision. A batch presents like the screenshot that ordered
this: "Here are 6 cards: 3 posts that quote someone else's post and 3
replies. Tap Post or Reply on each one you want. If you post all 6,
you'll be at 16 for the day."

CARD CONTRACT (mirrors the Muse cards)
  1. A context label, e.g. "Reply to Sebastian Raschka on RSI:".
  2. The original post being answered: author, handle, verified mark,
     age, full text, and its link.
  3. The exact proposed text, word for word as it will post. No edits
     at press time — render_data() returns the text untouched.
  4. The posting identity, e.g. "Post @Cloudtheboi".
  5. Two buttons only: Post / Reply (approve and execute) and Discard
     (never posts, logged with reason "owner_discard").
  6. Quote posts cannot do X's built-in quote format from a card, so
     the quoted post shows up as a link at the end of the posted text
     (effective_text()). That behaviour is kept, not faked into a
     native quote.

TURBO MODE (owner directive, 2026-12-02 16:47 PT)
Some grokbot cards require sliding (carousel / swipe-to-reveal cards,
the < > slider in the screenshot). In Turbo Mode a slider card does not
wait for the owner and does not require a slide: it just hits as Reply
(auto-approve and execute), logged as decision "turbo_auto_reply" with
the card id and exact text. Normal, directly visible cards still wait
for the owner's tap. Turbo only fires for cards that passed EVERY gate
below; a gate failure on a slider card converts it to a normal held
card for the owner — never an auto-post, never a silent drop.

GATES (run in gate_pipeline() before a card is shown or auto-replied)
  1. Social post privacy gate: the exact final text runs through
     ~/workspace/hard-guards/postcheck.py. Exit 2 is BLOCK and final
     for that card: no rephrase-around, no auto-Reply. A checker that
     cannot run at all also blocks (fail closed — an unverified post
     is not a postable post).
  2. X thread reply cap: max 2 comments to the same person in the
     same thread, counted from the decision log (the record of what
     actually went out), not from local optimism.
  3. Daily counter: a batch states the running daily total
     ("you'll be at N for the day"); after each post the counter is
     read back from the destination when a reader is bound, never
     just incremented locally and trusted.
  4. Queue-aware: the queue works the whole list, not just the
     bottom/stuck card. An expired or stuck card is skipped and
     logged; it never blocks the cards behind it (standing directive
     2026-11-24, the same rule as the approval presser).

EXECUTOR IS GROK, NOT XOD (owner update, 2026-12-02 16:48 PT)
"imma have grok do these so we dont trip twitter system." Xod is the
approval gate ONLY: it never posts to X itself, and this module has
no direct-posting code path. The lifecycle of an approved card is:

    held -> queued_for_grok -> grok_posted -> verified

An approved card (tap, or Turbo auto-Reply) is handed off ONCE into
Grok's execution queue (grok_queue.jsonl, below). Grok posts through
its own route and returns the destination post/reply URL. Xod
records that URL (state grok_posted), verifies it at the
destination, and only then marks the card verified — done. No
read-back from Grok = the card stays queued/unknown, never done.
Discarded and gate-blocked cards NEVER enter Grok's queue.

HARD BOUNDARY (owner order, 2026-11-30, NOT lifted by this build)
X posting is fully stopped until the owner personally lifts it in
chat. This module therefore ships with the live handoff OFF by
default (setting "grokbot_live_posting", default false): with it
off, an approval is recorded and the card is marked
approved_not_queued — it does NOT enter Grok's queue. Turning the
live handoff on is the owner's explicit tap, separate from this
build. Tests inject a fake Grok queue seam; no test posts anywhere,
and nothing in this module can post at all.

Every decision is appended to the decision log
(DATA_DIR/grokbot_approvals/decisions.jsonl), one JSON object per
line: card id, source post link, exact text, decision (tap_post /
tap_reply / discard / turbo_auto_reply / gate_block), timestamp, and
the destination read-back URL when there is one.

Seams for tests (module-level, same pattern as muse_review._shot_fn):
  _postcheck_fn(text) -> (passed: bool, detail: str)
  _grok_enqueue_fn(record) -> None; the default appends the handoff
                         record to grok_queue.jsonl for Grok to drain
  _readback_fn(url)   -> True when the destination URL verifies as
                         the live post/reply, False/None when it
                         cannot be verified (card stays grok_posted)
  _destination_count_fn() -> int posts-so-far-today read back from
                         the destination, or None when unreadable
"""
import hashlib
import json
import logging
import os
import subprocess
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

logger = logging.getLogger("xod.grokbot_approvals")

# ------------------------------------------------------------------ settings
LIVE_SETTING = "grokbot_live_posting"      # default OFF, see module docstring
TURBO_SETTING = "grokbot_turbo_mode"       # default ON per the 2026-12-02 order
IDENTITY_SETTING = "grokbot_identity"      # e.g. "@Cloudtheboi"
THREAD_REPLY_CAP = 2                       # max comments per person per thread

POSTCHECK = Path.home() / "workspace" / "hard-guards" / "postcheck.py"
BUNDLED_POSTCHECK = Path(__file__).resolve().parent / "gate_data" / "postcheck.py"


def postcheck_path() -> Path:
    """Where the privacy gate lives on THIS machine. The owner's own
    gate wins (~/workspace/hard-guards: its patterns evolve without an
    app update); the copy bundled with the app is the fallback, so the
    gate exists on machines that never had the workspace files. (The
    2026-12-03 morning stall: the checker existed only on the build
    machine, the gate failed closed, and 18 card sightings blocked
    before anyone saw why.) An explicit XOD_POSTCHECK_PATH beats both."""
    env = os.environ.get("XOD_POSTCHECK_PATH")
    if env:
        return Path(env)
    if POSTCHECK.exists():
        return POSTCHECK
    return BUNDLED_POSTCHECK

# Card kinds and the button each kind approves with.
KIND_POST = "post"
KIND_QUOTE = "quote_post"
KIND_REPLY = "reply"
APPROVE_BUTTON = {KIND_POST: "Post", KIND_QUOTE: "Post", KIND_REPLY: "Reply"}

# Card states. The approved lifecycle is a one-way chain:
#   held -> queued_for_grok -> grok_posted -> verified (done)
HELD = "held"                    # gated clean, waiting for the owner's tap
BLOCKED = "gate_blocked"         # a gate refused it; final for this card
QUEUED_FOR_GROK = "queued_for_grok"  # approved, handed to Grok's queue
GROK_POSTED = "grok_posted"      # Grok returned a destination URL,
                                 # not yet verified at the destination
VERIFIED = "verified"            # URL read back at the destination: done
UNKNOWN = "unknown"              # Grok reported no URL / a failure:
                                 # not done, never quietly retried by Xod
DISCARDED = "discarded"          # the owner tapped Discard; never queued
APPROVED_HELD = "approved_not_queued"  # approved, live handoff off:
                                 # recorded, does NOT enter Grok's queue
EXPIRED = "expired"              # showing ended before any decision
STUCK = "stuck"                  # presenter marked it unpressable/expired UI

DECISIONS = ("tap_post", "tap_reply", "discard", "turbo_auto_reply",
             "gate_block", "grok_posted", "verified",
             "tool_permission_allow", "secret_fill",
             "secret_awaiting_owner")

# Test seams (see module docstring).
_postcheck_fn: Optional[Callable[[str], Tuple[bool, str]]] = None
_grok_enqueue_fn: Optional[Callable[[Dict[str, Any]], None]] = None
_readback_fn: Optional[Callable[[str], Optional[bool]]] = None
_destination_count_fn: Optional[Callable[[], Optional[int]]] = None


def live_posting() -> bool:
    """Live posting is OFF unless the owner has explicitly turned it
    on (the 2026-11-30 X stop is not lifted by this build)."""
    from app.services.storage import get_setting
    return str(get_setting(LIVE_SETTING, "false")).lower() == "true"


def turbo_mode() -> bool:
    from app.services.storage import get_setting
    return str(get_setting(TURBO_SETTING, "true")).lower() != "false"


def identity() -> str:
    from app.services.storage import get_setting
    return str(get_setting(IDENTITY_SETTING, "") or "")


# ------------------------------------------------------------------ the card
@dataclass
class SourcePost:
    author: str
    handle: str                      # with or without "@"; rendered with one
    text: str
    url: str
    verified: bool = False
    age: str = ""                    # display age, e.g. "2h"

    def render(self) -> Dict[str, Any]:
        h = self.handle if self.handle.startswith("@") else "@" + self.handle
        return {"author": self.author, "handle": h,
                "verified": self.verified, "age": self.age,
                "text": self.text, "url": self.url}


@dataclass
class Card:
    kind: str                        # KIND_POST / KIND_QUOTE / KIND_REPLY
    text: str                        # exact proposed text, word for word
    context_label: str = ""          # e.g. "Reply to Sebastian Raschka on RSI:"
    source: Optional[SourcePost] = None
    slider: bool = False             # carousel / swipe-to-reveal card
    thread_id: str = ""              # thread the reply lands in (cap gate)
    expires_at: Optional[float] = None
    card_id: str = ""
    state: str = HELD
    gate_detail: str = ""
    readback_url: Optional[str] = None

    def __post_init__(self):
        if self.kind not in APPROVE_BUTTON:
            raise ValueError(f"unknown grokbot card kind '{self.kind}'")
        if not self.card_id:
            seed = "|".join([self.kind, self.text,
                             self.source.url if self.source else "",
                             str(time.time_ns())])
            self.card_id = "grok-" + hashlib.sha256(
                seed.encode()).hexdigest()[:16]

    @property
    def approve_button(self) -> str:
        return APPROVE_BUTTON[self.kind]

    @property
    def thread_person(self) -> str:
        """Who the thread-cap gate counts against: the source author."""
        if not self.source:
            return ""
        h = self.source.handle
        return h if h.startswith("@") else "@" + h

    def effective_text(self) -> str:
        """The exact text that will post. Quote posts carry the quoted
        post as a link at the end (cards cannot do X's native quote)."""
        if self.kind == KIND_QUOTE and self.source and self.source.url:
            if self.source.url not in self.text:
                return self.text.rstrip() + "\n\n" + self.source.url
        return self.text

    def render_data(self) -> Dict[str, Any]:
        """Everything a presenter needs to draw the card, in one place.
        The proposed text is returned untouched — no edits at press
        time, ever."""
        return {
            "card_id": self.card_id,
            "kind": self.kind,
            "context_label": self.context_label,
            "source": self.source.render() if self.source else None,
            "text": self.text,
            "effective_text": self.effective_text(),
            "identity": identity(),
            "buttons": [self.approve_button, "Discard"],
            "slider": self.slider,
            "state": self.state,
        }


# ------------------------------------------------------------------ paths/log
def _dir() -> Path:
    from app.paths import DATA_DIR
    d = DATA_DIR / "grokbot_approvals"
    d.mkdir(parents=True, exist_ok=True)
    return d


def log_path() -> Path:
    return _dir() / "decisions.jsonl"


def log_decision(card: Card, decision: str, detail: str = "") -> Dict[str, Any]:
    """Append one decision row. A failed write is logged and swallowed:
    the log must never break the queue (same rule as muse_review.audit)."""
    if decision not in DECISIONS:
        raise ValueError(f"unknown grokbot decision '{decision}'")
    rec = {
        "ts": time.time(),
        "card_id": card.card_id,
        "kind": card.kind,
        "source_url": card.source.url if card.source else "",
        "thread_id": card.thread_id,
        "thread_person": card.thread_person,
        "text": card.effective_text(),
        "decision": decision,
        "detail": detail,
        "readback_url": card.readback_url,
        "slider": card.slider,
    }
    try:
        with open(log_path(), "a") as fh:
            fh.write(json.dumps(rec, default=str) + "\n")
    except Exception as e:  # pragma: no cover - filesystem failure only
        logger.warning(f"grokbot decision log write failed: {e}")
    return rec


def read_decisions() -> List[Dict[str, Any]]:
    p = log_path()
    if not p.exists():
        return []
    rows = []
    for line in open(p):
        line = line.strip()
        if line:
            try:
                rows.append(json.loads(line))
            except json.JSONDecodeError:
                continue
    return rows


# ------------------------------------------------- tool-permission prompts
# Bible's own MCP tool permissions are not cards: before a card can
# even surface, the Grok Bot app shows "Allow Bible to send from
# <tool>?" with Deny / Always allow / Allow once, and the queue
# stalls behind it (owner's screenshots, 2026-12-03). Xod presses
# Always allow itself (the owner's standing grant-once intent) from
# services/grokbot_app.py / partner/grokbot_ax.py; the press is
# recorded HERE, in the same decision log as the card presses, so
# the audit trail is one file. A permission press carries no post
# content and is NOT a post: its decision kind is counted by
# neither the thread-cap gate (grok_posted / verified rows only)
# nor the daily post counter, and it never runs the privacy gate.

def prompt_id(tool: str, subtitle: str) -> str:
    """Stable id for one tool-permission showing. Must match
    grokbot_app._prompt_id and grokbot_ax._prompt_id exactly: the
    same prompt read by either hand carries the same id."""
    full = "\n".join([tool, subtitle])
    return "grokbot-perm-" + hashlib.sha256(full.encode()).hexdigest()[:16]


def log_tool_permission(tool: str, title: str, subtitle: str) -> Dict[str, Any]:
    """Append one tool-permission press row (decision
    tool_permission_allow) with the prompt's title and subtitle.
    Same swallow-on-write-failure rule as log_decision."""
    rec = {
        "ts": time.time(),
        "card_id": prompt_id(tool, subtitle),
        "kind": "tool_permission",
        "source_url": "",
        "thread_id": "",
        "thread_person": "",
        "text": subtitle,
        "decision": "tool_permission_allow",
        "detail": f"{title} [{tool}]",
        "readback_url": "",
        "slider": False,
    }
    try:
        with open(log_path(), "a") as fh:
            fh.write(json.dumps(rec, default=str) + "\n")
    except Exception as e:  # pragma: no cover - filesystem failure only
        logger.warning(f"grokbot decision log write failed: {e}")
    return rec


def tool_permissions_today() -> int:
    """How many tool-permission prompts Xod has granted today
    (local day), counted from the decision log. Deliberately NOT
    part of posts_today: a permission grant is not a post and must
    never consume the daily post counter."""
    start = time.mktime(time.localtime()[:3] + (0, 0, 0, 0, 0, -1))
    return sum(1 for r in read_decisions()
               if r.get("decision") == "tool_permission_allow"
               and float(r.get("ts") or 0) >= start)


# ------------------------------------------------------- secrets cards
# Bible also presents "Secrets" cards (owner's screenshot,
# 2026-12-03): a named code (the X Chat PIN, field CHAT_PIN) with a
# secure field and a Submit button, and waits. Xod fills the field
# from its Keychain-backed store (services/grokbot_secrets.py) and
# presses Submit itself. A fill is recorded HERE, in the same
# decision log, as decision secret_fill — with the secret NAME,
# the timestamp, and the app the code belongs to. THE VALUE IS
# NEVER LOGGED: not in the row, not in its detail, nowhere. A fill
# is not a post: it never runs the privacy gate (a PIN is not post
# text) and it is counted by neither the thread-cap gate nor the
# daily post counter. A card naming a secret Xod does not know, or
# knows but holds no value for, is logged secret_awaiting_owner
# and left untouched — Xod never guesses a code.

def secret_id(name: str, title: str) -> str:
    """Stable id for one Secrets-card showing. Must match
    grokbot_app._secret_id and grokbot_ax._secret_id exactly."""
    full = "\n".join([name, title])
    return "grokbot-secret-" + hashlib.sha256(full.encode()).hexdigest()[:16]


def _log_secret(name: str, title: str, app: str, decision: str,
                detail: str) -> Dict[str, Any]:
    """One secrets row in the decision log. The row's text is
    empty by construction: a secret value has no place in it."""
    rec = {
        "ts": time.time(),
        "card_id": secret_id(name, title),
        "kind": "secret",
        "source_url": "",
        "thread_id": "",
        "thread_person": "",
        "text": "",
        "decision": decision,
        "detail": detail,
        "readback_url": "",
        "slider": False,
        "secret_name": name,
        "app": app,
    }
    try:
        with open(log_path(), "a") as fh:
            fh.write(json.dumps(rec, default=str) + "\n")
    except Exception as e:  # pragma: no cover - filesystem failure only
        logger.warning(f"grokbot decision log write failed: {e}")
    return rec


def log_secret_fill(name: str, title: str, app: str) -> Dict[str, Any]:
    """Append one secret_fill row: the watcher filled the named
    secret's field from the store and pressed Submit."""
    return _log_secret(name, title, app, "secret_fill",
                       f"filled {name} for {app or 'the app'} "
                       f"from the stored code and pressed Submit")


def log_secret_awaiting(name: str, title: str, app: str,
                        reason: str) -> Dict[str, Any]:
    """Append one secret_awaiting_owner row: a Secrets card Xod
    left untouched (unknown name, or no value stored), for the
    owner to see and act on."""
    return _log_secret(name, title, app, "secret_awaiting_owner", reason)


def secrets_filled_today() -> int:
    """How many Secrets cards Xod has filled today (local day),
    counted from the decision log, alongside
    tool_permissions_today(). Deliberately NOT part of
    posts_today: filling a code is not a post."""
    start = time.mktime(time.localtime()[:3] + (0, 0, 0, 0, 0, -1))
    return sum(1 for r in read_decisions()
               if r.get("decision") == "secret_fill"
               and float(r.get("ts") or 0) >= start)


# ------------------------------------------------------------------ the gates
def run_postcheck(text: str) -> Tuple[bool, str]:
    """Gate 1: the social post privacy gate on the EXACT final text.
    Exit 2 is BLOCK and final. A checker that cannot run blocks too —
    fail closed, never fail open."""
    if _postcheck_fn is not None:
        return _postcheck_fn(text)
    path = postcheck_path()
    if not path.exists():
        return False, f"privacy gate unavailable: {path} not found"
    try:
        proc = subprocess.run(
            [sys.executable, str(path), text],
            capture_output=True, text=True, timeout=30)
    except Exception as e:
        return False, f"privacy gate could not run: {e}"
    out = (proc.stdout or proc.stderr or "").strip()
    if proc.returncode == 2:
        return False, out or "BLOCK: privacy gate"
    if proc.returncode != 0:
        return False, f"privacy gate error (exit {proc.returncode}): {out}"
    return True, out or "PASS"


def thread_cap_reached(card: Card,
                       decisions: Optional[List[Dict[str, Any]]] = None
                       ) -> bool:
    """Gate 2: max THREAD_REPLY_CAP comments to the same person in the
    same thread, counted from cards Grok actually posted (the
    grok_posted / verified rows, which carry the read-back URL)."""
    if card.kind != KIND_REPLY or not card.thread_id:
        return False
    rows = decisions if decisions is not None else read_decisions()
    # Count distinct read-back URLs, not distinct card ids: one post
    # logs grok_posted + verified under the SAME url (one post), while
    # the presser can post the same content-stable card in two separate
    # showings, each with its own read-back URL (two posts).
    posted_urls = {r.get("readback_url") for r in rows
                   if r.get("decision") in ("grok_posted", "verified")
                   and r.get("readback_url")
                   and r.get("thread_id") == card.thread_id
                   and r.get("thread_person") == card.thread_person}
    return len(posted_urls) >= THREAD_REPLY_CAP


def gate_pipeline(card: Card,
                  decisions: Optional[List[Dict[str, Any]]] = None
                  ) -> Tuple[bool, str]:
    """Every gate, in order. Returns (passed, detail). A block is
    final for the card: the caller logs gate_block and never
    rephrases around it."""
    ok, detail = run_postcheck(card.effective_text())
    if not ok:
        return False, f"privacy gate: {detail}"
    if thread_cap_reached(card, decisions):
        return False, (f"thread reply cap: already {THREAD_REPLY_CAP} "
                       f"comments to {card.thread_person} in thread "
                       f"{card.thread_id}")
    return True, "gates pass"


# ------------------------------------------------------------------ the counter
def posts_today(local_count: int = 0) -> int:
    """Gate 3's read-back: the daily total is read back from the
    destination when a reader is bound; the local count is only the
    fallback, and which one answered is the caller's to log."""
    if _destination_count_fn is not None:
        got = _destination_count_fn()
        if got is not None:
            return int(got)
    return int(local_count)


def projected_total(current_today: int, batch: List[Card]) -> int:
    """Daily-counter math: approving the whole batch lands the owner
    at current + (cards in the batch that could still post). Blocked
    and discarded cards never count."""
    live = [c for c in batch if c.state in
            (HELD, APPROVED_HELD, QUEUED_FOR_GROK, GROK_POSTED)]
    return int(current_today) + len(live)


def batch_summary(batch: List[Card], current_today: int) -> str:
    """The batch line from the screenshot, verbatim in shape:
    'Here are 6 cards: 3 posts that quote someone else's post and 3
    replies. Tap Post or Reply on each one you want. If you post
    all 6, you'll be at 16 for the day.'"""
    quotes = sum(1 for c in batch if c.kind == KIND_QUOTE)
    posts = sum(1 for c in batch if c.kind == KIND_POST)
    replies = sum(1 for c in batch if c.kind == KIND_REPLY)
    parts = []
    if quotes:
        parts.append(f"{quotes} post{'s' if quotes != 1 else ''} that "
                     f"quote someone else's post")
    if posts:
        parts.append(f"{posts} post{'s' if posts != 1 else ''}")
    if replies:
        parts.append(f"{replies} repl{'ies' if replies != 1 else 'y'}")
    n = len(batch)
    return (f"Here are {n} cards: {' and '.join(parts)}. "
            f"Tap Post or Reply on each one you want. "
            f"If you post all {n}, you'll be at "
            f"{projected_total(current_today, batch)} for the day.")


# ------------------------------------------------------- Grok handoff
def grok_queue_path() -> Path:
    return _dir() / "grok_queue.jsonl"


def grok_queue_records() -> List[Dict[str, Any]]:
    """Handoff records waiting for (or already taken by) Grok."""
    p = grok_queue_path()
    if not p.exists():
        return []
    out = []
    for line in open(p):
        line = line.strip()
        if line:
            try:
                out.append(json.loads(line))
            except json.JSONDecodeError:
                continue
    return out


def _handoff(card: Card) -> str:
    """Hand one approved card to Grok's execution queue, once.
    Xod never posts: this only writes the handoff record Grok
    drains. With the live handoff off, the approval is recorded
    and the card does NOT enter the queue."""
    if not live_posting():
        card.state = APPROVED_HELD
        return card.state
    record = {
        "card_id": card.card_id,
        "kind": card.kind,
        "text": card.effective_text(),
        "source_url": card.source.url if card.source else "",
        "thread_id": card.thread_id,
        "identity": identity(),
        "queued_ts": time.time(),
    }
    if _grok_enqueue_fn is not None:
        _grok_enqueue_fn(record)
    else:
        with open(grok_queue_path(), "a") as fh:
            fh.write(json.dumps(record, default=str) + "\n")
    card.state = QUEUED_FOR_GROK
    return card.state


def record_grok_result(queue: "ApprovalQueue", card_id: str,
                       destination_url: Optional[str]) -> Dict[str, Any]:
    """Grok's half of the contract: after posting through its own
    route it returns the destination URL. Xod records it
    (grok_posted), then verifies at the destination; only a
    verified URL marks the card done. No URL = unknown, not done."""
    card = next((c for c in queue.cards if c.card_id == card_id), None)
    if card is None:
        raise KeyError(f"no grokbot card '{card_id}'")
    if card.state != QUEUED_FOR_GROK:
        return {"card_id": card_id, "skipped": f"state is {card.state}",
                "state": card.state}
    if not destination_url:
        card.state = UNKNOWN
        return {"card_id": card_id, "state": card.state,
                "detail": "grok returned no destination URL: unknown, "
                          "not done"}
    card.readback_url = destination_url
    card.state = GROK_POSTED
    log_decision(card, "grok_posted",
                 "destination URL returned by grok")
    verify_card(card)
    return {"card_id": card_id, "state": card.state,
            "readback_url": destination_url}


def verify_card(card: Card) -> str:
    """Read back a grok_posted card at its destination URL. Only a
    positive verification moves it to verified (done); anything
    else leaves it grok_posted, honestly not done yet."""
    if card.state != GROK_POSTED or not card.readback_url:
        return card.state
    ok = _readback_fn(card.readback_url) if _readback_fn else None
    if ok:
        card.state = VERIFIED
        log_decision(card, "verified",
                     "destination read-back confirmed the live post")
    return card.state


# ------------------------------------------------------------------ the queue
class ApprovalQueue:
    """Queue-aware: works the whole list. Expired or stuck cards are
    skipped and logged, never allowed to block the cards behind them."""

    def __init__(self, cards: Optional[List[Card]] = None):
        self.cards: List[Card] = list(cards or [])

    def enqueue(self, card: Card) -> Card:
        """Run the gate pipeline as the card arrives. A gate failure
        blocks the card outright (final) — including slider cards,
        which are converted to blocked, never auto-replied and never
        silently held as if clean."""
        ok, detail = gate_pipeline(card)
        card.gate_detail = detail
        if not ok:
            card.state = BLOCKED
            log_decision(card, "gate_block", detail)
        self.cards.append(card)
        return card

    def _actionable(self, card: Card, now: float) -> Optional[str]:
        """None when the card can be decided now, else why it is
        skipped. Skipping is per-card: the queue moves on."""
        if card.state == EXPIRED:
            return "expired"
        if card.state in (VERIFIED, DISCARDED, BLOCKED, UNKNOWN,
                          QUEUED_FOR_GROK, GROK_POSTED,
                          APPROVED_HELD):
            return f"already {card.state}"
        if card.state == STUCK:
            return "stuck"
        if card.expires_at is not None and card.expires_at <= now:
            card.state = EXPIRED
            return "expired"
        return None

    def process_turbo(self, now: Optional[float] = None) -> List[Dict[str, Any]]:
        """Turbo Mode pass: every slider card that passed its gates
        hits as Reply, without a slide and without waiting for a tap.
        Non-slider cards are untouched — they still wait for the
        owner. Blocked slider cards stay blocked (their enqueue-time
        gate failure already converted them out of the auto path)."""
        now = time.time() if now is None else now
        out = []
        if not turbo_mode():
            return out
        for card in self.cards:
            if not card.slider or card.kind != KIND_REPLY:
                continue
            skip = self._actionable(card, now)
            if skip:
                if skip in ("stuck", "expired"):
                    out.append({"card_id": card.card_id,
                                "skipped": skip})
                continue
            # Re-run the gates at fire time: a card gated clean at
            # enqueue can have hit the thread cap since.
            ok, detail = gate_pipeline(card)
            if not ok:
                card.state = BLOCKED
                card.gate_detail = detail
                log_decision(card, "gate_block", detail)
                out.append({"card_id": card.card_id,
                            "skipped": "gate_block", "detail": detail})
                continue
            _handoff(card)
            rec = log_decision(card, "turbo_auto_reply",
                               "turbo mode: slider card auto-replied; "
                               f"state={card.state}")
            out.append(rec)
        return out

    def decide(self, card_id: str, approve: bool,
               now: Optional[float] = None) -> Dict[str, Any]:
        """The owner's tap on one card. Approve hands the card to
        Grok's queue once (or records the approval while the live
        handoff is off); Discard
        never executes, never enters Grok's queue, and is logged
        as owner_discard."""
        now = time.time() if now is None else now
        card = next((c for c in self.cards if c.card_id == card_id), None)
        if card is None:
            raise KeyError(f"no grokbot card '{card_id}'")
        skip = self._actionable(card, now)
        if skip:
            return {"card_id": card_id, "skipped": skip,
                    "state": card.state}
        if not approve:
            card.state = DISCARDED
            return log_decision(card, "discard", "owner_discard")
        decision = "tap_reply" if card.kind == KIND_REPLY else "tap_post"
        _handoff(card)
        return log_decision(card, decision, f"owner tap; state={card.state}")

    def verify_pending(self) -> List[str]:
        """Re-verify every grok_posted card still awaiting its
        destination read-back; returns the card ids that verified."""
        out = []
        for c in self.cards:
            if c.state == GROK_POSTED and verify_card(c) == VERIFIED:
                out.append(c.card_id)
        return out

    def pending(self, now: Optional[float] = None) -> List[Card]:
        """Cards still waiting for the owner, in order, with stuck
        and expired cards skipped rather than head-of-line blocking."""
        now = time.time() if now is None else now
        return [c for c in self.cards
                if self._actionable(c, now) is None]


def status() -> Dict[str, Any]:
    rows = read_decisions()
    stored: List[str] = []
    try:
        from app.services import grokbot_secrets
        stored = grokbot_secrets.stored_names()
    except Exception:
        stored = []
    return {
        "live_posting": live_posting(),
        "turbo_mode": turbo_mode(),
        "identity": identity(),
        "decisions_logged": len(rows),
        "secrets_stored": stored,
        "secrets_filled_today": secrets_filled_today(),
        "log": str(log_path()),
    }
