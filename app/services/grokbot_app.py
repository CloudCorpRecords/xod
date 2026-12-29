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

TOOL-PERMISSION PROMPTS (owner's screenshots, 2026-12-03)
Bible's own MCP tool permissions are not cards: inside the Grok
Bot app, before a card can surface, Bible asks "Allow Bible to
send from X (default)?" (Deny / Always allow / Allow once), and
the queue stalls behind the prompt — the cards behind it never
render their buttons. Xod presses Always allow itself: grant
once, never asked again (Allow once would only re-stack the
prompt on the next card; Deny is never pressed). The matcher is
data-driven (KNOWN_PERMISSION_TOOLS): only a prompt whose title
matches the pattern for a known tool surface is eligible. A
permission press carries no post content, so the social gates do
not run on it and it never consumes the daily post counter; it
goes through the same switch, presence, approver stamp and press
claim as a card press, and is logged in the gate module's
decision log (decision tool_permission_allow, with the prompt's
title and subtitle) plus the approvals history. After the press
the pass re-enumerates: the card that was behind the prompt
surfaces and is handled by the normal card flow above.

UNPRESSABLE CARDS
A card can render with a Discard button but no Post / Reply /
Send button at all (the ToRL quote card, 2026-12-03: Bible itself
reported it has no Post button). Such a card is classified
unpressable, logged with its exact text, and stepped over — it
never stalls the queue behind it.

SECRETS CARDS (owner directive, 2026-12-03)
X now requires a Chat PIN before messages can be sent, and Bible
presents a "Secrets" card for it: a named field (CHAT_PIN, under
the heading "X Chat PIN") and a Submit button, and waits. The
owner gives Xod the code once (POST /api/grokbot/secrets); values
live only in the Keychain-backed store
(services/grokbot_secrets.py, names and labels data-driven
there). Each pass works Secrets cards BEFORE permission prompts
and cards: a card whose name is in the registry and holds a
stored value is filled through the AX route and Submit is
pressed, through the same switch, presence, approver stamp and
press claim as every other press here. A card naming an unknown
secret, or a known one with no stored value, is left untouched —
nothing is typed, nothing is pressed — and logged
secret_awaiting_owner for the owner. A fill is not a post: the
social gates never run on it (a PIN is not post text) and it
never consumes the daily post counter; it is logged in the gate
module's decision log as secret_fill with the secret NAME only.
The value never appears in any log, entry, or status.

BOOT ARMING
The watcher arms from muse_app._apply() per the persisted switch;
main.py's startup hook calls _apply() at boot, so a backend
restart re-arms this watcher without anyone re-applying the mode
(the pre-1.1.64 wart: boot called muse_app.start() only, and the
sibling watchers stayed dark until the mode was re-applied).

READ-BACK (a press is not a result)
After a press the Grok Bot window is re-read. A card counts as
done (verified) only when the re-read shows it flipped — the card
now reads Posted, or "Replied to @handle", or the card is gone
from the tree. The verified outcome is written to the gate
module's decision log (decision "verified", the read-back proof
recorded in its detail), which is also what the thread-cap gate
counts. A card still showing unchanged is pressed-but-unverified:
logged as such, never as done. No read-back available = unknown,
not done.

DEFERRED VERIFY + PRESS RETRY (1.1.66, the 2026-12-04 phantom
press) Bible flips a card only after the post actually goes out,
which takes seconds to minutes — a single re-read one second
after the press kept missing real flips, and the verified counter
stayed at 0 through a run of posts proven live on X. Worse, a
press can land in a half-loaded window and not take at all; the
card then sat in the pressed set, still actionable, skipped
forever. Now: an unverified press is remembered (press_attempts)
and re-checked on every pass for a verify window; a flip found
late still verifies. A card still showing WITH its buttons after
the retry delay is pressed again (the stale intent claim is
released first), up to a small attempt cap. Only when the window
expires unverified does the press escalate to Tree, once
(muse_escalate, card_press_unverified), like a Muse card whose
press did not verify.

WEDGED APP (1.1.66, the 2026-12-04 morning stall) The wake
scroll fixes a frozen accessibility tree, but the Grok Bot app
itself can wedge on a stale session — on 2026-12-04 its window
sat on the previous night's conversation for twelve hours while
Bible's morning cards lived only on the server, and 78 wake
scrolls changed nothing. When the tree has been identical far
beyond the wake's reach (a long still stretch with several wakes
fired into it), the watcher relaunches the Grok Bot app —
throttled to once an hour, counted on the status surface, and
followed by a short settle window with no presses, so a press
never lands in a half-loaded window again.

DROPDOWN PERMISSION PROMPTS (1.1.66) Bible also renders the
tool-permission ask as a settings row — one button reading
"<tool> Allowed once · <action>" under the line "Allowed once:
Allow Bible to send from <tool>?" — with no Always allow button
in the tree at all (the 2026-12-04 Qwen4 prompt; the owner
approved it by hand). The watcher recognizes the row for a known
tool, presses it to open its choice menu, and presses Always
allow there — never Deny, never Allow once — then reads the row
back: it must now read Always allow for the grant to count.

BATCH PERMISSION PROMPTS (1.1.69) Bible also renders the ask as
a card holding several queued actions at once: the title, one
action line, a "1 of 3" carousel, and only two buttons — Not now
and Allow — plus a chevron whose menu offers Allow once and
Allow all (the 2026-12-04 12:30-slot prompt; 1.1.67 walked past
it and the owner approved it by hand). Allow is allow-once for
the first action only and is never pressed. The watcher opens
the chevron, presses Allow all — the batch's Always allow — and
reads the card back: it must show "Allowed N / N" for the grant
to count. A card already showing that marker is resolved and is
never pressed at all.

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

from app.services.objc_pool import pooled
from app.services.watcher_pacing import Pacer

logger = logging.getLogger("xod.grokbot_app")

APP_NAME = "Grok Bot"
BUNDLE_ID = "com.anysphere.sand"
PROCESS_NAME = "Grok Bot"
# 2026-12-10 leak fix: this was 5.0, a full accessibility-tree walk every five seconds
# forever, and with no autorelease pool it was the largest single leak source in the
# backend (services/objc_pool.py). Now macOS says when the window changes (the same
# AXObserver the Muse watcher uses), walks are at least MIN_SCAN_INTERVAL apart, and
# this backstop only covers an event that never came. Worst case a card no event
# announced waits 45s instead of 5s; an announced one waits seconds.
BACKSTOP_SEC = 45.0
MIN_SCAN_INTERVAL = 5.0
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
                          "verified_ids": set(), "perm_pressed_ids": set(),
                          "shell_seen": set(), "logged_ids": set(),
                          "secret_filled_ids": set(),
                          "secret_awaiting_ids": set(),
                          "seen": 0, "pressed": 0, "verified": 0,
                          "held": 0, "gate_blocked": 0, "turbo": 0,
                          "permissions": 0, "unpressable": 0,
                          "secrets": 0, "wakes": 0,
                          "still_scans": 0, "last_fingerprint": None,
                          "last_wake": 0.0,
                          "still_since": None, "wakes_this_still": 0,
                          "last_relaunch": 0.0, "relaunches": 0,
                          "press_attempts": {},
                          "last": None, "error": None}
_start_lock = threading.Lock()

# Test seams (module-level, the muse_review._shot_fn pattern).
_pid_fn = None          # () -> Optional[int]; default _grokbot_pid
_partner_ok_fn = None   # () -> bool; default _partner_delegated


def dry_run() -> bool:
    return DRY_RUN


# ------------------------------------------------------------------ finding the app
@pooled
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
class _CachedAX:
    """One scan's snapshot of the tree (2026-12-10 leak round 2).

    The finders below each ask "what is in this container" for every element
    in the tree (prompts, secrets, unpressables, flips, shells), and every
    ask used to re-walk that container over cross-process attribute copies:
    the same quadratic shape that leaked about 1.65 MB a scan in the chat
    options watcher, measured here at about 0.9 MB a scan and a median 3.8s.
    The rules in the finders are delicate and were earned card by card, so
    they are not rewritten; instead one scan reads each element attribute
    once and remembers subtree and card-parts answers, which turns the
    repeated walks into dictionary lookups over a consistent snapshot.

    Freshness is the whole risk, so it is handled in one place: ANY action
    (perform, set_attr) throws the whole snapshot away. A press is therefore
    always read back against the real tree, a dropdown opened by a press is
    really re-read, and only the quiet stretches between actions are cached.
    Element identity is the Python object: cached children lists hand back
    the same objects, so the walk stays on one set of elements. A parent
    fetched fresh is a new object and simply misses the cache, correct but
    uncached, and there are only a handful of those climbs per scan."""

    def __init__(self, ax):
        self._ax = ax
        self._attrs: Dict[Any, Any] = {}
        self._subtrees: Dict[Any, Any] = {}
        self._parts: Dict[Any, Any] = {}

    def attr(self, el, name):
        key = (id(el), name)
        if key not in self._attrs:
            self._attrs[key] = (el, self._ax.attr(el, name))   # el kept: no id reuse
        return self._attrs[key][1]

    def invalidate(self) -> None:
        self._attrs.clear(); self._subtrees.clear(); self._parts.clear()

    def perform(self, *args, **kwargs):
        try:
            return self._ax.perform(*args, **kwargs)
        finally:
            self.invalidate()

    def set_attr(self, *args, **kwargs):
        try:
            return self._ax.set_attr(*args, **kwargs)
        finally:
            self.invalidate()

    def __getattr__(self, name):
        return getattr(self._ax, name)


def _cached(ax):
    return ax if isinstance(ax, _CachedAX) else _CachedAX(ax)


def _label(ax, el) -> str:
    for name in ("AXTitle", "AXDescription", "AXValue"):
        value = ax.attr(el, name)
        if value:
            return str(value)
    return ""


def _children(ax, el):
    return ax.attr(el, "AXChildren") or []


def _subtree(ax, el, depth: int = 0, out: Optional[List] = None) -> List:
    """Every element in el's subtree, in document order (el first).
    A top-level ask inside a cached scan is remembered (see _CachedAX);
    callers get their own list, so nobody can mutate the snapshot."""
    cache = getattr(ax, "_subtrees", None) if out is None and depth == 0 else None
    if cache is not None and id(el) in cache:
        return list(cache[id(el)][1])
    result = _subtree_walk(ax, el, depth, out)
    if cache is not None:
        cache[id(el)] = (el, list(result))
    return result


def _subtree_walk(ax, el, depth: int = 0, out: Optional[List] = None) -> List:
    out = [] if out is None else out
    out.append(el)
    if depth > 48:
        return out
    for c in _children(ax, el):
        _subtree_walk(ax, c, depth + 1, out)
    return out


def _card_parts(ax, node):
    """(texts, buttons-by-label) inside one candidate container, the
    card_info shape muse_app and the Partner walk both use."""
    cache = getattr(ax, "_parts", None)
    if cache is not None and id(node) in cache:
        texts, buttons = cache[id(node)][1]
        return list(texts), dict(buttons)
    texts, buttons = [], {}
    for el in _subtree(ax, node):
        role, label = str(ax.attr(el, "AXRole") or ""), _label(ax, el).strip()
        if role == "AXButton" and label:
            buttons.setdefault(label, el)
        elif label and role == "AXStaticText":
            texts.append(label)
    if cache is not None:
        cache[id(node)] = (node, (list(texts), dict(buttons)))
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
            if str(ax.attr(parent, "AXRole") or "") in (
                    "AXWindow", "AXApplication"):
                break   # the window is a container of cards, never a card
            if sum(1 for e in _subtree(ax, parent)
                   if str(ax.attr(e, "AXRole") or "") == "AXButton"
                   and _label(ax, e).strip().casefold() == "discard") > 1:
                break   # several cards' container, not this card: a
                        # Discard whose own group carries no approve
                        # button (an unpressable card) must not climb
                        # into a sibling's card and borrow its button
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


# ------------------------------------------------- tool-permission prompts
# Bible's own MCP tool-permission prompts (see the module
# docstring): "Allow Bible to send from <tool>?" with Deny /
# Always allow / Allow once. The matcher is data-driven — a
# prompt is eligible only when its title matches the pattern AND
# the tool it names is a known surface. Frozen port of the same
# rules in partner/grokbot_ax.py.
PERMISSION_TITLE_RE = re.compile(r"^Allow Bible to send from (.+)\?$")
KNOWN_PERMISSION_TOOLS = ("X (default)",)
ALWAYS_ALLOW = "always allow"
ALLOW_ALL = "allow all"
_ALLOWED_COUNT_RE = re.compile(r"Allowed\s+(\d+)\s*/\s*(\d+)")
_CAROUSEL_RE = re.compile(r"^(\d+)\s+of\s+(\d+)$")
_CHEVRON_LABELS = {"", "⌄", "˅", "chevron down", "more options",
                   "show more", "allow options", "more actions"}


def _permission_tool(title: str) -> Optional[str]:
    """The tool a permission prompt names, when the prompt is one
    Xod may grant. Anything else is never pressed."""
    m = PERMISSION_TITLE_RE.match(str(title or "").strip())
    if not m:
        return None
    tool = m.group(1).strip()
    return tool if tool in KNOWN_PERMISSION_TOOLS else None


def _prompt_id(tool: str, subtitle: str) -> str:
    """Must match partner/grokbot_ax.py._prompt_id and
    grokbot_approvals.prompt_id exactly."""
    full = "\n".join([tool, subtitle])
    return "grokbot-perm-" + hashlib.sha256(full.encode()).hexdigest()[:16]


def _prompt_parts(texts: List[str],
                  buttons: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """One container's permission prompt, or None: a known-tool
    permission title plus the prompt's full button shape (Always
    allow AND Deny — a partial shape is not pressed). The
    subtitle is the longest remaining text: the line under the
    title naming the exact action the prompt gates."""
    lows = {str(l).strip().casefold() for l in buttons}
    if ALWAYS_ALLOW not in lows or "deny" not in lows:
        return None
    title = next((t for t in texts if PERMISSION_TITLE_RE.match(t.strip())), "")
    tool = _permission_tool(title)
    if tool is None:
        return None
    rest = [t for t in texts if t != title and t.strip() != tool]
    subtitle = max(rest, key=len) if rest else ""
    always_el = next(el for l, el in buttons.items()
                     if str(l).strip().casefold() == ALWAYS_ALLOW)
    return {"prompt_id": _prompt_id(tool, subtitle), "tool": tool,
            "title": title, "subtitle": subtitle,
            "buttons": list(buttons), "always_el": always_el}


_DROPDOWN_TITLE_RE = re.compile(
    r"^(?:(Allowed once|Always allow|Denied|Not allowed):\s*)?"
    r"(Allow Bible to send from .+\?)$")
_DROPDOWN_BUTTON_RE = re.compile(r"^(.+?) (Allowed once|Always allow) · (.+)$")


def _dropdown_prompt_parts(texts: List[str],
                           buttons: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """The dropdown shape of the same prompt (2026-12-04): no
    Always allow button exists — the prompt is a settings row, one
    button reading "<tool> <current choice> · <action>", under the
    line "<current choice>: Allow Bible to send from <tool>?".
    Pressing the row opens the choice menu. Eligible only for a
    known tool, exactly like the button shape."""
    title = ""
    for t in texts:
        m = _DROPDOWN_TITLE_RE.match(str(t or "").strip())
        if m:
            title = m.group(2)
    tool = _permission_tool(title) if title else None
    if tool is None:
        return None
    for label, el in buttons.items():
        m = _DROPDOWN_BUTTON_RE.match(str(label or "").strip())
        if m and m.group(1).strip() == tool:
            subtitle = m.group(3).strip()
            return {"prompt_id": _prompt_id(tool, subtitle), "tool": tool,
                    "title": title, "subtitle": subtitle,
                    "buttons": list(buttons), "menu_el": el,
                    "current": m.group(2), "dropdown": True}
    return None


def _allowed_count_in(ax, node):
    """An "Allowed N / N" completion marker in node's subtree (a
    static text or a button label), as (n, total) with n == total,
    or None. Bible renders it once a batch prompt is fully
    approved; a partial count is not a resolution."""
    for el in _subtree(ax, node):
        m = _ALLOWED_COUNT_RE.search(str(_label(ax, el) or ""))
        if m and m.group(1) == m.group(2):
            return (int(m.group(1)), int(m.group(2)))
    return None


def _chevron_el(ax, node, buttons):
    """The batch prompt's menu control: the button beside Allow
    that is neither Allow nor Not now. A menu button first, then
    an unlabelled button, then a chevron-labelled one, preferring
    document order after the Allow button (the split-button
    layout); carousel arrows are never candidates."""
    labeled = {id(el) for el in buttons.values()}
    order = _subtree(ax, node)
    allow_idx = next((i for i, el in enumerate(order)
                      if id(el) in labeled
                      and str(_label(ax, el) or "").strip().casefold()
                      == "allow"), -1)
    cands = []
    for i, el in enumerate(order):
        if str(ax.attr(el, "AXRole") or "") \
                not in ("AXButton", "AXMenuButton"):
            continue
        if id(el) in labeled:
            continue
        lab = str(_label(ax, el) or "").strip().casefold()
        if lab in ("allow", "not now") or lab in NAV_LABELS \
                or "prev" in lab or "next" in lab:
            continue
        role = str(ax.attr(el, "AXRole") or "")
        cands.append(((0 if role == "AXMenuButton" else 1,
                       0 if lab == "" else 1,
                       0 if lab in _CHEVRON_LABELS else 1,
                       0 if i > allow_idx else 1), el))
    if not cands:
        return None
    cands.sort(key=lambda item: item[0])
    return cands[0][1]


def _batch_prompt_parts(ax, node, texts: List[str],
                        buttons: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """The batch shape of the permission prompt (see the module
    docstring): a known-tool title, an Allow button with a Not
    now twin and a chevron, no Always allow and no Deny. A
    container already carrying an "Allowed N / N" marker is the
    same prompt after its grant and is returned resolved."""
    title = next((t for t in texts
                  if PERMISSION_TITLE_RE.match(t.strip())), "")
    tool = _permission_tool(title) if title else None
    marker = _allowed_count_in(ax, node)
    if marker is not None:
        if tool is None:
            tool = next((t for t in KNOWN_PERMISSION_TOOLS
                         if any(t in str(_label(ax, el) or "")
                                for el in _subtree(ax, node))), None)
        if tool is None:
            return None
        rest = [t for t in texts if t.strip() != tool]
        subtitle = max(rest, key=len) if rest else ""
        return {"prompt_id": _prompt_id(tool, subtitle), "tool": tool,
                "title": title or f"Allow Bible to send from {tool}?",
                "subtitle": subtitle, "buttons": list(buttons),
                "batch": True, "resolved": True,
                "batch_total": marker[1]}
    if tool is None:
        return None
    lows = {str(l).strip().casefold() for l in buttons}
    if "allow" not in lows or "not now" not in lows:
        return None
    if ALWAYS_ALLOW in lows or "deny" in lows:
        return None   # the button shape owns that prompt
    rest = [t for t in texts if t != title and t.strip() != tool
            and not _CAROUSEL_RE.match(t.strip())
            and t.strip().casefold() != "details"]
    subtitle = max(rest, key=len) if rest else ""
    total = None
    for t in texts:
        m = _CAROUSEL_RE.match(str(t).strip())
        if m:
            total = int(m.group(2))
    return {"prompt_id": _prompt_id(tool, subtitle), "tool": tool,
            "title": title, "subtitle": subtitle,
            "buttons": list(buttons), "batch": True,
            "menu_el": _chevron_el(ax, node, buttons),
            "batch_total": total}


def _find_prompts(ax, root) -> List[Dict[str, Any]]:
    """The smallest containers in the tree carrying a permission
    prompt, in document order."""
    out = []
    for el in _subtree(ax, root):
        if str(ax.attr(el, "AXRole") or "") in ("AXWindow", "AXApplication"):
            continue
        texts, buttons = _card_parts(ax, el)
        if not buttons:
            continue
        p = _prompt_parts(texts, buttons) or _dropdown_prompt_parts(texts, buttons)
        if p is None:
            p = _batch_prompt_parts(ax, el, texts, buttons)
        if p is not None:
            p["node"] = el
            out.append(p)
    return [p for p in out
            if not any(q is not p and q["node"] in _subtree(ax, p["node"])
                       for q in out)]


# ------------------------------------------------------- secrets cards
# Bible's "Secrets" cards (see the module docstring): a named
# secret label (field CHAT_PIN, heading "X Chat PIN") plus a
# secure/empty text field plus a Submit button. The registry that
# names the known secrets is data in services/grokbot_secrets.py;
# the Partner walk (partner/grokbot_ax.py) carries the frozen
# port of the same registry. Frozen port of the same rules there.
SUBMIT_LABEL = "submit"


def _secret_id(name: str, title: str) -> str:
    """Must match partner/grokbot_ax.py._secret_id and
    grokbot_approvals.secret_id exactly."""
    full = "\n".join([name, title])
    return "grokbot-secret-" + hashlib.sha256(full.encode()).hexdigest()[:16]


def _secret_parts(ax, node) -> Optional[Dict[str, Any]]:
    """One container's Secrets card, or None: a Submit button AND
    a named text field (AXTextField / AXTextArea /
    AXSecureTextField, named by its AXDescription or AXTitle).
    A field whose label matches the registry names that secret;
    a field matching nothing is returned with name None (an
    unknown secret) so the caller can log it as awaiting the
    owner. The field's current value is never read."""
    from app.services import grokbot_secrets
    texts, buttons = _card_parts(ax, node)
    lows = {str(l).strip().casefold() for l in buttons}
    if SUBMIT_LABEL not in lows:
        return None
    fields = []
    for el in _subtree(ax, node):
        role = str(ax.attr(el, "AXRole") or "")
        if role not in ("AXTextField", "AXTextArea", "AXSecureTextField"):
            continue
        name = str(ax.attr(el, "AXDescription")
                   or ax.attr(el, "AXTitle") or "").strip()
        if name:
            fields.append((name, el))
    if not fields:
        return None
    submit_el = next(el for l, el in buttons.items()
                     if str(l).strip().casefold() == SUBMIT_LABEL)
    for fname, fel in fields:
        entry = grokbot_secrets.match_secret(fname)
        if entry is not None:
            title = next((t for t in texts
                          if grokbot_secrets.match_secret(t)
                          and grokbot_secrets.match_secret(t)["name"]
                          == entry["name"]), fname)
            return {"secret_id": _secret_id(entry["name"], title),
                    "name": entry["name"], "title": title,
                    "app": entry.get("app") or "",
                    "field_label": fname, "field_el": fel,
                    "submit_el": submit_el, "buttons": list(buttons)}
    fname, fel = fields[0]
    title = next((t for t in texts if t.strip() != fname), fname)
    return {"secret_id": _secret_id("unknown:" + fname, title),
            "name": None, "title": title, "app": "",
            "field_label": fname, "field_el": fel,
            "submit_el": submit_el, "buttons": list(buttons)}


def _find_secrets(ax, root) -> List[Dict[str, Any]]:
    """The smallest containers in the tree carrying a Secrets
    card, in document order."""
    out = []
    for el in _subtree(ax, root):
        if str(ax.attr(el, "AXRole") or "") in ("AXWindow", "AXApplication"):
            continue
        s = _secret_parts(ax, el)
        if s is not None:
            s["node"] = el
            out.append(s)
    return [s for s in out
            if not any(q is not s and q["node"] in _subtree(ax, s["node"])
                       for q in out)]


def _secret_entry(secret: Dict[str, Any]) -> Dict[str, Any]:
    """The scan entry for one Secrets card, in scan_tree's shape.
    The raw text is empty by construction: nothing about a fill
    may carry the value, and the entry is what _log writes."""
    from app.services import grokbot_approvals as gate
    sid = secret["secret_id"]
    raw = {"kind": "secret",
           "context_label": secret["title"], "text": "",
           "source": None, "email": None, "slider": False,
           "card_id": sid, "secret_name": secret.get("name"),
           "field_label": secret.get("field_label") or "",
           "title": secret["title"], "app": secret.get("app") or "",
           "pick": "Submit"}
    return {"card_id": sid, "raw": raw, "kind": "secret",
            "button": "Submit", "pressed": False, "verified": False,
            "readback": "", "reason": "", "queue_class": "secret",
            "batch_total": None, "posts_today": gate.posts_today()}


def _await_secret(entry: Dict[str, Any], secret: Dict[str, Any],
                  reason: str) -> Dict[str, Any]:
    """A Secrets card Xod leaves untouched: unknown name, or no
    value stored. Nothing is typed and nothing is pressed; the
    card is logged once per showing as secret_awaiting_owner."""
    from app.services import grokbot_approvals as gate
    sid = entry["card_id"]
    entry["queue_class"] = "secret_awaiting"
    entry["button"] = None
    entry["reason"] = reason
    if sid not in _state["secret_awaiting_ids"]:
        _state["secret_awaiting_ids"].add(sid)
        gate.log_secret_awaiting(secret.get("name") or
                                 ("unknown:" + (secret.get("field_label") or "")),
                                 secret["title"], secret.get("app") or "",
                                 reason)
    return entry


def _fill_secret_tree(ax, secret: Dict[str, Any],
                      press: bool = True) -> Dict[str, Any]:
    """One Secrets card in the own walk: decided here, filled
    here. The ladder mirrors a permission prompt (switch,
    presence, dry run, approver stamp, press claim) minus the
    social gates (a PIN is not post text) and minus the daily
    post counter, which a fill never touches. The stored value
    is set on the field and pressed Submit; it is never logged,
    never put on the entry, never read back."""
    from app.services import grokbot_approvals as gate
    from app.services import grokbot_secrets
    from app.services import muse_app as _core
    sid = secret["secret_id"]
    entry = _secret_entry(secret)
    if sid in _state["secret_filled_ids"]:
        entry["reason"] = "secret already filled for this showing"
        return entry
    if secret.get("name") is None:
        return _await_secret(
            entry, secret,
            f"unknown secret '{secret.get('field_label')}': Xod holds "
            f"no code under that name; left untouched for the owner")
    value = grokbot_secrets.get_value(secret["name"])
    if not value:
        return _await_secret(
            entry, secret,
            f"no stored value for {secret['name']}: awaiting the "
            f"owner entering it in Xod; left untouched")
    if not _core.enabled():
        entry["reason"] = "Muse approvals are off or paused"
        _state["held"] += 1
        return entry
    if not _core.active():
        entry["reason"] = "away mode: you're at this computer"
        _state["held"] += 1
        return entry
    if not press or dry_run():
        entry["decision"] = "would_fill"
        entry["reason"] = ("dry run: would fill and press Submit"
                           if dry_run() else
                           "read-only scan: not filled")
        return entry
    if not _stamp_allows(entry, sid):
        entry["reason"] = entry.get("reason") or "held by the approver"
        _state["held"] += 1
        return entry
    if not _core._claim_press(sid):
        entry["reason"] = "approval already attempted or paused"
        return entry
    try:
        ax.set_attr(secret["field_el"], "AXValue", value)
    except Exception as e:
        entry["uncertain"] = True
        entry["reason"] = (f"secret outcome unknown: the field could "
                           f"not be set ({type(e).__name__})")
        return entry
    err = ax.perform(secret["submit_el"], "AXPress")
    if err != 0:
        entry["uncertain"] = True
        entry["reason"] = f"secret outcome unknown: AXPress returned {err}"
        entry["readback"] = "not verified: the press did not report success"
        return entry
    entry["pressed"] = True
    entry["filled"] = True
    _state["secrets"] += 1
    _state["secret_filled_ids"].add(sid)
    gate.log_secret_fill(secret["name"], secret["title"],
                         secret.get("app") or "")
    return entry


def _find_unpressables(ax, root, card_nodes: List,
                       prompts: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Card-shaped groups with a Discard button and card text but
    no button Xod may press (the quote card with no Post button):
    classified, logged with their text, and stepped over — never
    pressed, never blocking the queue behind them. Mirrors
    _find_shells for the buttonless case."""
    out = []
    skip_els = set()
    for n in card_nodes:
        skip_els.update(_subtree(ax, n))
    for p in prompts:
        skip_els.update(_subtree(ax, p["node"]))
    for el in _subtree(ax, root):
        if el in skip_els or str(ax.attr(el, "AXRole") or "") in (
                "AXWindow", "AXApplication"):
            continue
        texts, buttons = _card_parts(ax, el)
        lows = [str(l).strip().casefold() for l in buttons]
        if "discard" not in lows or len(texts) < 2:
            continue
        if _pick_grokbot_button(list(buttons)) is not None:
            continue
        if any(_FLIP_RE.match(t) for t in texts):
            continue   # a flipped card is done, not unpressable
        raw = _extract(texts, buttons)
        raw["slider"] = False
        raw["card_id"] = _card_id(raw["kind"], raw.get("context_label") or "",
                                  raw["text"],
                                  (raw.get("source") or {}).get("url") or "")
        out.append({"node": el, "raw": raw})
    return [o for o in out
            if not any(p is not o and p["node"] in _subtree(ax, o["node"])
                       for p in out)]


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
    elif pick is None and link:
        kind = gate.KIND_QUOTE   # a card shape with no pressable button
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
    # The app also renders two flips as lone BUTTONS, invisible to
    # the group scan above: "Posted: <the post text>" on a posted
    # card, and "Replied to @handle" on a replied one (both seen
    # live, 2026-12-03/04 — the group-only scan is why the verified
    # counter stayed at 0 through posts proven live on X).
    for el in _subtree(ax, root):
        if str(ax.attr(el, "AXRole") or "") != "AXButton":
            continue
        label = str(_label(ax, el) or "").strip()
        m = re.match(r"^Posted:\s*(.+)$", label, re.S)
        if m:
            flips.append({"head": "Posted", "texts": [label, m.group(1)],
                          "context": ""})
            continue
        m = re.match(r"^Replied to\s+(@\S+)$", label)
        if m:
            flips.append({"head": label, "texts": [label],
                          "context": "", "handle": m.group(1)})
    return flips


def _norm_text(s: str) -> str:
    return re.sub(r"\s+", " ", (s or "").casefold()).strip().rstrip("….").strip()


def _flip_matches(draft: str, flip_texts: List[str]) -> bool:
    """Does a flipped card's text prove it carries this draft? The
    app truncates long card text in the tree (an ellipsis where the
    draft runs on), so an exact match misses real flips and the
    verified counter stayed at 0 through a morning of proven posts.
    Accept a normalized exact match, or a truncation: one side a
    prefix of the other with at least 24 characters of overlap —
    long enough that two different drafts cannot collide."""
    d = _norm_text(draft)
    if not d:
        return False
    for t in flip_texts:
        ft = _norm_text(t)
        if not ft:
            continue
        if ft == d:
            return True
        if len(ft) >= 24 and d.startswith(ft):
            return True
        if len(d) >= 24 and ft.startswith(d):
            return True
    return False


def _readback(ax, root, entry: Dict[str, Any]) -> (bool, str):
    """Re-read the window after a press. Verified only on proof:
    the card flipped (a status group now carries its text under
    Posted / Replied to), or the card is gone from the tree.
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
        if entry["raw"]["text"] and _flip_matches(entry["raw"]["text"],
                                                  flip["texts"]):
            return True, f"card flipped: {flip['head']}"
        if flip.get("handle") and entry["raw"]["kind"] == "reply":
            # A "Replied to @handle" chip carries no draft text; it
            # proves the flip when the handle is this card's target.
            hay = " ".join([entry["raw"].get("context_label") or "",
                            entry["raw"]["text"] or ""])
            if flip["handle"] in hay:
                return True, f"card flipped: {flip['head']}"
    return True, "card gone from the tree after the press"


READBACK_DELAY = 1.0   # a beat for the app to flip the card, as in muse_app._verify_gone


def _mark_verified(entry: Dict[str, Any], proof: str) -> None:
    """Record a verified flip, whenever it is proven — at the
    immediate read-back or on a later pass (Bible flips a card
    only once the post is actually out, which can take minutes).
    The verified row is the one the thread-cap gate counts."""
    from app.services import grokbot_approvals as gate
    raw, cid = entry["raw"], entry["card_id"]
    if cid in _state["verified_ids"]:
        return
    entry["verified"] = True
    entry["readback"] = proof
    _state["verified"] += 1
    _state["verified_ids"].add(cid)
    _state["press_attempts"].pop(cid, None)
    if raw["kind"] != "email":
        card = entry.get("gate_card") or _gate_card(raw)
        card.readback_url = f"grokbot://card/{cid}@{int(time.time() * 1000)}"
        gate.log_decision(card, "verified",
                          f"grok bot window read-back: {proof}")


def _escalate_unverified(raw: Dict[str, Any], cid: str,
                         button: Optional[str]) -> None:
    try:
        from app.services import muse_escalate
        muse_escalate.escalate(
            "card_press_unverified", cid, surface="grokbot_app",
            title=raw.get("context_label") or "Grok Bot card",
            text=raw.get("text") or "", button=button,
            tried=[f"pressed {button} in the Grok Bot app",
                   "window re-read after the press, and on later passes"],
            reason="the press landed but the card never flipped within "
                   "the verify window; the action may not have taken "
                   "effect")
    except Exception:
        pass


def _after_press(entry: Dict[str, Any], readback) -> None:
    """Log a landed press and its read-back. The press decision
    (tap_* / turbo_auto_reply) is written for every landed press;
    the verified row — the one the thread-cap gate counts — only
    on a verified read-back. An unverified press is NOT done and
    NOT yet an escalation: it is remembered in press_attempts, and
    later passes keep verifying it (and re-press it if it is still
    actionable) until the verify window closes — see
    _process_pending_verifies."""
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
        _mark_verified(entry, proof)
    else:
        now = time.time()
        att = _state["press_attempts"].get(cid) or {
            "n": 0, "first": now, "escalated": False}
        att["n"] = int(att.get("n") or 0) + 1
        att["last"] = now
        att["raw"] = raw
        att["button"] = entry.get("button")
        _state["press_attempts"][cid] = att


PRESS_RETRY_AFTER_SEC = 45.0   # a still-actionable card may be re-pressed
PRESS_MAX_ATTEMPTS = 3         # per showing, then it is held for a human
VERIFY_WINDOW_SEC = 180.0      # late flips verify inside this window


def _process_pending_verifies(ax, root) -> None:
    """Re-check every unverified press against the current tree.
    A flip found late still verifies; a card that never flipped
    inside the window escalates once. Runs on the own walk's
    passes, right after the tree scan."""
    ax = _cached(ax)      # every pending card reads the same one snapshot
    now = time.time()
    for cid, att in list(_state["press_attempts"].items()):
        if cid in _state["verified_ids"]:
            _state["press_attempts"].pop(cid, None)
            continue
        probe = {"card_id": cid, "raw": att["raw"]}
        ok, proof = _readback(ax, root, probe)
        if ok:
            _mark_verified(probe, proof)
            continue
        if now - float(att.get("first") or now) > VERIFY_WINDOW_SEC:
            if not att.get("escalated"):
                _escalate_unverified(att["raw"], cid, att.get("button"))
                att["escalated"] = True
            if cid not in _state.get("present_ids", set()):
                _state["press_attempts"].pop(cid, None)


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


# ------------------------------------------------------- pressing a prompt
def _press_prompt_tree(ax, prompt: Dict[str, Any],
                       press: bool = True) -> Dict[str, Any]:
    """One tool-permission prompt in the own walk: decided here,
    pressed here. The ladder mirrors a card press (switch,
    presence, dry run, approver stamp, press claim) minus the
    social gates — a permission press carries no post content —
    and minus the daily post counter, which it never touches.
    Only the prompt's Always allow button can be pressed; Deny
    and Allow once are not candidates on any path."""
    from app.services import grokbot_approvals as gate
    from app.services import muse_app as _core
    pid_ = prompt["prompt_id"]
    raw = {"kind": "tool_permission",
           "context_label": prompt["title"], "text": prompt["subtitle"],
           "source": None, "email": None, "slider": False,
           "card_id": pid_, "tool": prompt["tool"],
           "title": prompt["title"], "subtitle": prompt["subtitle"],
           "pick": "Always allow"}
    entry: Dict[str, Any] = {"card_id": pid_, "raw": raw,
                             "kind": "tool_permission",
                             "button": "Always allow",
                             "pressed": False, "verified": False,
                             "readback": "", "reason": "",
                             "queue_class": "permission",
                             "batch_total": None,
                             "posts_today": gate.posts_today()}
    if pid_ in _state["perm_pressed_ids"]:
        entry["reason"] = "permission already granted for this prompt"
        return entry
    if not _core.enabled():
        entry["reason"] = "Muse approvals are off or paused"
        _state["held"] += 1
        return entry
    if not _core.active():
        entry["reason"] = "away mode: you're at this computer"
        _state["held"] += 1
        return entry
    if not press or dry_run():
        entry["decision"] = "would_press"
        entry["reason"] = ("dry run: would press Always allow"
                           if dry_run() else
                           "read-only scan: not pressed")
        return entry
    if not _stamp_allows(entry, pid_):
        entry["reason"] = entry.get("reason") or "held by the approver"
        _state["held"] += 1
        return entry
    if not _core._claim_press(pid_):
        entry["reason"] = "approval already attempted or paused"
        return entry
    err = ax.perform(prompt["always_el"], "AXPress")
    if err != 0:
        entry["uncertain"] = True
        entry["reason"] = f"permission outcome unknown: AXPress returned {err}"
        entry["readback"] = "not verified: the press did not report success"
        return entry
    entry["pressed"] = True
    _state["permissions"] += 1
    _state["perm_pressed_ids"].add(pid_)
    gate.log_tool_permission(prompt["tool"], prompt["title"],
                             prompt["subtitle"])
    return entry


def _dropdown_choice_el(ax, root):
    """The Always allow control a pressed permission row reveals:
    a menu item first, then any button/radio so labelled. Nothing
    else is ever a candidate — Deny and Allow once are not."""
    fallback = None
    for el in _subtree(ax, root):
        role = str(ax.attr(el, "AXRole") or "")
        if role not in ("AXMenuItem", "AXButton", "AXRadioButton"):
            continue
        if str(_label(ax, el) or "").strip().casefold() == ALWAYS_ALLOW:
            if role == "AXMenuItem":
                return el
            fallback = fallback or el
    return fallback


def _dropdown_row_now(ax, root, prompt: Dict[str, Any]):
    """The row's current choice, re-read after a menu pick."""
    for el in _subtree(ax, root):
        if str(ax.attr(el, "AXRole") or "") != "AXButton":
            continue
        m = _DROPDOWN_BUTTON_RE.match(str(_label(ax, el) or "").strip())
        if m and m.group(1).strip() == prompt["tool"] \
                and m.group(3).strip() == prompt["subtitle"]:
            return m.group(2)
    return None


def _batch_choice_el(ax, root):
    """The Allow all control a pressed batch chevron reveals: a
    menu item first, then any button/radio so labelled. Allow
    once is never a candidate."""
    fallback = None
    for el in _subtree(ax, root):
        role = str(ax.attr(el, "AXRole") or "")
        if role not in ("AXMenuItem", "AXButton", "AXRadioButton"):
            continue
        if str(_label(ax, el) or "").strip().casefold() == ALLOW_ALL:
            if role == "AXMenuItem":
                return el
            fallback = fallback or el
    return fallback


def _press_dropdown_prompt_tree(ax, prompt: Dict[str, Any],
                                press: bool = True) -> Dict[str, Any]:
    """The dropdown shape of a tool-permission prompt: press the
    row to open its choice menu, press Always allow there, then
    read the row back — the grant counts only when the row reads
    Always allow. The same ladder as the button shape (switch,
    presence, stamp, claim), minus the social gates, and the press
    is the row's AXPress — never AXShowMenu, which opens the
    message's reaction menu instead (probed live, 2026-12-04)."""
    from app.services import grokbot_approvals as gate
    from app.services import muse_app as _core
    pid_ = prompt["prompt_id"]
    raw = {"kind": "tool_permission",
           "context_label": prompt["title"], "text": prompt["subtitle"],
           "source": None, "email": None, "slider": False,
           "card_id": pid_, "tool": prompt["tool"],
           "title": prompt["title"], "subtitle": prompt["subtitle"],
           "pick": "Always allow"}
    entry: Dict[str, Any] = {"card_id": pid_, "raw": raw,
                             "kind": "tool_permission",
                             "button": "Always allow",
                             "pressed": False, "verified": False,
                             "readback": "", "reason": "",
                             "queue_class": "permission",
                             "batch_total": None,
                             "posts_today": gate.posts_today()}
    if pid_ in _state["perm_pressed_ids"]:
        entry["reason"] = "permission already granted for this prompt"
        return entry
    if prompt.get("current") == "Always allow":
        _state["perm_pressed_ids"].add(pid_)
        entry["reason"] = "already set to Always allow: nothing to press"
        return entry
    if not _core.enabled():
        entry["reason"] = "Muse approvals are off or paused"
        _state["held"] += 1
        return entry
    if not _core.active():
        entry["reason"] = "away mode: you're at this computer"
        _state["held"] += 1
        return entry
    if not press or dry_run():
        entry["decision"] = "would_press"
        entry["reason"] = ("dry run: would press Always allow"
                           if dry_run() else
                           "read-only scan: not pressed")
        return entry
    if not _stamp_allows(entry, pid_):
        entry["reason"] = entry.get("reason") or "held by the approver"
        _state["held"] += 1
        return entry
    if not _core._claim_press(pid_):
        entry["reason"] = "approval already attempted or paused"
        return entry
    err = ax.perform(prompt["menu_el"], "AXPress")
    if err != 0:
        entry["uncertain"] = True
        entry["reason"] = f"permission outcome unknown: AXPress returned {err}"
        entry["readback"] = "not verified: the press did not report success"
        return entry
    time.sleep(0.9)
    try:
        pid_now = _grokbot_pid()
    except Exception:
        pid_now = None
    root2 = ax.create_app(pid_now) if pid_now else None
    choice = _dropdown_choice_el(ax, root2) if root2 is not None else None
    if choice is None:
        entry["uncertain"] = True
        entry["reason"] = "the permission row opened no Always allow choice"
        entry["readback"] = "not verified: no Always allow control appeared"
        return entry
    err = ax.perform(choice, "AXPress")
    if err != 0:
        entry["uncertain"] = True
        entry["reason"] = f"permission outcome unknown: AXPress returned {err}"
        entry["readback"] = "not verified: the menu press did not report success"
        return entry
    time.sleep(0.6)
    root3 = ax.create_app(pid_now) if pid_now else None
    now_choice = _dropdown_row_now(ax, root3, prompt) \
        if root3 is not None else None
    if now_choice != "Always allow":
        entry["uncertain"] = True
        entry["reason"] = ("the permission choice did not take: the row "
                           f"still reads {now_choice or 'unchanged'}")
        entry["readback"] = "not verified: the row did not read back " \
                             "as Always allow"
        return entry
    entry["pressed"] = True
    _state["permissions"] += 1
    _state["perm_pressed_ids"].add(pid_)
    gate.log_tool_permission(prompt["tool"], prompt["title"],
                             prompt["subtitle"])
    return entry


def _press_batch_prompt_tree(ax, prompt: Dict[str, Any],
                             press: bool = True) -> Dict[str, Any]:
    """The batch shape of a tool-permission prompt: open the
    chevron beside Allow, press Allow all in its menu, then read
    the card back — the grant counts only when the card shows
    "Allowed N / N". The same ladder as the other shapes
    (switch, presence, stamp, claim), minus the social gates.
    Plain Allow is never pressed on any path: it is allow-once
    for the first queued action only."""
    from app.services import grokbot_approvals as gate
    from app.services import muse_app as _core
    pid_ = prompt["prompt_id"]
    raw = {"kind": "tool_permission",
           "context_label": prompt["title"], "text": prompt["subtitle"],
           "source": None, "email": None, "slider": False,
           "card_id": pid_, "tool": prompt["tool"],
           "title": prompt["title"], "subtitle": prompt["subtitle"],
           "pick": "Allow all"}
    entry: Dict[str, Any] = {"card_id": pid_, "raw": raw,
                             "kind": "tool_permission",
                             "button": "Allow all",
                             "pressed": False, "verified": False,
                             "readback": "", "reason": "",
                             "queue_class": "permission",
                             "batch_total": prompt.get("batch_total"),
                             "posts_today": gate.posts_today()}
    if pid_ in _state["perm_pressed_ids"]:
        entry["reason"] = "permission already granted for this prompt"
        return entry
    if prompt.get("resolved"):
        _state["perm_pressed_ids"].add(pid_)
        entry["reason"] = "already fully allowed: nothing to press"
        return entry
    if not _core.enabled():
        entry["reason"] = "Muse approvals are off or paused"
        _state["held"] += 1
        return entry
    if not _core.active():
        entry["reason"] = "away mode: you're at this computer"
        _state["held"] += 1
        return entry
    if not press or dry_run():
        entry["decision"] = "would_press"
        entry["reason"] = ("dry run: would press Allow all"
                           if dry_run() else
                           "read-only scan: not pressed")
        return entry
    if not _stamp_allows(entry, pid_):
        entry["reason"] = entry.get("reason") or "held by the approver"
        _state["held"] += 1
        return entry
    if not _core._claim_press(pid_):
        entry["reason"] = "approval already attempted or paused"
        return entry
    menu_el = prompt.get("menu_el")
    if menu_el is None:
        entry["uncertain"] = True
        entry["reason"] = "the batch prompt shows no menu control to open"
        entry["readback"] = "not verified: no chevron found; " \
                            "Allow is never pressed"
        return entry
    err = ax.perform(menu_el, "AXPress")
    if err != 0:
        entry["uncertain"] = True
        entry["reason"] = f"permission outcome unknown: AXPress returned {err}"
        entry["readback"] = "not verified: the press did not report success"
        return entry
    try:
        pid_now = _grokbot_pid()
    except Exception:
        pid_now = None
    choice = None
    for action in ("AXPress", "AXShowMenu"):
        if action == "AXShowMenu":
            ax.perform(menu_el, "AXShowMenu")
        time.sleep(0.9)
        root2 = ax.create_app(pid_now) if pid_now else None
        choice = _batch_choice_el(ax, root2) if root2 is not None else None
        if choice is not None:
            break
    if choice is None:
        ax.perform(menu_el, "AXCancel")
        entry["uncertain"] = True
        entry["reason"] = "the batch prompt opened no Allow all choice"
        entry["readback"] = "not verified: no Allow all control appeared"
        return entry
    err = ax.perform(choice, "AXPress")
    if err != 0:
        entry["uncertain"] = True
        entry["reason"] = f"permission outcome unknown: AXPress returned {err}"
        entry["readback"] = "not verified: the menu press did not report success"
        return entry
    time.sleep(0.6)
    root3 = ax.create_app(pid_now) if pid_now else None
    if root3 is None or _allowed_count_in(ax, root3) is None:
        entry["uncertain"] = True
        entry["reason"] = "the batch grant did not take: no Allowed " \
                          "N / N read-back"
        entry["readback"] = "not verified: the card did not read back " \
                            "as fully allowed"
        return entry
    entry["pressed"] = True
    entry["readback"] = "Allowed N / N shown in the window"
    _state["permissions"] += 1
    _state["perm_pressed_ids"].add(pid_)
    gate.log_tool_permission(prompt["tool"], prompt["title"],
                             prompt["subtitle"])
    return entry


# ------------------------------------------------------------------ one tree (own walk)
@pooled
def scan_tree(ax, root, press: bool = True) -> List[Dict[str, Any]]:
    """Find Grok Bot cards in one tree, gate them, press the ones the
    rules allow. ax/root are injectable for tests, in the FakeAX
    shape of the muse_app / muse_options suites. The whole queue in
    the tree is worked: a blocked, expired or stuck card is stepped
    over, never a stop."""
    from app.services import grokbot_approvals as gate
    from app.services import muse_app as _core
    ax = _cached(ax)      # one snapshot per scan; any press throws it away
    entries: List[Dict[str, Any]] = []
    nodes = _find_card_nodes(ax, root)
    sliders = _carousel_sliders(ax, root, nodes)
    batch_total = _batch_total(ax, root)
    present = set()
    for secret in _find_secrets(ax, root):
        # Secrets first: a code Bible is waiting on gates the
        # prompts and cards behind it, so it is filled (or logged
        # as awaiting the owner) before anything else in this
        # tree is decided. The pass re-enumerates after the fill.
        present.add(secret["secret_id"])
        entry = _fill_secret_tree(ax, secret, press=press)
        entry["batch_total"] = batch_total
        entries.append(entry)
        _log(entry)
    prompts = _find_prompts(ax, root)
    for prompt in prompts:
        # Prompts first: a permission prompt gates the cards
        # behind it, so it is granted (or held) before any card
        # in this tree is decided. The pass re-enumerates after
        # the press, and the surfaced card is then worked by the
        # normal card flow with every gate.
        present.add(prompt["prompt_id"])
        entry = (_press_dropdown_prompt_tree(ax, prompt, press=press)
                 if prompt.get("dropdown")
                 else _press_batch_prompt_tree(ax, prompt, press=press)
                 if prompt.get("batch")
                 else _press_prompt_tree(ax, prompt, press=press))
        entry["batch_total"] = batch_total
        entries.append(entry)
        _log(entry)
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
        if cid in _state["pressed_ids"] and cid not in _state["verified_ids"]:
            # Pressed but never verified. If the card is STILL
            # actionable long after the press, the press did not
            # take (the 2026-12-04 phantom press into a half-loaded
            # window) — press it again, up to the attempt cap,
            # instead of skipping it forever.
            att = _state["press_attempts"].get(cid)
            retry_due = att is not None \
                and int(att.get("n") or 0) < PRESS_MAX_ATTEMPTS \
                and time.time() - float(att.get("last") or 0) \
                >= PRESS_RETRY_AFTER_SEC
            if not retry_due:
                entry["reason"] = "already pressed: not pressing again"
                _log(entry)
                continue
            entry["retry"] = int(att.get("n") or 0)
            try:
                _core._release_press(cid)   # the stale claim blocks a re-claim
            except Exception:
                pass
        elif cid in _state["pressed_ids"]:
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
    for unp in _find_unpressables(ax, root, nodes, prompts):
        raw = unp["raw"]
        cid = raw["card_id"]
        present.add(cid)
        if cid not in _state["logged_ids"]:
            _state["unpressable"] += 1
        entry = {"card_id": cid, "raw": raw, "kind": raw["kind"],
                 "button": None, "pressed": False, "verified": False,
                 "readback": "", "queue_class": "unpressable",
                 "reason": "no Post / Reply / Send button on this card: "
                           "logged with its text and stepped over",
                 "batch_total": batch_total,
                 "posts_today": gate.posts_today()}
        entries.append(entry)
        _log(entry)
    _state["perm_pressed_ids"] &= present
    _state["secret_filled_ids"] &= present
    _state["secret_awaiting_ids"] &= present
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


def _partner_press_prompt(raw: Dict[str, Any], skip_ids: Optional[set],
                          want_front: bool, away: bool) -> Dict[str, Any]:
    """One tool-permission prompt of a Partner Grok Bot scan,
    decided here and pressed through the Partner:
    _partner_press_card's ladder minus the social gates and the
    post counter (a permission press carries no content and is
    not a post). Only Always allow is ever requested."""
    from app.services import grokbot_approvals as gate
    from app.services import muse_app as _core
    from app.services import partner_client
    pid_ = raw.get("prompt_id") or ""
    nraw = {"kind": "tool_permission",
            "context_label": raw.get("title") or "",
            "text": raw.get("subtitle") or "",
            "source": None, "email": None, "slider": False,
            "card_id": pid_, "tool": raw.get("tool") or "",
            "title": raw.get("title") or "",
            "subtitle": raw.get("subtitle") or "",
            "pick": "Always allow"}
    entry: Dict[str, Any] = {"card_id": pid_, "raw": nraw,
                             "kind": "tool_permission",
                             "button": "Always allow",
                             "pressed": False, "verified": False,
                             "readback": "", "reason": "",
                             "queue_class": "permission",
                             "batch_total": raw.get("batch_total"),
                             "posts_today": gate.posts_today()}
    try:
        if pid_ in (skip_ids or set()) or pid_ in _state["perm_pressed_ids"]:
            entry["reason"] = "permission already granted for this prompt"
            return entry
        if dry_run():
            entry["decision"] = "would_press"
            entry["reason"] = "dry run: not pressed (test mode)"
            return entry
        if pid_ in _core._pending_presses():
            entry["reason"] = "approval already attempted: waiting for prompt to disappear"
            return entry
        if not _core.active():
            entry["reason"] = "approval paused or user presence changed"
            return entry
        if not _stamp_allows(entry, pid_):
            return entry   # the stamp held: entry['reason'] says which
        if not _core._claim_press(pid_):
            entry["reason"] = "approval already attempted or paused"
            return entry
        r = partner_client.grokbot_press_prompt(pid_, front=want_front,
                                                away=away)
        if r is None:
            entry["reason"] = "permission outcome unknown: check Grok Bot before retrying"
            entry["uncertain"] = True
            return entry
        if r.get("trusted") is False or r.get("_status"):
            entry["reason"] = "partner press refused: the Partner is not trusted"
            entry["uncertain"] = True
            return entry
        entry["pressed"] = bool(r.get("pressed")) \
            and r.get("button") == "Always allow"
        if not entry["pressed"]:
            entry["reason"] = r.get("reason") or "press failed"
            entry["uncertain"] = True
            return entry
        _state["permissions"] += 1
        _state["perm_pressed_ids"].add(pid_)
        gate.log_tool_permission(nraw["tool"], nraw["title"],
                                 nraw["subtitle"])
    except Exception as e:
        # One prompt's failure is its own alone (the queue rule).
        entry["reason"] = f"press failed for this prompt: {str(e)[:120]}"
        entry["press_error"] = True
        logger.warning(f"grokbot queue: prompt {pid_} failed in isolation: {e}")
    return entry


def _partner_fill_secret(raw: Dict[str, Any], skip_ids: Optional[set],
                         want_front: bool, away: bool) -> Dict[str, Any]:
    """One Secrets card of a Partner Grok Bot scan, decided here
    and filled through the Partner: _partner_press_prompt's
    ladder, with the stored value resolved here (the Partner only
    fills and presses Submit). An unknown name, or a known name
    with no stored value, is left untouched and logged
    secret_awaiting_owner — Xod never guesses a code. The value
    crosses to the Partner in the fill call's body only; it is
    never logged and never put on the entry."""
    from app.services import grokbot_approvals as gate
    from app.services import grokbot_secrets
    from app.services import muse_app as _core
    from app.services import partner_client
    secret = {"secret_id": raw.get("secret_id") or "",
              "name": raw.get("name"), "title": raw.get("title") or "",
              "app": raw.get("app") or "",
              "field_label": raw.get("field_label") or ""}
    entry = _secret_entry(secret)
    sid = secret["secret_id"]
    try:
        if sid in (skip_ids or set()) or sid in _state["secret_filled_ids"]:
            entry["reason"] = "secret already filled for this showing"
            return entry
        if secret["name"] is None:
            return _await_secret(
                entry, secret,
                f"unknown secret '{secret['field_label']}': Xod holds "
                f"no code under that name; left untouched for the owner")
        value = grokbot_secrets.get_value(secret["name"])
        if not value:
            return _await_secret(
                entry, secret,
                f"no stored value for {secret['name']}: awaiting the "
                f"owner entering it in Xod; left untouched")
        if dry_run():
            entry["decision"] = "would_fill"
            entry["reason"] = "dry run: not filled (test mode)"
            return entry
        if sid in _core._pending_presses():
            entry["reason"] = "approval already attempted: waiting for card to disappear"
            return entry
        if not _core.active():
            entry["reason"] = "approval paused or user presence changed"
            return entry
        if not _stamp_allows(entry, sid):
            return entry   # the stamp held: entry['reason'] says which
        if not _core._claim_press(sid):
            entry["reason"] = "approval already attempted or paused"
            return entry
        r = partner_client.grokbot_fill_secret(sid, value,
                                               front=want_front, away=away)
        if r is None:
            entry["reason"] = "secret outcome unknown: check Grok Bot before retrying"
            entry["uncertain"] = True
            return entry
        if r.get("trusted") is False or r.get("_status"):
            entry["reason"] = "partner fill refused: the Partner is not trusted"
            entry["uncertain"] = True
            return entry
        if not r.get("filled"):
            entry["reason"] = r.get("reason") or "fill failed"
            entry["uncertain"] = True
            return entry
        entry["pressed"] = True
        entry["filled"] = True
        _state["secrets"] += 1
        _state["secret_filled_ids"].add(sid)
        gate.log_secret_fill(secret["name"], secret["title"],
                             secret["app"])
    except Exception as e:
        # One secret's failure is its own alone (the queue rule).
        entry["reason"] = f"fill failed for this secret: {str(e)[:120]}"
        entry["press_error"] = True
        logger.warning(f"grokbot queue: secret {sid} failed in isolation: {e}")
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
    scan_src = first
    if not want_front and not dry_run() and any(
            c.get("button") is None and not c.get("expired") for c in raws):
        second = partner_client.grokbot_scan(front=True)
        if second and second.get("trusted") is not False \
                and not second.get("_status"):
            raws, want_front = second.get("cards") or [], True
            scan_src = second
    away = bool((_core._state.get("away_now") or {}).get("away")) \
        if _core.mode() == "away" else False
    entries = []
    for sraw in scan_src.get("secrets") or []:
        # Secrets first, as in the own walk: the code gates the
        # prompts and cards behind it.
        e = _partner_fill_secret(sraw, skip_ids, want_front, away)
        e.setdefault("batch_total", first.get("batch_total"))
        entries.append(e)
        _log(e)
    for praw in scan_src.get("prompts") or []:
        # Prompts first, as in the own walk: the card behind a
        # prompt surfaces only once the prompt is granted, and
        # scan()'s re-enumeration then works it with every gate.
        e = _partner_press_prompt(praw, skip_ids, want_front, away)
        e.setdefault("batch_total", first.get("batch_total"))
        entries.append(e)
        _log(e)
    for raw in raws:
        e = _partner_press_card(raw, skip_ids, want_front, away)
        e.setdefault("batch_total", first.get("batch_total"))
        entries.append(e)
        _log(e)
    for unp in scan_src.get("unpressables") or []:
        if unp.get("card_id") and unp["card_id"] not in _state["logged_ids"]:
            _state["unpressable"] += 1
        entries.append({"card_id": unp.get("card_id") or "",
                        "raw": {"kind": unp.get("kind") or "post",
                                "context_label": unp.get("context_label") or "",
                                "text": unp.get("text") or "",
                                "source": None, "email": None,
                                "slider": False,
                                "card_id": unp.get("card_id") or ""},
                        "kind": unp.get("kind") or "post",
                        "button": None, "pressed": False, "verified": False,
                        "readback": "", "queue_class": "unpressable",
                        "reason": "no Post / Reply / Send button on this "
                                  "card: logged with its text and "
                                  "stepped over",
                        "batch_total": first.get("batch_total"),
                        "posts_today": 0})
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
@pooled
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


WAKE_AFTER_STILL_SCANS = 3    # ~2 min of identical trees at the 45s backstop
WAKE_MIN_INTERVAL = 600.0     # at most one wake per 10 min
WEDGE_AFTER_SEC = 1200.0      # 20 min of identical trees: past wake territory
WEDGE_MIN_WAKES = 2           # wakes already fired into this still stretch
RELAUNCH_MIN_INTERVAL = 3600.0   # at most one auto-relaunch per hour
RELAUNCH_SETTLE_SEC = 30.0    # no presses while a relaunched app loads


def _tree_fingerprint(ax, root) -> str:
    """A hash of everything in the tree that would change if the app
    rendered anything new: static texts, button labels, links."""
    import hashlib
    h = hashlib.sha256()
    for el in _subtree(ax, root):
        role = str(ax.attr(el, "AXRole") or "")
        if role in ("AXStaticText", "AXButton", "AXLink", "AXHeading",
                    "AXTextArea", "AXTextField"):
            h.update(role.encode())
            h.update((_label(ax, el) or "").encode())
            h.update(b"\0")
    return h.hexdigest()


def _note_still_tree(fp: str, now: float) -> bool:
    """Track consecutive identical trees; True when a wake is due.
    A live-but-idle window also reads identical, so the wake itself
    is harmless and throttled (see _wake_window). Also tracks how
    long the tree has been still and how many wakes this stretch
    has absorbed — the wedge signal (see _note_wedged)."""
    if fp == _state.get("last_fingerprint"):
        _state["still_scans"] = int(_state.get("still_scans") or 0) + 1
    else:
        _state["last_fingerprint"] = fp
        _state["still_scans"] = 0
        _state["still_since"] = now
        _state["wakes_this_still"] = 0
    if _state["still_scans"] >= WAKE_AFTER_STILL_SCANS \
            and now - float(_state.get("last_wake") or 0) >= WAKE_MIN_INTERVAL:
        _state["last_wake"] = now
        _state["still_scans"] = 0
        _state["wakes"] = int(_state.get("wakes") or 0) + 1
        _state["wakes_this_still"] = int(_state.get("wakes_this_still") or 0) + 1
        return True
    return False


def _note_wedged(now: float) -> bool:
    """True when the tree has been identical far past what a wake
    scroll can fix: a long still stretch that already absorbed
    several wakes. That is the app wedged on a stale session, not
    a frozen tree — on 2026-12-04 the Grok Bot window sat on the
    previous night's conversation for twelve hours (78 wakes)
    while the morning's cards existed only on the server."""
    since = _state.get("still_since")
    if since is None or now - float(since) < WEDGE_AFTER_SEC:
        return False
    if int(_state.get("wakes_this_still") or 0) < WEDGE_MIN_WAKES:
        return False
    return now - float(_state.get("last_relaunch") or 0) >= RELAUNCH_MIN_INTERVAL


_relaunch_fn = None   # test seam: (pid) -> bool; default _relaunch_app


def _relaunch_app(pid: int) -> bool:
    """Quit and reopen the Grok Bot app. The conversation is
    server-side (the phone keeps it live), so a relaunch loses
    nothing and resyncs the window — proven by hand on 2026-12-04,
    when a relaunch surfaced a morning of invisible cards at
    once."""
    try:
        subprocess.run(["osascript", "-e", f'quit app "{APP_NAME}"'],
                       timeout=15, capture_output=True)
        for _ in range(20):
            if _grokbot_pid() is None:
                break
            time.sleep(0.5)
        subprocess.run(["open", "-a", APP_NAME], timeout=15,
                       capture_output=True)
        return True
    except Exception:
        return False


def _escalate_wedge(now: float) -> None:
    """The relaunch happened: count it, reset the still tracking,
    and leave a note where Tree looks. Never more than the
    RELAUNCH_MIN_INTERVAL throttle allows."""
    _state["last_relaunch"] = now
    _state["relaunches"] = int(_state.get("relaunches") or 0) + 1
    _state["last_fingerprint"] = None
    _state["still_scans"] = 0
    _state["still_since"] = None
    _state["wakes_this_still"] = 0
    logger.warning("Grok Bot card watcher: the app looked wedged on a "
                   "stale session (tree unchanged through several "
                   "wakes); relaunched it")
    try:
        from app.services import muse_escalate
        muse_escalate.escalate(
            "grokbot_app_wedged", f"relaunch-{int(now)}",
            surface="grokbot_app", title="Grok Bot app relaunched",
            text="", button=None,
            tried=["wake scrolls into an unchanged accessibility tree"],
            reason="the Grok Bot window sat on a stale session with an "
                   "unchanged tree well past the wake's reach; the "
                   "watcher relaunched the app to resync it")
    except Exception:
        pass


@pooled
def _wake_window(pid: int) -> bool:
    """Nudge a backgrounded Grok Bot window awake. Chromium freezes
    a window's accessibility tree while the app sits in the
    background, so cards that arrive then are invisible to the
    watcher — the 2026-12-03 6:30 PM slot sat unpressed until a
    scroll in the window woke the tree, and both cards pressed
    within seconds. A net-zero scroll posted straight to the pid
    wakes the renderer without stealing focus or moving anything."""
    try:
        import Quartz
        wins = Quartz.CGWindowListCopyWindowInfo(
            Quartz.kCGWindowListOptionOnScreenOnly, Quartz.kCGNullWindowID)
        target = None
        for w in wins or []:
            if int(w.get("kCGWindowOwnerPID") or 0) != pid:
                continue
            b = w.get("kCGWindowBounds") or {}
            area = float(b.get("Width") or 0) * float(b.get("Height") or 0)
            if area and (target is None or area > target[0]):
                target = (area, b)
        if target is None:
            return False
        b = target[1]
        cx = float(b.get("X") or 0) + float(b.get("Width") or 0) / 2.0
        cy = float(b.get("Y") or 0) + float(b.get("Height") or 0) / 2.0
        for delta in (1, -1):
            ev = Quartz.CGEventCreateScrollWheelEvent(
                None, Quartz.kCGScrollEventUnitLine, 1, delta)
            if ev is None:
                return False
            Quartz.CGEventSetLocation(ev, Quartz.CGPointMake(cx, cy))
            Quartz.CGEventPostToPid(pid, ev)
        return True
    except Exception:
        return False


def _scan_own(pid: int) -> Dict[str, Any]:
    ax = _ax_api()
    if not ax.trusted():
        raise PermissionError("Xod needs Accessibility access to press buttons "
                              "in the Grok Bot app (not in effect: the grant "
                              "may be stale after an app update)")
    if not dry_run():
        try:
            fp = _tree_fingerprint(ax, ax.create_app(pid))
            now = time.time()
            if _note_still_tree(fp, now):
                if _wake_window(pid):
                    logger.info("Grok Bot card watcher: woke a still window")
                    time.sleep(0.8)
            if _note_wedged(now):
                # Past the wake's reach: the app itself is wedged on
                # a stale session. Relaunch it and sit this pass
                # out; the next pass meets the fresh app.
                if (_relaunch_fn or _relaunch_app)(pid):
                    _escalate_wedge(now)
                    return {"running": True, "approved": []}
        except Exception:
            pass
    # A just-relaunched app is still loading its window: look, but
    # do not press — a press into a half-loaded webview is how the
    # 2026-12-04 phantom press happened.
    press_ok = time.time() - float(_state.get("last_relaunch") or 0) \
        >= RELAUNCH_SETTLE_SEC
    by_id: Dict[str, Dict[str, Any]] = {}
    order: List[str] = []
    presses = 0
    fronted = False
    prev = None
    try:
        while True:
            root = ax.create_app(pid)
            entries = scan_tree(ax, root, press=press_ok)
            _process_pending_verifies(ax, ax.create_app(pid))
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
def _stored_secret_names() -> List[str]:
    """Stored secret NAMES for the status surface (never values):
    the only secret-shaped thing status may carry."""
    try:
        from app.services import grokbot_secrets
        return grokbot_secrets.stored_names()
    except Exception:
        return []


def _task_running(task: Any) -> bool:
    if task is None:
        return False
    try:
        return not task.done()
    except Exception:
        return True


def _shed() -> bool:
    try:
        from app.services import footprint
        return footprint.shed("grokbot")
    except Exception:
        return False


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
            "permissions_pressed": _state["permissions"],
            "unpressable": _state["unpressable"],
            "secrets_filled": _state["secrets"],
            "wakes": _state.get("wakes", 0),
            "relaunches": _state.get("relaunches", 0),
            "secrets_stored": _stored_secret_names(),
            "policy": "the Muse approval presser, on Grok Bot's window: "
                      "gates first (privacy, thread cap, daily counter), "
                      "Discard never pressed, slider reply cards hit as "
                      "Reply (Turbo), Bible's tool-permission prompts "
                      "granted with Always allow (never Deny, never a "
                      "post, never counted), Secrets cards filled from "
                      "the owner's stored codes and submitted (never a "
                      "post, never counted, values never shown), "
                      "buttonless cards logged "
                      "as unpressable and stepped over, a press counts "
                      "only on window read-back (re-checked on later "
                      "passes, and re-pressed when it never took), "
                      "permission rows in the dropdown shape are "
                      "opened and set to Always allow the same way, "
                      "batch prompts are granted with Allow all from "
                      "their chevron menu the same way (plain Allow "
                      "never pressed), "
                      "and an app wedged on a stale session is "
                      "relaunched when wakes stop helping",
            "last": _state["last"], "error": _state.get("error"),
            "shed": _shed(), "shed_note": ("paused by the memory guardrail: the backend "
                    "footprint grew over budget, so this watcher is off until it falls "
                    "back or Xod restarts") if _shed() else None}


# Settle pacing (leak round 2): wait for the window to stop changing for a
# beat, which is when a card has finished rendering; a window that never
# goes quiet is still looked at within fifteen seconds of the first change.
_pacer = Pacer(BACKSTOP_SEC, MIN_SCAN_INTERVAL, settle_sec=2.0, max_event_delay_sec=15.0)


def _sync_observer(pid: Optional[int]) -> None:
    """An AXObserver on exactly this Grok Bot pid (the muse_app pattern): it only
    notes that the window changed; the watch loop stays the one scanner, so two
    walks can never press the same card at once. Any failure leaves the backstop."""
    obs = _state.get("observer")
    if pid is None:
        if obs is not None:
            try:
                obs.stop()
            except Exception:
                pass
            _state["observer"], _state["observer_pid"] = None, None
        return
    alive = True
    if obs is not None and callable(getattr(obs, "alive", None)):
        alive = bool(obs.alive())
    if obs is not None and _state.get("observer_pid") == pid and alive:
        return
    if obs is not None:
        try:
            obs.stop()
        except Exception:
            pass
        _state["observer"], _state["observer_pid"] = None, None
    if time.time() - float(_state.get("observer_retry_at") or 0.0) < 60.0:
        return   # an observer that keeps dying is retried a minute apart, not every tick
    _state["observer_retry_at"] = time.time()
    try:
        from app.services import muse_backends as _backends
        b = _backends.backend()
        _state["observer"] = b.observer(pid, _pacer.note_event) if b else None
        _state["observer_pid"] = pid if _state["observer"] is not None else None
    except Exception:
        _state["observer"], _state["observer_pid"] = None, None


async def _watch() -> None:
    _state["loop"] = asyncio.get_running_loop()
    tick = 0
    while True:
        try:
            from app.services import muse_app as _core
            if await asyncio.to_thread(lambda: _core.enabled() and _core.active()):
                tick += 1
                if tick % 5 == 1:      # finding the app and (re)attaching the observer: every ~5s, not every tick
                    _sync_observer(await asyncio.to_thread(_grokbot_pid))
                from app.services import footprint
                if _pacer.due() and not footprint.shed("grokbot"):
                    _pacer.mark()
                    await asyncio.to_thread(scan)
                    _state["error"] = None
            else:
                _sync_observer(None)
        except Exception as e:
            if "platform" in str(e) or "backend" in str(e):
                _state["error"] = "waiting for the desktop backend to come up"
            else:
                _state["error"] = f"Can't reach Grok Bot's cards: {str(e)[:200]}"
            logger.warning(f"Grok Bot card watcher: {e}")
        await asyncio.sleep(1)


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
    # No backend check here: at app boot _apply can run before the
    # accessibility backend exists, and the old early return left the
    # watcher dead until someone re-applied the setting by hand
    # (2026-12-03 boot race: watching stayed false, seen stayed 0).
    # The watch loop retries forever, so starting now and letting the
    # first scans fail soft until the backend arrives is the fix.
    with _start_lock:
        if _task_running(_state.get("task")):
            return
        try:
            asyncio.get_running_loop()
        except RuntimeError:
            _start_thread_locked()
            return
        _state["task"] = asyncio.create_task(_watch())
