"""
The Grok Bot app surface of the Muse approval presser (owner correction,
2026-12-02 21:11 PT: "xod is meant to click them just like muse").

WHAT THIS IS
Bible (the Main Bot in the Mac app "Grok Bot", bundle id
com.anysphere.sand) presents approval cards in its own window: X
quote-post cards (approve button Post), X reply cards (Reply), and a
Mail card (Send), each with Discard as the deny twin, arriving in a
carousel in batches ("Here are 6 cards: 3 posts that quote someone
else's post and 3 replies... you'll be at 16 for the day"). Those
cards are drawn by Grok Bot; nothing behind them executes on its
own. The mechanism the owner ordered is not an API and not a queue
Bible submits to: it is the SAME mechanism that presses Muse's
cards — Xod watches the app window, reads each card, and presses
Post / Reply / Send itself through macOS Accessibility. The bridge
module (services/grokbot_bridge.py) built earlier the same day is
superseded as the delivery mechanism; the gate logic in
services/grokbot_approvals.py is NOT superseded and governs every
press here (see GATES).

WHY A NEW MODULE, NOT A REGISTRATION INSIDE muse_app.py
muse_app.py is the Muse app's surface: its card signature (a group
named "Approval request for ..."), its pid (pgrep Muse), and both
of its hands are Muse-shaped — the Partner's frozen walk
(partner/partner_ax.py) finds Muse's pid and Muse's card groups,
and Xod's own walk keys on the same group label. Registering Grok
Bot inside it would need a second card signature, a second pid, and
a second Partner walk threaded through every Muse-shaped helper.
The tree's established pattern for a new surface is a sibling module
riding the same switch: services/muse_chrome.py (the Chrome
extension surface) and services/muse_options.py (chat option
widgets) each carry their own pid, card signature, scan, status and
watcher, are started from muse_app._apply(), and fold their status
into muse_app.status(). This module follows that pattern exactly:
same switch (muse_auto_approve: off / always / away, same pause),
same rubber-stamp approver gate (muse_app._review_allows, shared
stamp cache and audit), same press-claim journal
(muse_app._claim_press), same escalation route for a press that
does not verify (muse_escalate, kind card_press_unverified,
surface "grokbot_app"), and the same two hands:

  1. THE PARTNER, when a Partner build advertises the Grok Bot
     surface (its /status carries grokbot_surface: true — the
     Partner-side walk lives in partner/grokbot_ax.py, routes
     /ax/grokbot/scan and /ax/grokbot/press, client wrappers in
     partner_client.grokbot_scan / grokbot_press). The Partner only
     reads and presses; every decision is made here, exactly as in
     muse_app._partner_press_card.
  2. XOD'S OWN WALK otherwise (the MacAX backend's ax_api() against
     the Grok Bot pid), exactly as muse_app falls back to _scan.

CARD SIGNATURE (structural, like muse_options)
A card is the SMALLEST container whose subtree holds BOTH a Discard
button (the deny twin) AND an approve button whose label is Post,
Reply or Send (a split-button chevron beside Send is symbol-only
and never a candidate). Containers holding only ordinary chat text,
or the whole window (which contains smaller cards), are not cards.
A context-labelled group ("Reply to Sebastian Raschka on RSI:")
with card text but NO buttons at all is a shell: waiting on its
first sighting, stuck on later ones (the queue rule below).

THE PICKER
_pick_grokbot_button() reuses muse_app._pick_button — the
0de8b874 picker: the card's body-text button, details toggles and
chat-composer chrome are filtered out of candidacy there, then the
primary action verb wins. Two Grok Bot-specific guards wrap it:
Discard (and the Don't/Deny family) is removed from the labels
BEFORE picking, because muse_app's candidate filter does not list
"discard" and its single-candidate fallback could otherwise return
it; and the pick is accepted only when it is Post, Reply or Send —
anything else is no pick. Discard is therefore never an approve,
on any card shape. Carousel furniture (Next, <, >, Open on X,
Copy draft) is likewise removed before picking.

GATES (services/grokbot_approvals.py, unchanged)
Before an X card is pressed, its exact proposed text runs the gate
module's gate_pipeline: (1) the social post privacy gate
(postcheck.py on the exact final text; a BLOCK is final for that
card — it is left standing, the block is logged as a gate_block
decision, and the queue moves on); (2) the thread reply cap (max 2
comments to the same person in the same thread, counted from the
decision log); (3) the daily counter (the batch's "you'll be at N
for the day" line is read off the tree and carried on the entry;
posts_today is the gate module's destination-read-back counter).
Mail cards are not social posts: following the bridge's rule, the
privacy gate does NOT run on them; their gate is shape — From, To,
Subject and Body all present (read with muse_app._card_fields) —
and the owner's Send press is the execution, through Grok Bot's
own card, exactly as a Muse Gmail card's Reply press is.

TURBO MODE (owner directive, 2026-12-02 16:47 PT)
Cards in the carousel that are not the front card are slider
cards: reaching them by hand means sliding. A slider REPLY card
that passed every gate is pressed as Reply in the same pass it is
seen — no slide, no Next press, no tap from the owner — and the
decision is logged turbo_auto_reply. Slider cards of other kinds
follow the normal path below (their button is Post, not Reply).
A gate-blocked slider card is never auto-pressed: it stays held
and logged, like the gate module's process_turbo rule.

NORMAL CARDS follow Xod's existing auto-approve behaviour for
Muse cards: the muse_auto_approve switch governs (off or paused
holds everything; away mode presses only while the owner is away),
the approver's rubber stamp is taken (decide mode is the pause:
stamped and logged, nothing pressed), the press is claimed in the
shared journal so a showing is pressed at most once, and the press
goes through the Partner when it serves this surface, else Xod's
own walk.

THE QUEUE (owner directive, 2026-11-24, carried over)
The panel is a queue, not a single card. A pass classifies every
card it can see (actionable / gate_blocked / expired / stuck /
waiting), presses actionable cards, and steps over blocked,
expired and stuck cards: each is logged with its class and skip
reason, and none of them blocks the cards behind it. One card's
failure is recorded on that card alone. scan() re-enumerates after
presses (a press can advance the carousel), so the pass works the
queue as it changes, up to QUEUE_MAX_PRESSES presses.

READ-BACK (a press is not a result)
After a press the Grok Bot window is re-read. A card counts as
done (verified) only when the re-read shows it flipped — the card
now reads Posted, or "Replied to @handle", or the card is gone
from the tree. The verified outcome is written to the gate
module's decision log (decision "verified", the read-back proof
recorded in its detail), which is also what the thread-cap gate
counts. A card still showing unchanged is pressed-but-unverified:
logged as such, never as done, and escalated to Tree once per
showing (muse_escalate, card_press_unverified) like a Muse card
whose press did not verify. No read-back available = unknown,
not done.

Test mode: XOD_GROKBOT_APP_DRY_RUN=1 makes scans read-only
(nothing is ever pressed), like XOD_MUSE_APP_DRY_RUN.
"""
import asyncio
import hashlib
import logging
import os
import re
import subprocess
import threading
import time
from typing import Any, Dict, List, Optional

logger = logging.getLogger("xod.grokbot_app")

APP_NAME = "Grok Bot"
BUNDLE_ID = "com.anysphere.sand"
PROCESS_NAME = "Grok Bot"
BACKSTOP_SEC = 5.0
SCAN_TIMEOUT = 10.0
QUEUE_MAX_PRESSES = 25   # per scan() pass; a pathological panel cannot loop forever
DRY_RUN = bool(os.environ.get("XOD_GROKBOT_APP_DRY_RUN"))

APPROVE_VERBS = ("post", "reply", "send")
# The deny side of a Grok Bot card, plus the Don't/Deny family the Muse
# picker already knows. "discard" is the one muse_app's filter does NOT
# list; on these cards it is the deny twin and must never be a pick.
DENY_LABELS = {"discard", "deny", "deny all", "don't send", "cancel",
               "block", "dismiss", "no", "not now"}
# Carousel and card furniture: real buttons, never the card's action.
NAV_LABELS = {"next", "previous", "prev", "<", ">", "‹", "›", "open on x",
              "copy draft", "copy", "share"}
_HEADER_LABELS = {"post", "posted", "mail", "bible", "main bot"}
_AGE_RE = re.compile(r"^\d+[smhd]$")
_HANDLE_RE = re.compile(r"@[A-Za-z0-9_]+")
_LINK_RE = re.compile(r"^https?://\S+$")
_BATCH_TOTAL_RE = re.compile(r"you['’]?ll be at\s+(\d+)\s+for the day", re.I)
_FLIP_RE = re.compile(r"^(posted|replied to)\b", re.I)

_state: Dict[str, Any] = {"task": None, "thread": None, "loop": None,
                          "present_ids": set(), "pressed_ids": set(),
                          "verified_ids": set(),
                          "shell_seen": set(), "logged_ids": set(),
                          "seen": 0, "pressed": 0, "verified": 0,
                          "held": 0, "gate_blocked": 0, "turbo": 0,
                          "last": None, "error": None}
_start_lock = threading.Lock()

# Test seams (module-level, the muse_review._shot_fn pattern).
_pid_fn = None          # () -> Optional[int]; default _grokbot_pid
_partner_ok_fn = None   # () -> bool; default _partner_delegated


def dry_run() -> bool:
    return DRY_RUN


# ------------------------------------------------------------------ finding the app
def _grokbot_pid() -> Optional[int]:
    """The Grok Bot app's pid, by bundle id (the identity the owner
    named: com.anysphere.sand), with a process-name fallback. None
    when the app is not running — a watcher with no target is idle,
    not broken."""
    if _pid_fn is not None:
        return _pid_fn()
    try:
        import AppKit
        apps = AppKit.NSRunningApplication.runningApplicationsWithBundleIdentifier_(BUNDLE_ID)
        if apps:
            return int(apps[0].processIdentifier())
    except Exception:
        pass
    try:
        r = subprocess.run(["pgrep", "-x", PROCESS_NAME],
                           capture_output=True, text=True, timeout=5)
        pids = (r.stdout or "").split()
        if pids:
            return int(pids[0])
    except Exception:
        pass
    return None


def _ax_api():
    from app.services import muse_backends as _backends
    b = _backends.backend()
    if b is None:
        raise RuntimeError("The Grok Bot card watcher doesn't run on this platform.")
    return b.ax_api()


def _bring_forward(pid: int) -> Optional[int]:
    from app.services import muse_backends as _backends
    b = _backends.backend()
    f = getattr(b, "bring_forward", None)
    return f(pid) if f and pid else None


def _put_back(prev: Optional[int]) -> None:
    from app.services import muse_backends as _backends
    f = getattr(_backends.backend(), "put_back", None)
    if f and prev:
        f(prev)


# ------------------------------------------------------------------ the picker
def _pick_grokbot_button(labels: List[str]) -> Optional[str]:
    """The approving button on one Grok Bot card: Post, Reply or Send.

    Wraps muse_app._pick_button (the 0de8b874 picker: body-text
    buttons, details toggles and composer chrome filtered there,
    the primary action verb preferred) with the two guards this
    surface needs: the deny twin and the carousel furniture are
    removed before picking, and a pick that is not Post / Reply /
    Send is no pick at all. Discard can therefore never come back
    as an approve — not through the verb order, and not through the
    Muse picker's single-candidate fallback, which CAN return a
    lone "Discard" on the raw label list (proven in the tests)."""
    from app.services import muse_app
    kept = []
    for l in labels:
        s = str(l).strip()
        low = s.casefold()
        if not s or low in DENY_LABELS or low in NAV_LABELS \
                or low.startswith("don't ") or low.startswith("deny"):
            continue
        kept.append(s)
    pick = muse_app._pick_button(kept)
    if pick is None:
        return None
    low = pick.casefold()
    if low in DENY_LABELS or not any(low == v or low.startswith(v + " ")
                                     for v in APPROVE_VERBS):
        return None
    return pick


# ------------------------------------------------------------------ reading the tree
def _label(ax, el) -> str:
    for name in ("AXTitle", "AXDescription", "AXValue"):
        value = ax.attr(el, name)
        if value:
            return str(value)
    return ""


def _children(ax, el):
    return ax.attr(el, "AXChildren") or []


def _subtree(ax, el, depth: int = 0, out: Optional[List] = None) -> List:
    """Every element in el's subtree, in document order (el first)."""
    out = [] if out is None else out
    out.append(el)
    if depth > 48:
        return out
    for c in _children(ax, el):
        _subtree(ax, c, depth + 1, out)
    return out


def _card_parts(ax, node):
    """(texts, buttons-by-label) inside one candidate container, the
    card_info shape muse_app and the Partner walk both use."""
    texts, buttons = [], {}
    for el in _subtree(ax, node):
        role, label = str(ax.attr(el, "AXRole") or ""), _label(ax, el).strip()
        if role == "AXButton" and label:
            buttons.setdefault(label, el)
        elif label and role == "AXStaticText":
            texts.append(label)
    return texts, buttons


def _is_card_buttons(buttons: Dict[str, Any]) -> bool:
    """The card signature: a Discard deny twin AND an approve button."""
    lows = [str(l).strip().casefold() for l in buttons]
    if "discard" not in lows:
        return False
    return any(l == v or l.startswith(v + " ") for l in lows for v in APPROVE_VERBS)


def _find_card_nodes(ax, root) -> List:
    """The smallest containers in the tree that carry the card
    signature, in document order. Found from the buttons up: for
    each Discard button, climb to the first ancestor that also
    holds an approve button — that ancestor is the card. (The real
    Grok Bot tree buries cards ~20 levels deep inside one big
    transcript container, so a top-down container search either
    misses the tight card group entirely or lands on the whole
    transcript; the climb lands on the card itself.)"""
    nodes: List = []
    for el in _subtree(ax, root):
        if str(ax.attr(el, "AXRole") or "") != "AXButton":
            continue
        if _label(ax, el).strip().casefold() != "discard":
            continue
        node = el
        for _ in range(8):
            parent = ax.attr(node, "AXParent")
            if parent is None:
                break
            _, buttons = _card_parts(ax, parent)
            if buttons and _is_card_buttons(buttons):
                if parent not in nodes:
                    nodes.append(parent)
                break
            node = parent
    return nodes


def _card_fields_ax(ax, node) -> Dict[str, str]:
    """Named input fields inside a card, name -> value: an
    AXTextField / AXTextArea's name is its AXDescription or
    AXTitle (Subject, To, Message...), its value the AXValue.
    Bible's cards keep the draft in fields, not static text —
    the static texts around them are just the labels."""
    fields: Dict[str, str] = {}
    for el in _subtree(ax, node):
        role = str(ax.attr(el, "AXRole") or "")
        if role not in ("AXTextField", "AXTextArea"):
            continue
        name = str(ax.attr(el, "AXDescription") or ax.attr(el, "AXTitle") or "").strip().casefold()
        value = ax.attr(el, "AXValue")
        if name and value:
            fields[name] = str(value)
    return fields


def _carousel_sliders(ax, root, nodes: List) -> set:
    """Which of the card nodes are slider cards: a card inside a
    carousel container (a container holding 2+ cards and a Next
    button) that is not the container's front (first) card. The
    front card is on screen; every card behind it is reached by
    sliding, which is exactly what Turbo Mode exists to skip."""
    sliders = set()
    for node in nodes:
        el = node
        for _ in range(6):
            parent = ax.attr(el, "AXParent")
            if parent is None:
                break
            inside = [n for n in nodes if n in _subtree(ax, parent)]
            _, pbuttons = _card_parts(ax, parent)
            if len(inside) >= 2 and any(str(l).strip().casefold() == "next"
                                         for l in pbuttons):
                if inside[0] is not node:
                    sliders.add(node)
                break
            el = parent
    return sliders


def _batch_total(ax, root) -> Optional[int]:
    """The batch's own daily-counter line, read off the tree:
    "...you'll be at 16 for the day." None when the batch message
    is not on screen."""
    for el in _subtree(ax, root):
        if str(ax.attr(el, "AXRole") or "") == "AXStaticText":
            m = _BATCH_TOTAL_RE.search(_label(ax, el))
            if m:
                return int(m.group(1))
    return None


# ------------------------------------------------------------------ extraction
def _extract(texts: List[str], buttons: Dict[str, Any],
             fields: Optional[Dict[str, str]] = None) -> Dict[str, Any]:
    """One card's context from its texts, in screenshot order:
    context label, source author / handle / age, the source post,
    the "Replying to @handle" marker, then the proposed text. The
    proposed text is returned word for word — no edits at press
    time, ever (the gate module's card contract)."""
    from app.services import grokbot_approvals as gate
    pick = _pick_grokbot_button(list(buttons))
    context = next((t for t in texts
                    if t.endswith(":") and t.startswith("Reply to")), "")
    replying_at = next((i for i, t in enumerate(texts)
                        if t.startswith("Replying to")), None)
    identity_handle = (gate.identity() or "").casefold()
    handle, author = "", ""
    for i, t in enumerate(texts):
        if re.fullmatch(r"@[A-Za-z0-9_]+", t) and t.casefold() != identity_handle:
            handle = t
            if i and texts[i - 1].casefold() not in _HEADER_LABELS \
                    and "@" not in texts[i - 1] and len(texts[i - 1]) < 40:
                author = texts[i - 1]
            break
    if not handle and replying_at is not None:
        m = _HANDLE_RE.search(texts[replying_at])
        handle = m.group(0) if m else ""
    link = next((t for t in texts if _LINK_RE.match(t)), "")
    headers = {t.casefold() for t in texts if t.casefold() in _HEADER_LABELS}
    is_mail = "mail" in headers or (
        pick is not None and pick.casefold().startswith("send")
        and any(t.casefold().startswith(("from", "to")) for t in texts))
    if is_mail:
        kind = "email"
    elif pick is not None and pick.casefold().startswith("reply"):
        kind = gate.KIND_REPLY
    elif pick is not None and pick.casefold().startswith("post") and link:
        kind = gate.KIND_QUOTE
    elif pick is not None and pick.casefold().startswith("post"):
        kind = gate.KIND_POST
    elif context:
        kind = gate.KIND_REPLY
    else:
        kind = gate.KIND_POST

    def droppable(t: str) -> bool:
        return (t == context or t == link or t == handle or t == author
                or t.casefold() in _HEADER_LABELS or _AGE_RE.match(t)
                or t.startswith("Replying to"))

    if kind == "email":
        from app.services import muse_app
        parsed = muse_app._card_fields(" ".join(texts), texts)
        ax_fields = {str(k).strip().casefold(): str(v)
                     for k, v in (fields or {}).items()}

        def _pair_after(label: str) -> str:
            for i, t in enumerate(texts):
                if t.casefold() == label and i + 1 < len(texts) \
                        and texts[i + 1].casefold() not in _HEADER_LABELS:
                    return texts[i + 1]
            return ""

        body_pool = [t for t in texts if not droppable(t)
                     and not t.casefold().startswith(("from", "to", "cc", "bcc"))]
        body = (ax_fields.get("message") or ax_fields.get("body")
                or (max(body_pool, key=len) if body_pool else ""))
        subject = ax_fields.get("subject") or parsed.get("subject") or next(
            (t for t in body_pool if t != body), "")
        return {"kind": kind, "context_label": context, "pick": pick,
                "email": {"from": ax_fields.get("from") or parsed.get("from")
                          or _pair_after("from"),
                          "to": ax_fields.get("to") or parsed.get("to")
                          or _pair_after("to"),
                          "subject": subject, "body": body},
                "text": body, "source": None}
    if replying_at is not None:
        proposed = " ".join(texts[replying_at + 1:])
        source_pool = [t for t in texts[:replying_at] if not droppable(t)]
    else:
        pool = [t for t in texts if not droppable(t)]
        proposed = max(pool, key=len) if pool else ""
        source_pool = []
    ax_fields = {str(k).strip().casefold(): str(v)
                 for k, v in (fields or {}).items()}
    for fname in ("message", "body", "text", "reply", "post"):
        if ax_fields.get(fname):
            proposed = ax_fields[fname]   # the composer's own field is the draft, word for word
            break
    source_text = max(source_pool, key=len) if source_pool else ""
    source = None
    if handle or source_text or link:
        source = {"author": author, "handle": handle, "text": source_text,
                  "url": link, "verified": False, "age": ""}
    return {"kind": kind, "context_label": context, "pick": pick,
            "text": proposed, "source": source, "email": None}


def _card_id(kind: str, context: str, text: str, source_url: str) -> str:
    """Stable per showing (unlike the gate module's time-seeded ids):
    the same card re-read in the next pass is the same id, so a
    showing is pressed at most once and its log rows line up."""
    full = "\n".join([kind, context, text, source_url])
    return "grokbot-" + hashlib.sha256(full.encode()).hexdigest()[:16]


def _gate_card(raw: Dict[str, Any]):
    """The gate module's Card for one extracted X card, or None for
    a Mail card (gated on shape in _prepare, not by the social
    pipeline). The thread id is the source post's URL when the card
    carries one, else the context + handle: stable across showings,
    which is what the thread-cap gate counts against."""
    from app.services import grokbot_approvals as gate
    if raw["kind"] == "email":
        return None
    src = raw.get("source") or {}
    source = None
    if src:
        source = gate.SourcePost(author=src.get("author") or "",
                                 handle=src.get("handle") or "",
                                 text=src.get("text") or "",
                                 url=src.get("url") or "")
    thread = (src.get("url") or raw.get("context_label")
              or src.get("handle") or "")
    return gate.Card(kind=raw["kind"], text=raw["text"],
                     context_label=raw.get("context_label") or "",
                     source=source, slider=bool(raw.get("slider")),
                     thread_id="grokbot:" + thread,
                     card_id=raw["card_id"])


def _prepare(entry: Dict[str, Any]) -> Optional[str]:
    """Run the gates for one card. Returns None when the card may be
    pressed, else the block detail (also logged, once, as a
    gate_block decision for X cards). A block is final for the
    showing: the card is left standing and never pressed."""
    from app.services import grokbot_approvals as gate
    raw = entry["raw"]
    if raw["kind"] == "email":
        mail = raw["email"] or {}
        missing = [k for k in ("from", "to", "subject", "body")
                   if not str(mail.get(k) or "").strip()]
        if missing:
            return "email gate: " + ", ".join(missing) + " missing on the card"
        return None
    card = _gate_card(raw)
    entry["gate_card"] = card
    ok, detail = gate.gate_pipeline(card, decisions=gate.read_decisions())
    if ok:
        return None
    if entry["card_id"] not in _state["logged_ids"]:
        gate.log_decision(card, "gate_block", detail)
    return detail


# ------------------------------------------------------------------ the stamp + the log
def _stamp_allows(entry: Dict[str, Any], cid: str) -> bool:
    """The presser's approver gate, shared with Muse cards:
    muse_app._review_allows takes the rubber stamp (audit row and
    all) and holds in decide mode or while paused. Entry fields are
    set in the shape that gate reads."""
    from app.services import muse_app as _core
    entry.setdefault("type", "Grok Bot " + entry["raw"]["kind"])
    entry.setdefault("title", entry["raw"].get("context_label") or "Grok Bot card")
    entry.setdefault("what", entry["raw"].get("text") or "")
    return _core._review_allows(entry, cid)


def _log(entry: Dict[str, Any]) -> None:
    """One approvals-history row per showing, kind grokbot_app, in
    the shape muse_app._log writes for Muse cards."""
    cid = entry["card_id"]
    if cid in _state["logged_ids"]:
        return
    _state["logged_ids"].add(cid)
    raw = entry["raw"]
    try:
        from app.services import agent_log
        lines = [f"type: Grok Bot {raw['kind']}",
                 f"button: {entry.get('button') or '(none)'}",
                 f"queue class: {entry.get('queue_class') or ''}"]
        if raw.get("context_label"):
            lines.append(f"context: {raw['context_label']}")
        if entry.get("review"):
            lines.append(f"review: {entry['review'].get('decision')} — "
                         f"{entry['review'].get('reason')}")
        if entry.get("reason"):
            lines.append(f"reason: {entry['reason']}")
        if entry.get("readback"):
            lines.append(f"read-back: {entry['readback']}")
        lines += ["---", raw.get("text") or ""]
        agent_log.approval_opened(cid, "grokbot_app", "Grok Bot",
                                  f"Grok Bot {raw['kind']}: "
                                  f"{(raw.get('text') or '')[:120]}",
                                  "\n".join(lines))
        agent_log.approval_decided(
            cid, "allowed by Xod" if entry.get("verified")
            else ("pressed by Xod (unverified)" if entry.get("pressed")
                  else f"not pressed: {entry.get('reason') or 'not pressed'}"))
    except Exception as e:
        logger.debug(f"grokbot approval not logged: {e}")
    _state["last"] = {"what": raw.get("text") or "", "at": time.time(),
                      "pressed": bool(entry.get("pressed")),
                      "button": entry.get("button"), "type": raw["kind"]}


def _find_flips(ax, root) -> List[Dict[str, str]]:
    """Status groups in the tree: a card that already went out reads
    Posted, or "Replied to @handle", and carries no Discard /
    approve buttons anymore. Returns their context + texts, for
    read-back matching by the pressed card's exact text."""
    flips = []
    for el in _subtree(ax, root):
        if str(ax.attr(el, "AXRole") or "") in ("AXWindow", "AXApplication"):
            continue
        texts, buttons = _card_parts(ax, el)
        if buttons and _is_card_buttons(buttons):
            continue
        head = next((t for t in texts if _FLIP_RE.match(t)), "")
        if head and len(texts) >= 2:
            flips.append({"head": head, "texts": texts,
                          "context": next((t for t in texts
                                            if t.endswith(":")
                                            and t.startswith("Reply to")), "")})
    # smallest groups first, like cards: a big chat container can hold
    # both a status head and an old copy of the text, and only the
    # tight group around the status is the flipped card itself
    flips.sort(key=lambda f: len(f["texts"]))
    return flips


def _readback(ax, root, entry: Dict[str, Any]) -> (bool, str):
    """Re-read the window after a press. Verified only on proof:
    the card flipped (a status group now carries its exact text
    under Posted / Replied to), or the card is gone from the tree.
    Still showing unchanged = unverified, never done."""
    cid = entry["card_id"]
    nodes = _find_card_nodes(ax, root)
    for node in nodes:
        texts, buttons = _card_parts(ax, node)
        raw = _extract(texts, buttons, _card_fields_ax(ax, node))
        if _card_id(raw["kind"], raw.get("context_label") or "",
                    raw["text"], (raw.get("source") or {}).get("url") or "") == cid:
            return False, "card still showing unchanged after the press"
    for flip in _find_flips(ax, root):
        if entry["raw"]["text"] and entry["raw"]["text"] in flip["texts"]:
            return True, f"card flipped: {flip['head']}"
    return True, "card gone from the tree after the press"


READBACK_DELAY = 1.0   # a beat for the app to flip the card, as in muse_app._verify_gone


def _after_press(entry: Dict[str, Any], readback) -> None:
    """Log a landed press and its read-back. The press decision
    (tap_* / turbo_auto_reply) is written for every landed press;
    the verified row — the one the thread-cap gate counts — only
    on a verified read-back. Unverified presses escalate to Tree
    once per showing, like Muse cards (muse_app._review_outcome)."""
    from app.services import grokbot_approvals as gate
    raw, cid = entry["raw"], entry["card_id"]
    verified, proof = readback
    entry["readback"] = proof
    if raw["kind"] != "email":
        card = entry.get("gate_card") or _gate_card(raw)
        decision = ("turbo_auto_reply" if entry.get("turbo")
                    else "tap_reply" if entry.get("button") == "Reply"
                    else "tap_post")
        gate.log_decision(card, decision,
                          f"pressed {entry.get('button')} in the Grok Bot "
                          f"app; read-back: {proof}")
        if verified:
            card.readback_url = f"grokbot://card/{cid}@{int(time.time() * 1000)}"
            gate.log_decision(card, "verified",
                              f"grok bot window read-back: {proof}")
    if verified:
        entry["verified"] = True
        _state["verified"] += 1
        _state["verified_ids"].add(cid)
    else:
        try:
            from app.services import muse_escalate
            muse_escalate.escalate(
                "card_press_unverified", cid, surface="grokbot_app",
                title=raw.get("context_label") or "Grok Bot card",
                text=raw.get("text") or "", button=entry.get("button"),
                tried=[f"pressed {entry.get('button')} in the Grok Bot app",
                       "window re-read after the press"],
                reason="the press landed but the card is still showing "
                       "unchanged on the re-read; the action may not "
                       "have taken effect")
        except Exception:
            pass


# ------------------------------------------------------------------ shells (waiting / stuck)
def _find_shells(ax, root, card_nodes: List) -> List[Dict[str, Any]]:
    """Context-labelled groups with card text but no buttons at
    all: waiting on a first pass, stuck once a fronted look (or a
    second sighting) confirms no controls are coming. They are
    classified and stepped over, never pressed, never blocking."""
    out = []
    card_els = set()
    for n in card_nodes:
        card_els.update(_subtree(ax, n))
    for el in _subtree(ax, root):
        if el in card_els or str(ax.attr(el, "AXRole") or "") in (
                "AXWindow", "AXApplication"):
            continue
        texts, buttons = _card_parts(ax, el)
        context = next((t for t in texts if t.endswith(":")
                        and t.startswith("Reply to")), "")
        if not context or len(texts) < 2 or buttons:
            continue
        if any(_FLIP_RE.match(t) for t in texts):
            continue   # a flipped card (Posted / Replied to) is done, not a shell
        raw = _extract(texts, buttons)
        raw["slider"] = False
        raw["card_id"] = _card_id(raw["kind"], context, raw["text"],
                                  (raw.get("source") or {}).get("url") or "")
        out.append({"node": el, "raw": raw})
    # smallest shells only: drop any shell that contains another shell
    return [o for o in out
            if not any(p is not o and p["node"] in _subtree(ax, o["node"])
                       for p in out)]


# ------------------------------------------------------------------ one tree (own walk)
def scan_tree(ax, root, press: bool = True) -> List[Dict[str, Any]]:
    """Find Grok Bot cards in one tree, gate them, press the ones the
    rules allow. ax/root are injectable for tests, in the FakeAX
    shape of the muse_app / muse_options suites. The whole queue in
    the tree is worked: a blocked, expired or stuck card is stepped
    over, never a stop."""
    from app.services import grokbot_approvals as gate
    from app.services import muse_app as _core
    entries: List[Dict[str, Any]] = []
    nodes = _find_card_nodes(ax, root)
    sliders = _carousel_sliders(ax, root, nodes)
    batch_total = _batch_total(ax, root)
    present = set()
    for node in nodes:
        texts, buttons = _card_parts(ax, node)
        raw = _extract(texts, buttons, _card_fields_ax(ax, node))
        raw["slider"] = node in sliders
        raw["card_id"] = _card_id(raw["kind"], raw.get("context_label") or "",
                                  raw["text"],
                                  (raw.get("source") or {}).get("url") or "")
        cid = raw["card_id"]
        present.add(cid)
        entry: Dict[str, Any] = {"card_id": cid, "raw": raw,
                                 "kind": raw["kind"], "button": raw["pick"],
                                 "pressed": False, "verified": False,
                                 "readback": "", "reason": "",
                                 "queue_class": "actionable",
                                 "batch_total": batch_total,
                                 "posts_today": gate.posts_today()}
        entries.append(entry)
        _state["seen"] += 1
        what = " ".join(texts)
        if "approval has expired" in what.casefold():
            entry["queue_class"] = "expired"
            entry["button"] = None
            entry["reason"] = "expired before Xod got to it"
            _log(entry)
            continue
        if raw["pick"] is None:
            entry["queue_class"] = "waiting"
            entry["reason"] = "no button Xod may press on this card"
            _log(entry)
            continue
        block = _prepare(entry)
        if block is not None:
            entry["queue_class"] = "gate_blocked"
            entry["reason"] = block
            _state["gate_blocked"] += 1
            _log(entry)
            continue
        entry["turbo"] = bool(raw["slider"] and raw["kind"] == gate.KIND_REPLY
                              and gate.turbo_mode())
        if entry["turbo"]:
            _state["turbo"] += 1
        if cid in _state["pressed_ids"]:
            entry["reason"] = "already pressed: not pressing again"
            _log(entry)
            continue
        if not _core.enabled():
            entry["reason"] = "Muse approvals are off or paused"
            _state["held"] += 1
            _log(entry)
            continue
        if not _core.active():
            entry["reason"] = "away mode: you're at this computer"
            _state["held"] += 1
            _log(entry)
            continue
        if not press or dry_run():
            entry["decision"] = "would_press"
            entry["reason"] = ("dry run: would press %s" % raw["pick"]) \
                if dry_run() else "read-only scan: not pressed"
            _log(entry)
            continue
        if not _stamp_allows(entry, cid):
            entry["reason"] = entry.get("reason") or "held by the approver"
            _state["held"] += 1
            _log(entry)
            continue
        if not _core._claim_press(cid):
            entry["reason"] = "approval already attempted or paused"
            _log(entry)
            continue
        err = ax.perform(buttons[raw["pick"]], "AXPress")
        if err != 0:
            entry["uncertain"] = True
            entry["reason"] = f"approval outcome unknown: AXPress returned {err}"
            entry["readback"] = "not verified: the press did not report success"
            _log(entry)
            continue
        entry["pressed"] = True
        _state["pressed"] += 1
        _state["pressed_ids"].add(cid)
        if READBACK_DELAY:
            time.sleep(READBACK_DELAY)
        _after_press(entry, _readback(ax, root, entry))
        _log(entry)
    for shell in _find_shells(ax, root, nodes):
        raw = shell["raw"]
        cid = raw["card_id"]
        present.add(cid)
        cls = "stuck" if cid in _state["shell_seen"] else "waiting"
        _state["shell_seen"].add(cid)
        entry = {"card_id": cid, "raw": raw, "kind": raw["kind"],
                 "button": None, "pressed": False, "verified": False,
                 "readback": "", "queue_class": cls,
                 "reason": ("no controls on this card, confirmed: "
                            "stepped over" if cls == "stuck"
                            else "no buttons yet on this card"),
                 "batch_total": batch_total,
                 "posts_today": gate.posts_today()}
        entries.append(entry)
        _log(entry)
    for stale in [i for i in _state["pressed_ids"] if i not in present]:
        _state["pressed_ids"].discard(stale)   # showing ended; a new showing may press
        if stale in _state["verified_ids"]:
            # The press is proven done and the card is gone: release
            # the shared intent claim, as muse_app does when a Muse
            # card leaves its tree. An UNVERIFIED press keeps its
            # claim — its outcome is unknown, never quietly retried.
            _state["verified_ids"].discard(stale)
            try:
                _core._release_press(stale)
            except Exception:
                pass
    _state["shell_seen"] &= present | {e["card_id"] for e in entries}
    _state["present_ids"] = present
    return entries


# ------------------------------------------------------------------ the Partner's hands
def _partner_delegated() -> bool:
    """May the Partner serve this surface? Only a build that
    advertises it (grokbot_surface in its status) and is trusted —
    anything else and Xod's own walk serves, exactly as muse_app
    falls back when the Partner cannot serve a read."""
    if _partner_ok_fn is not None:
        return bool(_partner_ok_fn())
    try:
        from app.services import partner_client
        st = partner_client.status()
        return bool(st) and not st.get("_status") \
            and st.get("partner_trusted") is True \
            and st.get("grokbot_surface") is True
    except Exception:
        return False


def _partner_press_card(raw: Dict[str, Any], skip_ids: Optional[set],
                        want_front: bool, away: bool) -> Dict[str, Any]:
    """One card of a Partner Grok Bot scan, decided here and pressed
    through the Partner: muse_app._partner_press_card's ladder for
    this surface (the Partner only reads and presses)."""
    from app.services import grokbot_approvals as gate
    from app.services import muse_app as _core
    from app.services import partner_client
    nraw = {"kind": raw.get("kind") or gate.KIND_POST,
            "context_label": raw.get("context_label") or "",
            "text": raw.get("text") or "",
            "source": raw.get("source"),
            "email": raw.get("email"),
            "slider": bool(raw.get("slider")),
            "card_id": raw.get("card_id") or ""}
    entry: Dict[str, Any] = {"card_id": nraw["card_id"], "raw": nraw,
                             "kind": nraw["kind"], "button": raw.get("button"),
                             "pressed": False, "verified": False,
                             "readback": "", "reason": "",
                             "queue_class": "actionable",
                             "batch_total": raw.get("batch_total"),
                             "posts_today": gate.posts_today()}
    cid = nraw["card_id"]
    try:
        labels = raw.get("buttons") or []
        if entry["button"] and _pick_grokbot_button(labels) != entry["button"]:
            entry["button"] = None
            entry["reason"] = ("Partner button does not match the Grok Bot "
                               "picker; update Partner or press manually")
            entry["queue_class"] = "waiting"
            return entry
        if raw.get("expired"):
            entry["button"] = None
            entry["reason"] = "expired before Xod got to it"
            entry["queue_class"] = "expired"
            return entry
        if cid in (skip_ids or set()):
            entry["reason"] = "already pressed: not pressing again"
            return entry
        if entry["button"] is None:
            entry["reason"] = "no button Xod may press on this card"
            entry["queue_class"] = "waiting"
            return entry
        block = _prepare(entry)
        if block is not None:
            entry["queue_class"] = "gate_blocked"
            entry["reason"] = block
            _state["gate_blocked"] += 1
            return entry
        entry["turbo"] = bool(nraw["slider"] and nraw["kind"] == gate.KIND_REPLY
                              and gate.turbo_mode())
        if dry_run():
            entry["decision"] = "would_press"
            entry["reason"] = "dry run: not pressed (test mode)"
            return entry
        if cid in _core._pending_presses():
            entry["reason"] = "approval already attempted: waiting for card to disappear"
            return entry
        if not _core.active():
            entry["reason"] = "approval paused or user presence changed"
            return entry
        if not _stamp_allows(entry, cid):
            return entry   # the stamp held: entry['reason'] says which
        if not _core._claim_press(cid):
            entry["reason"] = "approval already attempted or paused"
            return entry
        r = partner_client.grokbot_press(cid, front=want_front, away=away,
                                         button=entry["button"])
        if r is None:
            entry["reason"] = "approval outcome unknown: check Grok Bot before retrying"
            entry["uncertain"] = True
            return entry
        if r.get("trusted") is False or r.get("_status"):
            entry["reason"] = "partner press refused: the Partner is not trusted"
            entry["uncertain"] = True
            return entry
        entry["pressed"] = bool(r.get("pressed")) and r.get("button") == entry["button"]
        if not entry["pressed"]:
            entry["reason"] = r.get("reason") or "press failed"
            entry["uncertain"] = True
            return entry
        _state["pressed"] += 1
        _state["pressed_ids"].add(cid)
        if READBACK_DELAY:
            time.sleep(READBACK_DELAY)
        again = partner_client.grokbot_scan(front=want_front)
        verified, proof = _partner_readback(again, entry)
        _after_press(entry, (verified, proof))
    except Exception as e:
        # One card's failure is that card's alone (the queue rule).
        entry["reason"] = f"press failed for this card: {str(e)[:120]}"
        entry["press_error"] = True
        logger.warning(f"grokbot queue: card {cid} failed in isolation: {e}")
    return entry


def _partner_readback(again: Optional[Dict[str, Any]],
                      entry: Dict[str, Any]) -> (bool, str):
    """The Partner-hand read-back: re-scan and apply the same proof
    rule as the own walk — flipped (a status entry carrying the
    card's exact text) or gone means verified; still showing with
    its buttons means unverified; no answer means unknown."""
    if not again or again.get("_status"):
        return False, "verify unavailable: the Partner did not answer the re-read"
    cards = again.get("cards") or []
    if any(c.get("card_id") == entry["card_id"] and c.get("button")
           for c in cards):
        return False, "card still showing unchanged after the press"
    for flip in again.get("flips") or []:
        if entry["raw"]["text"] and entry["raw"]["text"] in (flip.get("texts") or []):
            return True, f"card flipped: {flip.get('head') or 'Posted'}"
    if any(c.get("card_id") == entry["card_id"] for c in cards):
        return False, "card still showing unchanged after the press"
    return True, "card gone from the tree after the press"


def _partner_scan_press(skip_ids: Optional[set] = None,
                        want_front: bool = False) -> Optional[Dict[str, Any]]:
    """One scan through the Partner, in scan_tree's shape. None when
    the Partner cannot serve the READ, so the caller may fall back
    to Xod's own walk for the whole scan (nothing pressed yet)."""
    from app.services import muse_app as _core
    from app.services import partner_client
    st = partner_client.status(force=True)
    if not st or st.get("_status") or st.get("partner_trusted") is not True \
            or st.get("grokbot_surface") is not True:
        return None
    first = partner_client.grokbot_scan(front=want_front)
    if not first or first.get("trusted") is False or first.get("_status"):
        return None
    raws = first.get("cards") or []
    if not want_front and not dry_run() and any(
            c.get("button") is None and not c.get("expired") for c in raws):
        second = partner_client.grokbot_scan(front=True)
        if second and second.get("trusted") is not False \
                and not second.get("_status"):
            raws, want_front = second.get("cards") or [], True
    away = bool((_core._state.get("away_now") or {}).get("away")) \
        if _core.mode() == "away" else False
    entries = []
    for raw in raws:
        e = _partner_press_card(raw, skip_ids, want_front, away)
        e.setdefault("batch_total", first.get("batch_total"))
        entries.append(e)
        _log(e)
    for flip_shell in first.get("shells") or []:
        entries.append({"card_id": flip_shell.get("card_id") or "",
                        "raw": {"kind": flip_shell.get("kind") or "reply",
                                "context_label": flip_shell.get("context_label") or "",
                                "text": flip_shell.get("text") or "",
                                "source": None, "email": None, "slider": False,
                                "card_id": flip_shell.get("card_id") or ""},
                        "kind": flip_shell.get("kind") or "reply",
                        "button": None, "pressed": False, "verified": False,
                        "readback": "", "queue_class": "waiting",
                        "reason": "no buttons yet on this card",
                        "batch_total": first.get("batch_total"),
                        "posts_today": 0})
    return {"running": bool(first.get("running", True)), "approved": entries}


# ------------------------------------------------------------------ one pass over the app
def scan() -> Dict[str, Any]:
    """One watcher pass over the Grok Bot app, by whichever hands
    are right: the Partner when it advertises this surface and is
    trusted, Xod's own walk otherwise. Re-enumerates after presses
    (a press can advance the carousel) until an enumeration presses
    nothing new, up to QUEUE_MAX_PRESSES presses. A pass with
    waiting shells and no presses earns ONE fronted look — cards
    can hide their buttons until the app is in front, the Muse
    lesson — and shells still buttonless after it are stuck for
    the showing and stepped over from then on."""
    pid = _grokbot_pid()
    if pid is None:
        return {"running": False, "approved": []}
    if _partner_delegated():
        by_id: Dict[str, Dict[str, Any]] = {}
        order: List[str] = []
        acted: set = set()
        while True:
            res = _partner_scan_press(acted, want_front=False)
            if res is None:   # the Partner vanished mid-pass: own hands
                return _scan_own(pid)
            new_action = False
            for e in res.get("approved") or []:
                cid = e["card_id"]
                if cid not in by_id:
                    order.append(cid)
                old = by_id.get(cid)
                if old is not None and old.get("pressed") and not e.get("pressed"):
                    e = {**e, "pressed": True, "verified": old.get("verified"),
                         "button": old.get("button")}
                by_id[cid] = e
                if cid not in acted and (e.get("pressed") or e.get("uncertain")):
                    acted.add(cid)
                    new_action = True
            if not new_action or len(acted) >= QUEUE_MAX_PRESSES:
                break
        return {"running": True, "approved": [by_id[c] for c in order]}
    return _scan_own(pid)


def _scan_own(pid: int) -> Dict[str, Any]:
    ax = _ax_api()
    if not ax.trusted():
        raise PermissionError("Xod needs Accessibility access to press buttons "
                              "in the Grok Bot app (not in effect: the grant "
                              "may be stale after an app update)")
    by_id: Dict[str, Dict[str, Any]] = {}
    order: List[str] = []
    presses = 0
    fronted = False
    prev = None
    try:
        while True:
            root = ax.create_app(pid)
            entries = scan_tree(ax, root, press=True)
            new_press = False
            waiting = False
            for e in entries:
                cid = e["card_id"]
                if cid not in by_id:
                    order.append(cid)
                old = by_id.get(cid)
                if old is not None and old.get("pressed") and not e.get("pressed"):
                    e = {**e, "pressed": True, "verified": old.get("verified"),
                         "button": old.get("button")}
                by_id[cid] = e
                if e.get("pressed"):
                    presses += 1
                    new_press = True
                if e.get("queue_class") == "waiting":
                    waiting = True
            if new_press and presses < QUEUE_MAX_PRESSES:
                continue
            if waiting and not fronted and not dry_run():
                # One fronted look for the buttonless cards, then the
                # pass ends either way: shells still buttonless after
                # it were marked stuck by scan_tree's second sighting.
                fronted = True
                prev = _bring_forward(pid)
                if prev is not None:
                    time.sleep(0.6)
                continue
            break
    finally:
        if prev is not None:
            _put_back(prev)
    return {"running": True, "approved": [by_id[c] for c in order]}


# ------------------------------------------------------------------ status + watcher
def _task_running(task: Any) -> bool:
    if task is None:
        return False
    try:
        return not task.done()
    except Exception:
        return True


def status() -> Dict[str, Any]:
    return {"target": "grokbot_app",
            "label": "Grok Bot cards (Bible's Post / Reply / Send, Xod presses)",
            "bundle_id": BUNDLE_ID,
            "watching": _task_running(_state.get("task")),
            "dry_run": dry_run(),
            "partner_surface": _partner_delegated(),
            "seen": _state["seen"], "pressed": _state["pressed"],
            "verified": _state["verified"], "held": _state["held"],
            "gate_blocked": _state["gate_blocked"], "turbo": _state["turbo"],
            "policy": "the Muse approval presser, on Grok Bot's window: "
                      "gates first (privacy, thread cap, daily counter), "
                      "Discard never pressed, slider reply cards hit as "
                      "Reply (Turbo), a press counts only on window read-back",
            "last": _state["last"], "error": _state.get("error")}


async def _watch() -> None:
    _state["loop"] = asyncio.get_running_loop()
    while True:
        try:
            from app.services import muse_app as _core
            if _core.enabled() and _core.active():
                await asyncio.to_thread(scan)
                _state["error"] = None
        except Exception as e:
            _state["error"] = f"Can't reach Grok Bot's cards: {str(e)[:200]}"
            logger.warning(f"Grok Bot card watcher: {e}")
        await asyncio.sleep(BACKSTOP_SEC)


def _run_watcher_loop(ready: threading.Event) -> None:
    """Run _watch() on a module-owned loop when start() is called
    off-loop (the muse_options pattern)."""
    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)
    try:
        task = loop.create_task(_watch())
        _state["task"] = task
        loop.call_soon(ready.set)
        loop.run_until_complete(task)
    except asyncio.CancelledError:
        pass
    except Exception as e:
        logger.warning(f"Grok Bot card watcher loop stopped: {e}")
    finally:
        try:
            pending = [p for p in asyncio.all_tasks(loop) if not p.done()]
            for p in pending:
                p.cancel()
            if pending and not loop.is_closed():
                loop.run_until_complete(asyncio.gather(*pending, return_exceptions=True))
        except Exception:
            pass
        if _state.get("loop") is loop:
            _state["loop"] = None
        if _state.get("thread") is threading.current_thread():
            _state["thread"] = None
        ready.set()
        try:
            if not loop.is_closed():
                loop.close()
        except Exception:
            pass


def _start_thread_locked() -> None:
    existing = _state.get("thread")
    if existing is not None and existing is not threading.current_thread() \
            and existing.is_alive():
        existing.join(timeout=1.0)
    ready = threading.Event()
    t = threading.Thread(target=_run_watcher_loop, args=(ready,),
                         daemon=True, name="xod-grokbot-app")
    _state["thread"] = t
    t.start()
    ready.wait(timeout=5.0)


def start() -> None:
    from app.services import run_mode
    if run_mode.skip("muse_app"):
        return
    from app.services import muse_backends as _backends
    if _backends.backend() is None:
        return   # Grok Bot is a Mac app; no surface where there's no backend
    with _start_lock:
        if _task_running(_state.get("task")):
            return
        try:
            asyncio.get_running_loop()
        except RuntimeError:
            _start_thread_locked()
            return
        _state["task"] = asyncio.create_task(_watch())
