"""
The Muse desktop app (not the `muse` CLI that Crew drives): when you've switched on "Approve everything
Muse and Claude Code ask", Xod watches the app's approval cards and presses the approving button on each
one for you, through macOS Accessibility (pressed directly, so it works whatever window is in front and
never moves your mouse).

For cards covered by the auto-approve switch, prefer Always allow for a
recipient/site. Unscoped permanent permission buttons are never selected.

Xod doesn't poll every few seconds: macOS tells it the moment Muse's window changes (an Accessibility
observer on Muse's pid), it waits 300ms for the window to settle, then scans — a card should be handled
within a couple of seconds of appearing. A slow scan every 30s is the backstop in case an event is missed.
The observer follows Muse across restarts and stops when the switch is off. The scan itself walks the
Accessibility tree in-process with pyobjc; driving System Events per element took ~25s a scan.

The switch has three positions: off, always, and away. Away presses cards only while you're away from the
computer (its screen is locked, or nothing was typed or clicked for away_minutes()), so Muse is never brought
forward while you're working; cards that came in meanwhile are handled the moment you leave. Any position can be
paused for a while (it comes back as it was), and chat and the phone can change it (muse_approvals tool,
phone_api muse.*), which sends a notification. Crew jobs' own requests follow the switch, not your presence:
they're answered inside Xod and never take the screen.

Every card seen is logged once, ever (a hash of the card in the approvals DB survives restarts): its type
("Approval request for Gmail" → Gmail), the button pressed, and for Gmail the From/To/Subject/attachments;
the full card text is in the row's detail. A card it may not press is logged too, with the reason. At 8 AM,
if anything happened, one summary notification and one history entry say what was approved overnight.

Muse only takes some presses (the screenshot cards above all), and only shows some cards' buttons, while its
window is in front. So when a pressed card is still showing, or a card shows no buttons, Xod brings Muse forward for
that one look, presses, and puts the app you were in back in front: about a second, and only then. An expired card
is logged as expired and never pressed.

TURBO PRESS (1.1.71, owner order 2026-12-04): the auto-approve switch is Xod's turbo for Muse's own
background approval cards, the same way turbo auto-approves Bible's prompts in the Grok Bot app: with the
switch on, every card is approved, whatever its shape. The Muse app accepts some AX presses without
acting on them (2026-12-04: 112 of 122 stamped presses re-read as still showing, and the unapproved cards
stacked in the owner's queue until they expired), so a press that the re-read shows did not take is
retried once as a real mouse click on the same button, Muse brought forward for the click and the other
app put back after. Only the re-read decides whether a press counted: a press by either mechanism that
leaves the card showing is recorded as not taken, never as pressed. Cards the panel shows only as
tappable rows (no "Approval request" group until the row is opened) are opened by pressing the row,
which approves nothing; the next look handles the card through the same reviewed press path.

Test mode: XOD_MUSE_APP_DRY_RUN=1 makes scans read-only (nothing is ever pressed), so the switch and the
UI can be click-tested without touching real cards.

Since 2026-11-22 each press is stamped by the approver (services/muse_review.py) under the owner's
rubber-stamp policy: you approved Xod once, so Xod presses every card it picks a button for — no
second-guessing, no model in the press path. The stamp and every acted outcome land in the approver
audit (DATA_DIR/muse_approver/audit.jsonl) and in the card's approvals-history row. Mode "decide"
is the approver's pause (stamps logged, nothing pressed); mode "off" restores the pre-approver
behavior exactly.

The panel is a queue (owner directive, 2026-11-24): cards stack, and an expired card stays
visible with no controls at all — no Allow, no Deny, no dismiss (a Muse app bug, reported to
the Muse team). So a watcher pass classifies every card it can see (actionable, expired,
stuck, waiting), presses actionable cards one at a time with a fresh enumeration after each
press, and steps over expired and stuck cards: they are logged with their class and the skip
reason, they never earn a second fronted look once one fronted look has confirmed they have
no controls, and one card's failure is recorded on that card alone — it never aborts the pass
or blocks the cards queued behind it.
"""
import asyncio
import hashlib
import json
import logging
import os
import re
import subprocess
import sys
import threading
import time
import uuid
from datetime import datetime
from typing import Any, Callable, Dict, List, Optional

from app.services.objc_pool import pooled

logger = logging.getLogger("xod.muse_app")

SETTING = "muse_auto_approve"
BACKSTOP_SEC = 5.0 if sys.platform == "win32" else 30.0
DEBOUNCE_SEC = 0.3
# After a window-change trigger, look three times: cards build in stages, and the buttons (the part
# Xod presses) often arrive a beat after the card itself. Each look is a ~0.25s tree walk with no
# model call and no screenshot, and looks only ever happen on a trigger or the 30s backstop.
BURST_DELAYS = (0.25, 1.0, 2.5)   # the staged looks one trigger used to take; kept for the record
# 2026-12-10 leak fix: on a busy Muse app the observer fired near-constantly and each
# trigger took all three staged looks, a full tree walk every couple of seconds all day.
# Now a trigger takes ONE look, and observer looks are at least MIN_SCAN_INTERVAL apart:
# a button that renders late fires its own window-change event, which is deferred to the
# interval boundary, never dropped. Worst case a card waits about 5s instead of 2.5s;
# the 30s backstop and the press-confirmation look are unchanged.
MIN_SCAN_INTERVAL = 5.0
BURST_SETTLE = 0.25
SCAN_TIMEOUT = 10.0  # a healthy in-process walk takes well under a second; this only guards a stuck tree
REPRESS_AFTER = 4.0   # legacy name: delay before checking whether a pressed card disappeared
MAX_PRESS_TRIES = 1   # no repeat of a successful/uncertain action while its card remains visible
FRONT_SETTLE = 0.6    # after bringing Muse forward (or before putting the other app back): let the window settle
SUMMARY_HOUR = 8
MODES = ("off", "always", "away")
PAUSE_SETTING = "muse_auto_approve_paused_until"
AWAY_SETTING = "muse_away_minutes"
DEFAULT_AWAY_MIN = 5
DRY_RUN = bool(os.environ.get("XOD_MUSE_APP_DRY_RUN"))

_state: Dict[str, Any] = {"task": None, "warned": False, "last": None, "count": 0, "error": None,
                          "present": set(), "pressed_ids": set(), "press_marks": {}, "fail_logged": set(), "scan_lock": None,
                          "observer": None, "observer_pid": None, "observer_retry_at": 0.0, "debouncer": None,
                          "loop": None, "backstop_at": 0.0, "reviews": {}, "last_error_audited": None,
                          "press_one": False, "stuck_fronted": set()}
_intent_lock = threading.RLock()


def mode() -> str:
    """off, always, or away (only while you're away from this computer). Defaults to 'always'
    (stored as 'on') so Xod auto-approves cards out of the box; stored as off/on/away so an
    older Xod reading the same settings sees 'away' as off rather than as always."""
    from app.services.storage import get_setting
    v = get_setting(SETTING, "on")
    return "always" if v == "on" else (v if v in MODES else "off")


def paused_until() -> float:
    """When a pause ends (epoch seconds), or 0 when it isn't paused."""
    from app.services.storage import get_setting
    try:
        t = float(get_setting(PAUSE_SETTING, "0") or 0)
    except ValueError:
        return 0.0
    return t if t > time.time() else 0.0


def away_minutes() -> int:
    from app.services.storage import get_setting
    try:
        return max(1, min(240, int(get_setting(AWAY_SETTING, str(DEFAULT_AWAY_MIN)) or DEFAULT_AWAY_MIN)))
    except ValueError:
        return DEFAULT_AWAY_MIN


def enabled() -> bool:
    """The switch is on (always or away) and not paused: Xod watches Muse and approves Crew jobs' requests."""
    return mode() != "off" and not paused_until()


def user_away() -> Dict[str, Any]:
    """Whether you're away from this computer: its screen is locked, or nothing was typed or clicked for
    away_minutes(). When neither can be read, you're taken to be here (nothing is pressed on a guess)."""
    from app.services import power
    locked, idle = power.is_locked(), power.idle_seconds()
    if locked:
        return {"away": True, "why": "the screen is locked", "idle_sec": idle}
    if idle is not None and idle >= away_minutes() * 60:
        return {"away": True, "why": f"no typing or clicks for {int(idle // 60)} min", "idle_sec": idle}
    return {"away": False, "why": "you're using this computer" if idle is not None else "can't tell if you're here",
            "idle_sec": idle}


def _check_active() -> bool:
    """Press Muse's cards now? Always mode: yes. Away mode: only while you're away. Cached briefly, since the
    observer thread asks too and the lock check runs ioreg."""
    if not enabled():
        _state["away_now"] = None
        return False
    if mode() == "always":
        return True
    _state["away_now"] = user_away()
    _state["away_at"] = time.time()
    return bool(_state["away_now"]["away"])


def active() -> bool:
    from app.services import run_mode
    if run_mode.skip("muse_app"):
        return False
    if mode() == "away" and enabled() and time.time() - (_state.get("away_at") or 0) < 2.0 and _state.get("away_now"):
        return bool(_state["away_now"]["away"])
    return _check_active()


def set_mode(new: str, pause_minutes: Optional[float] = None, by: str = "you") -> Dict[str, Any]:
    """Switch to off / always / away, or pause it for a while (pause_minutes, then it comes back as it was).
    'resume' ends a pause. by is who asked (you in the app, chat, phone): a change from chat or the phone
    sends a notification, so a switch nobody at the computer touched never goes unnoticed."""
    from app.services.storage import set_setting
    new = {"on": "always", "true": "always", "false": "off"}.get(str(new).lower(), str(new).lower())
    before = mode() if enabled() else ("paused" if paused_until() else "off")
    if new == "pause":
        mins = max(1.0, min(24 * 60.0, float(pause_minutes or 60)))
        set_setting(PAUSE_SETTING, str(time.time() + mins * 60))
    elif new == "resume":
        set_setting(PAUSE_SETTING, "0")
    elif new in MODES:
        was_on = mode() != "off"
        set_setting(SETTING, {"always": "on"}.get(new, new))
        set_setting(PAUSE_SETTING, "0")
        if new != "off" and not was_on:
            set_setting("muse_auto_approve_since", str(time.time()))
    else:
        raise ValueError(f"Muse approvals can be off, always, away, pause or resume, not '{new}'.")
    _state["changed"] = {"to": new, "by": by, "at": time.time()}
    _state["away_at"] = 0.0
    if by != "you":
        try:
            from app.services.task_queue import notify
            notify("Muse approvals", f"{describe(status())} (changed from {by})")
        except Exception:
            pass
    logger.info(f"Muse approvals: {before} → {new} (by {by})")
    return _apply()


def set_away_minutes(minutes: int) -> Dict[str, Any]:
    from app.services.storage import set_setting
    set_setting(AWAY_SETTING, str(max(1, min(240, int(minutes)))))
    _state["away_at"] = 0.0
    return status()


def set_enabled(on: bool) -> Dict[str, Any]:
    return set_mode("always" if on else "off")


def _apply() -> Dict[str, Any]:
    """Make the watcher and the keep-awake hold match the switch."""
    on = enabled()
    if on:
        try:
            from app.services import power
            power.acquire("auto-approve")
        except Exception:
            pass
        start()
        try:
            from app.services import muse_chrome
            muse_chrome.start()  # the Chrome extension target (dry run) rides the same switch
        except Exception:
            pass
        try:
            from app.services import muse_options
            muse_options.start()  # chat option widgets: pick the most expansive, same switch
        except Exception:
            pass
        try:
            from app.services import grokbot_app
            grokbot_app.start()  # Grok Bot's cards (Bible's Post / Reply / Send): Xod presses, same switch
        except Exception:
            pass
    else:
        try:
            from app.services import power
            power.release("auto-approve")
        except Exception:
            pass
        _stop_observer()
        _state["error"] = None  # a warning from when it was on must not linger
        _state["warned"] = False
        _state["last_error_audited"] = None
        _state["observer_retry_at"] = 0.0
    return status()


def status() -> Dict[str, Any]:
    m, until = mode(), paused_until()
    out = {"on": enabled(), "mode": m, "paused_until": until or None, "away_minutes": away_minutes(),
           "pressing_now": active(), "changed": _state.get("changed"),
           "approved": _state["count"], "last": _state["last"],
           "last_skip": _state.get("last_skip"),
           "accessibility_error": _state.get("error") if enabled() else None,
           "dry_run": DRY_RUN, "backend": (_backends.backend().name if _backends.backend() else None)}
    try:
        from app.services import permissions
        out["permissions"] = permissions.accessibility_status(auto_approve_on=bool(out["on"]))
    except Exception:
        out["permissions"] = None
    try:
        from app.services import partner_client
        out["partner"] = partner_client.summary()
    except Exception:
        out["partner"] = None
    try:
        from app.services import muse_chrome
        out["chrome_extension"] = muse_chrome.status()
    except Exception:
        out["chrome_extension"] = None
    try:
        from app.services import muse_options
        out["chat_options"] = muse_options.status()
    except Exception:
        out["chat_options"] = None
    try:
        from app.services import grokbot_app
        out["grokbot_app"] = grokbot_app.status()
    except Exception:
        out["grokbot_app"] = None
    try:
        from app.services import muse_review
        out["review"] = muse_review.status()
    except Exception:
        out["review"] = None
    try:
        from app.services import footprint
        out["memory_guardrail"] = footprint.status()
    except Exception:
        out["memory_guardrail"] = None
    try:
        from app.services import muse_escalate
        out["escalations"] = muse_escalate.status()
    except Exception:
        out["escalations"] = None
    if m == "away" and not until:
        out["you"] = user_away()
    from app.services import run_mode
    task = _state.get("task")
    reason = None
    if m == "off":
        reason = "Desktop approvals are off."
    elif until:
        reason = "Desktop approvals are paused."
    elif out["backend"] is None:
        reason = "Desktop card watching requires Mac or Windows. Crew approvals remain separate."
    elif run_mode.skip("muse_app"):
        reason = "Lightweight mode disables desktop card watching. Turn it off and restart Xod."
    elif task is None or task.done():
        reason = "Desktop approval watcher is not running."
    elif out["accessibility_error"]:
        reason = out["accessibility_error"]
    elif out["backend"] == "mac_ax" and not (
            (out.get("partner") or {}).get("trusted") and
            (out.get("partner") or {}).get("approval_compatible")) \
            and (out.get("permissions") or {}).get("trusted") is not True:
        reason = "Accessibility access is not confirmed. Check Xod or Partner permissions before desktop approvals can run."
    elif not active():
        reason = "Waiting until you are away."
    elif DRY_RUN:
        reason = "Dry run: desktop cards are read but no approval buttons are pressed."
    if reason is None:
        try:
            from app.services import muse_review
            if muse_review.mode() == "decide":
                reason = "Approver is paused (decide-only): cards are stamped and logged, not pressed."
        except Exception:
            pass
    out["watcher_running"] = bool(task is not None and not task.done())
    out["watcher_notice"] = reason
    out["pressing_now"] = reason is None and not DRY_RUN
    try:
        pending = len(_pending_presses())
        out["approval_notice"] = (f"{pending} approval(s) awaiting confirmation. Xod will not repeat a click "
                                  "while the same card remains visible; check Muse if it stays blocked.") if pending else None
    except Exception:
        out["approval_notice"] = "The approval intent record cannot be read. Desktop approvals require recovery."
    try:
        from app.services import power
        pst = power.status()
        out.update({"awake": pst["awake_held"], "awake_held": pst["awake_held"],
                    "awake_reasons": pst["awake_reasons"], "locked": pst["locked"]})
    except Exception:
        out.update({"awake": None, "awake_held": False, "awake_reasons": [], "locked": None})
    return out


def describe(st: Dict[str, Any]) -> str:
    """One line for chat, the phone and notifications."""
    if st.get("watcher_notice"):
        return st["watcher_notice"]
    if st.get("paused_until"):
        left = max(1, int((st["paused_until"] - time.time()) // 60))
        back = "always" if st["mode"] == "always" else "only while you're away"
        return f"Muse approvals are paused for {left} more min, then back to {back}."
    if st["mode"] == "off":
        return "Muse approvals are off: every card waits for you."
    if st["mode"] == "always":
        return "Muse approvals are on: Xod presses Allow on every card."
    you = st.get("you") or {}
    now = "pressing them now (" + you.get("why", "you're away") + ")" if st.get("pressing_now") \
        else "waiting while " + you.get("why", "you're here")
    return f"Muse approvals are on only while you're away ({st['away_minutes']} min idle or the screen locked): {now}."


def _describe_error(e: Exception) -> str:
    """What Crew shows under the switch: the Accessibility fix only when that's really the problem."""
    msg = str(e).strip()
    if "accessibility" in msg.lower():
        from app.services import permissions
        return permissions.STALE_NOTICE
    return f"Can't reach the Muse app's approvals: {msg[:200]}" if msg else "Can't reach the Muse app's approvals."


# ------------------------------------------------------------------ the buttons on a card
# On the connector action cards (a Gmail send, a calendar create, a code share, ...), the
# card's own description is rendered as one big button whose label is the whole request
# (often ending in "Hide details"), next to the real actions and their Don't/Deny twins.
# None of those are the primary action: not the body text, not the details toggles, not
# the negative side. What is left is what Xod presses (owner, 2026-11-22: Xod clicks every
# approval card; a card is held only when two real actions compete and no preference
# order separates them, and the hold is logged with the reason).
_TOGGLE_LABELS = {"hide details", "show details", "see details", "details", "learn more"}
_NEGATIVE_LABELS = {"deny", "deny all", "cancel", "block", "dismiss", "no", "not now"}
_CHROME_LABELS = {
    "+", "-", "×", "x", "...", "…", "attach", "attach file", "attach files", "add file", "add files",
    "add attachment", "add attachments", "add image", "add photo", "add media", "upload file", "upload files",
    "new chat", "new conversation", "close", "minimize", "maximize", "settings", "menu", "more",
    "more options", "search", "copy", "edit", "sidebar", "toggle sidebar", "emoji", "voice", "microphone",
}
_CHROME_RE = re.compile(r"^(?:add\s+(?:file|files|attachment|attachments|image|photo|media|context)|attach(?:\s+\w+)?|upload\s+(?:file|files|image|photo)|new\s+(?:chat|thread|conversation)|open\s+menu)$", re.I)
_ACTION_VERBS = ("reply", "create", "post", "share", "continue", "approve", "confirm",
                 "upload", "submit", "accept", "proceed", "pay", "sign", "verify",
                 "grant", "enable", "book", "schedule", "invite", "add", "save",
                 "join", "follow", "react", "update", "remove", "delete", "manage")
_NEARBY_APPROVAL_VERBS = ("send", "allow", "approve", "confirm", "accept", "reply", "create", "post", "share", "continue", "submit")


def _candidate_buttons(labels: List[str]) -> List[str]:
    """A card's plausible primary actions: real buttons only — no body text, no toggles,
    no Don't/Deny side, and never chat-composer chrome like '+' or 'Add attachment'."""
    out: List[str] = []
    for l in labels:
        s = str(l).strip()
        if not s:
            continue
        low = s.lower()
        if len(s) > 80:  # the request text itself, rendered as one big button
            continue
        if not re.search(r"[a-zA-Z]{2,}", s):  # symbol-only / icon buttons like '+' or '×'
            continue
        if low in _CHROME_LABELS or _CHROME_RE.match(low):
            continue
        if low in _TOGGLE_LABELS or low.endswith(" hide details") or low.endswith(" show details") or low.endswith(" see details"):
            continue
        if low in _NEGATIVE_LABELS or low.startswith("don't ") or low.startswith("deny"):
            continue
        if low.startswith("always allow"):
            continue  # unscoped permanent grants are never the pick (scoped ones are chosen earlier)
        if low.startswith("allow always"):
            continue  # the same permanent grant, other word order
        out.append(s)
    return out


def _pick_button(labels: List[str], strict_nearby: bool = False) -> Optional[str]:
    """Prefer recipient/site/conversation Always allow, then one-time/task approvals, then the primary
    action on a connector action card (Reply on a send card, Create on an event card).
    When strict_nearby=True (climbing outside a card group), only explicit approval verbs
    are eligible so chat-composer chrome can never be pressed."""
    clean = [str(l).strip() for l in labels if str(l).strip()]
    for l in clean:
        if l.casefold() in ("always allow for this recipient", "always allow for this site",
                            "always allow for this conversation"):
            return l
    for l in clean:
        if l.lower() == "allow all once":
            return l
    for want in ("send", "allow once", "allow for this task", "allow"):
        for l in clean:
            if l.lower() == want:
                return l
    for l in clean:
        low = l.lower()
        if low.startswith("allow ") and low.endswith(" for this task"):
            return l
    cands = _candidate_buttons(clean)
    verbs = _NEARBY_APPROVAL_VERBS if strict_nearby else _ACTION_VERBS
    for want in verbs:
        for l in cands:
            low = l.lower()
            if low == want or low.startswith(want + " "):
                return l
    if not strict_nearby and len(cands) == 1:
        return cands[0]
    return None


def _card_type(title: str) -> str:
    m = re.match(r"(?i)approval request for\s+(.+)", str(title or "").strip())
    return (m.group(1).strip() if m else "Muse") or "Muse"


_FIELD_NEXT = r"(?=\s+(?:From|To|Cc|Bcc|Subject|Attachments?|Date|Send|Allow|Always|Don\'t send|Deny)\b|$)"


def _field(text: str, name: str) -> str:
    m = re.search(rf"(?i)\b{name}\s*:?\s*(.+?){_FIELD_NEXT}", text or "")
    return " ".join(m.group(1).split()).strip(" <>") if m else ""


def _card_fields(what: str, texts: Optional[List[str]] = None) -> Dict[str, Any]:
    """From/To/Subject/Attachments from the card. Each is its own element on a real card (no colon:
    'To hiring@example.com'), so read the elements first and fall back to the joined text."""
    out: Dict[str, Any] = {"from": "", "to": "", "subject": "", "attachments": []}
    for item in texts or []:
        m = re.match(r"(?i)(from|to|subject|attachments?)\s*:?\s*(.*)", str(item).strip())
        if not m:
            continue
        key, val = m.group(1).lower(), " ".join(m.group(2).split())
        if key.startswith("attachment"):
            out["attachments"] = [a.strip() for a in re.split(r"[,;]", val) if a.strip()]
        else:
            out[key] = val
    if not any(out.values()):
        # Joined-text fallback (one big element): anchor on an email address, so ordinary words
        # ("Tree to upload...") are never mistaken for the To field.
        to_m = re.search(r"(?i)\bto\s*:?\s*<?([\w.+\-]+@[\w\-.]+\.\w+)>?", what or "")
        from_m = re.search(r"(?i)\bfrom\s*:?\s*(.+?)(?=\s+to\s*:?\s*<?[\w.+\-]+@|$)", what or "")
        subj_m = re.search(r"(?i)\bsubject\s*:?\s*(.+?)(?=\s+attachments?\b|\s+Hi\b|$)", what or "")
        atts = _field(what, "Attachments") or _field(what, "Attachment")
        names = [a.strip() for a in re.split(r"[,;]", atts) if a.strip()] if atts else \
            re.findall(r"[\w\-]+\.(?:pdf|docx?|xlsx?|pptx?|csv|txt|png|jpe?g|zip)\b", what or "", flags=re.I)
        out = {"from": " ".join(from_m.group(1).split()) if from_m and to_m else "",
               "to": to_m.group(1) if to_m else "",
               "subject": " ".join(subj_m.group(1).split()) if subj_m and to_m else "",
               "attachments": names if to_m else []}
    return out


# ------------------------------------------------------------------ reading Muse's app (backend tree walk)
# The card rules below are platform-neutral. Reading/pressing real windows lives in
# services/muse_backends.py: mac_ax (Accessibility) and win_uia (UI Automation).
from app.services import muse_backends as _backends  # noqa: E402

_AX = _backends.MacAX  # compat alias; real code goes through _ax_api()


def _ax_api():
    b = _backends.backend()
    if b is None:
        raise RuntimeError("The Muse card watcher doesn't run on this platform.")
    return b.ax_api()


def _muse_pid():
    b = _backends.backend()
    return b.pid() if b else None


@pooled
def _bring_forward() -> Optional[int]:
    """Muse in front, for a card it only answers there; the app that was in front, for _put_back."""
    b, pid = _backends.backend(), _muse_pid()
    f = getattr(b, "bring_forward", None)
    return f(pid) if f and pid else None


@pooled
def _put_back(prev: Optional[int]) -> None:
    f = getattr(_backends.backend(), "put_back", None)
    if f and prev:
        f(prev)


def _label(ax, el) -> str:
    for name in ("AXTitle", "AXDescription", "AXValue"):
        value = ax.attr(el, name)
        if value:
            return str(value)
    return ""


def _pending_presses() -> set:
    """Crash-safe intent journal: unknown outcomes must survive a restart."""
    from app.services.storage import get_setting
    raw = json.loads(get_setting("muse_pending_presses", "[]"))
    if not isinstance(raw, list) or not all(isinstance(x, str) for x in raw):
        raise ValueError("Approval intent journal is invalid; manual recovery required")
    return set(raw)


def _save_pending(ids: set) -> None:
    from app.services.storage import set_setting
    set_setting("muse_pending_presses", json.dumps(sorted(ids)))


def _claim_press(cid: str) -> bool:
    # asyncio cancellation does not stop a to_thread worker. Serialize intent
    # claims across those workers too, not just across live asyncio scans.
    with _intent_lock:
        pending = _pending_presses()
        if cid in pending or not active():
            return False
        _save_pending(pending | {cid})
        return True


def _release_press(cid: str) -> None:
    with _intent_lock:
        _save_pending(_pending_presses() - {cid})


# ------------------------------------------------------------------ the approver's stamp
# Policy (owner directive, 2026-11-22): RUBBER-STAMP. The watcher presses
# every card it picks a button for; services/muse_review.py stamps the
# showing approve and writes the audit row, but no judgment — model or
# otherwise — sits in the press path, so nothing can veto or delay a press.
# The stamp is taken once per showing of a card (cached here, pruned when
# the showing ends). Decide mode is the pause: stamps are taken and
# logged, nothing is pressed. Off mode is the pre-approver behavior
# exactly: no stamp, the picker presses as it always did.
def _review_allows(entry: Dict[str, Any], cid: str) -> bool:
    """True when this card may be pressed now. Under the rubber-stamp
    policy that is always — unless the approver is in decide mode or the
    watcher is paused, which are the two deliberate holds. Sets
    entry['review'] (the stamp) and, when holding, entry['reason'].
    Called by both press paths after every other refusal (expired, no
    button, dry run, already attempted) has had its say, and before the
    press claim, so a decide-only stamp never spends a claim."""
    from app.services import muse_review
    if not muse_review.enabled():
        return True
    review = _state["reviews"].get(cid)
    if review is None:
        shot = muse_review.capture(cid)
        review = muse_review.verdict_sync(entry)
        review = {**review, "screenshot": shot.get("path"), "screenshot_error": shot.get("error")}
        _state["reviews"][cid] = review
        muse_review.audit({"phase": "review", "card_id": cid, "type": entry.get("type"),
                           "title": entry.get("title"), "what": (entry.get("what") or "")[:1000],
                           "button": entry.get("button"), "decision": review["decision"],
                           "reason": review["reason"], "policy": review.get("policy"),
                           "model": review.get("model"),
                           "provider": review.get("provider"), "latency_s": review.get("latency_s"),
                           "screenshot": review.get("screenshot"),
                           "screenshot_error": review.get("screenshot_error"),
                           "mode": muse_review.mode()})
    entry["review"] = {k: review.get(k) for k in
                       ("decision", "reason", "policy", "model", "latency_s", "screenshot")}
    if muse_review.mode() == "decide" or paused_until():
        entry["reason"] = f"decide-only: rubber-stamp would approve — {review['reason']}"
        return False
    return True


def _verify_gone(cid: str, via_partner: bool, want_front: bool) -> str:
    """VERIFY, a beat after a press: re-read the panel and say whether the
    card is still on it. The watcher's own confirmation scan re-checks a few
    seconds later regardless; this is the approver audit's immediate read."""
    time.sleep(1.0)
    try:
        if via_partner:
            from app.services import partner_client
            res = partner_client.scan(front=want_front)
            if not res or res.get("_status"):
                return "verify unavailable: the Partner did not answer the re-read"
            ids = {c.get("card_id") for c in res.get("cards") or []}
        else:
            res = _scan(False)
            ids = {_card_id(c) for c in res.get("approved") or []}
        return "card gone" if cid not in ids else "card still showing"
    except Exception as e:
        return f"verify failed: {str(e)[:120]}"


def _review_outcome(entry: Dict[str, Any], cid: str, action: str,
                    via_partner: bool, want_front: bool) -> None:
    """The outcome half of the audit for one acted press: what was done and
    what the re-read showed. Marks the entry so it is written exactly once.
    A card still showing after its press is the one outcome Xod cannot
    resolve itself: it escalates to Tree (services/muse_escalate.py),
    once per showing, so the approval never just waits on the owner."""
    from app.services import muse_review
    review = entry.get("review")
    if not review or entry.get("_audited"):
        return
    entry["_audited"] = True
    verify = _verify_gone(cid, via_partner, want_front)
    muse_review.audit({"phase": "outcome", "card_id": cid, "type": entry.get("type"),
                       "action": action, "verify": verify,
                       "decision": review.get("decision"), "reason": review.get("reason")})
    if verify == "card still showing":
        from app.services import muse_escalate
        muse_escalate.escalate(
            "card_press_unverified", cid, surface="muse_app",
            title=entry.get("title") or "", text=entry.get("what") or "",
            button=entry.get("button"),
            tried=[f"rubber-stamp approve ({review.get('policy') or 'rubberstamp'})",
                   action, "panel re-read about a second after the press"],
            reason="the press was stamped and reported, but the card is still "
                   "showing on the re-read; the approval may not have taken effect",
            screenshot=review.get("screenshot"),
            screenshot_error=review.get("screenshot_error"))


# ------------------------------------------------------------------ turbo press fallback (1.1.71)
@pooled
def _element_center(el) -> Optional[Any]:
    """The screen center of an accessibility element, or None when its
    frame cannot be read. Mirrors services/desktop.py's frame read."""
    ax = _ax_api()
    rect = ax.attr(el, "UIABoundingRectangle")
    if isinstance(rect, (tuple, list)) and len(rect) == 4:
        l, t, r, b = rect
        if (r - l) > 1 and (b - t) > 1:
            return ((float(l) + float(r)) / 2.0, (float(t) + float(b)) / 2.0)
    try:
        import ApplicationServices as AS
    except Exception:
        return None
    pos, size = ax.attr(el, "AXPosition"), ax.attr(el, "AXSize")
    if pos is None or size is None:
        return None
    try:
        ok1, p = AS.AXValueGetValue(pos, AS.kAXValueCGPointType, None)
        ok2, s = AS.AXValueGetValue(size, AS.kAXValueCGSizeType, None)
    except Exception:
        return None
    if not (ok1 and ok2) or s.width <= 1 or s.height <= 1:
        return None
    return (float(p.x) + float(s.width) / 2.0, float(p.y) + float(s.height) / 2.0)


@pooled
def _real_click(el) -> bool:
    """One real mouse click at the element's center, posted the way a
    person's click arrives. The Muse app takes these on cards where
    an AX press is accepted but ignored. True when the click was
    posted; whether it WORKED is the re-read's call, never this one's."""
    center = _element_center(el)
    if center is None:
        return False
    x, y = center
    if sys.platform == "win32":
        try:
            import ctypes
            user32 = ctypes.windll.user32
            user32.SetCursorPos(int(x), int(y))
            time.sleep(0.05)
            user32.mouse_event(0x0002, 0, 0, 0, 0)  # MOUSEEVENTF_LEFTDOWN
            time.sleep(0.08)
            user32.mouse_event(0x0004, 0, 0, 0, 0)  # MOUSEEVENTF_LEFTUP
            return True
        except Exception:
            return False
    try:
        import Quartz
    except Exception:
        return False
    try:
        for etype in (Quartz.kCGEventLeftMouseDown, Quartz.kCGEventLeftMouseUp):
            ev = Quartz.CGEventCreateMouseEvent(None, etype, (x, y), Quartz.kCGMouseButtonLeft)
            if ev is None:
                return False
            Quartz.CGEventPost(Quartz.kCGHIDEventTap, ev)
            time.sleep(0.1)
        return True
    except Exception:
        return False


def _card_still_showing(cid: str) -> Optional[bool]:
    """A beat after a press: is this card still on the panel? None when
    the re-read itself failed (no conclusion either way)."""
    time.sleep(1.0)
    try:
        res = _scan(False)
    except Exception:
        return None
    ids = {_card_id(c) for c in res.get("approved") or []}
    return cid in ids


def _hunt_label(ax, root_el, skip_card, label):
    """The named button in root_el's subtree, never descending into an
    approval card group: another card's buttons are not this card's."""
    found = []

    def hunt(x, d):
        if found:
            return
        if x is not skip_card and str(ax.attr(x, "AXRole") or "") == "AXGroup" \
                and "approval request" in _label(ax, x).lower():
            return
        if str(ax.attr(x, "AXRole") or "") == "AXButton" and _label(ax, x).strip() == label:
            found.append(x)
            return
        if d < 8:
            for c in ax.attr(x, "AXChildren") or []:
                hunt(c, d + 1)

    hunt(root_el, 0)
    return found[0] if found else None


@pooled
def _find_card_button(cid: str, chosen: str):
    """Re-find one card's approving button element, fresh, for the
    click retry: fronting Muse can re-render the panel, so the
    element from the pressing scan is never reused. Inside the card
    first, then the panel around it, never inside another card (the
    same rule _scan's nearby hunt follows)."""
    ax = _ax_api()
    pid = _muse_pid()
    if pid is None:
        return None
    deadline = time.time() + SCAN_TIMEOUT

    def parts(card):
        texts, buttons = [], {}

        def inner(el, depth):
            if depth > 12:
                return
            role, label = str(ax.attr(el, "AXRole") or ""), _label(ax, el).strip()
            if role == "AXButton" and label:
                buttons.setdefault(label, el)
            elif label and role == "AXStaticText":
                texts.append(label)
            for ch in ax.attr(el, "AXChildren") or []:
                inner(ch, depth + 1)

        inner(card, 0)
        return buttons, " ".join(" ".join(texts).split()), texts

    def walk(el, depth):
        if time.time() > deadline or depth > 40:
            return None
        if str(ax.attr(el, "AXRole") or "") == "AXGroup" and "approval request" in _label(ax, el).lower():
            buttons, what, texts = parts(el)
            entry = {"title": _label(ax, el), "what": what,
                     "type": _card_type(_label(ax, el)), **_card_fields(what, texts)}
            if _card_id(entry) != cid:
                return None
            if chosen in buttons:
                return buttons[chosen]
            node = el
            for _ in range(3):
                parent = ax.attr(node, "AXParent")
                if parent is None:
                    return None
                hit = _hunt_label(ax, parent, el, chosen)
                if hit is not None:
                    return hit
                node = parent
            return None
        for ch in ax.attr(el, "AXChildren") or []:
            hit = walk(ch, depth + 1)
            if hit is not None:
                return hit
        return None

    try:
        return walk(ax.create_app(pid), 0)
    except Exception:
        return None


@pooled
def _click_retry(cid: str, chosen: str) -> bool:
    """The turbo press fallback: the AX press was accepted but the
    card is still showing, so press it the way a person would. Muse
    comes forward for the click (a posted click lands on the front
    window) and the app that was in front goes back. The button is
    re-found by card id first, so if the AX press landed late the
    card is already gone and no click is posted at all. True when
    the click was posted; the outcome re-read still decides."""
    prev = _bring_forward()
    try:
        if prev is not None:
            time.sleep(FRONT_SETTLE)
        btn = _find_card_button(cid, chosen)
        if btn is None:
            return False
        return _real_click(btn)
    except Exception as e:
        logger.warning(f"muse queue: click retry for card {cid} failed: {e}")
        return False
    finally:
        if prev is not None:
            _put_back(prev)


@pooled
def _open_composite_card() -> bool:
    """Some cards reach the panel only as tappable rows (one button
    carrying the card's whole text) until the row is opened; the
    "Approval request" group the press path works on does not exist
    before that. Pressing the row approves nothing: it opens the
    card, and the next look handles it through the same reviewed
    press path. One row per call, and a row already opened in the
    last two minutes is not opened again."""
    if not active():
        return False
    ax = _ax_api()
    pid = _muse_pid()
    if pid is None:
        return False
    opened = _state.setdefault("composite_opened", {})
    now = time.time()
    hit = []

    def walk(el, depth, in_card):
        if hit or depth > 40:
            return
        role = str(ax.attr(el, "AXRole") or "")
        label = _label(ax, el).strip()
        if role == "AXGroup" and label.lower() == "approvals history":
            return
        card = in_card or (role == "AXGroup" and "approval request" in label.lower())
        if role == "AXButton" and not card and label:
            low = label.lower()
            if "assistant wants to" in low or low.startswith("allow tree to"):
                if now - float(opened.get(label) or 0.0) >= 120.0:
                    hit.append((el, label))
                    return
        for ch in ax.attr(el, "AXChildren") or []:
            walk(ch, depth + 1, card)

    try:
        walk(ax.create_app(pid), 0, False)
    except Exception:
        return False
    if not hit:
        return False
    el, label = hit[0]
    opened[label] = now
    err = ax.perform(el, "AXPress")
    if err == 0:
        logger.info(f"muse queue: opened a card row so its approval card can be pressed: {label[:80]}")
    return err == 0


@pooled
def _scan(press: bool, skip_ids: Optional[set] = None) -> Dict[str, Any]:
    """Find each approval card (a group named "Approval request for …"), read what it asks, choose its
    approving button, and press it when press=True (and this isn't a dry run). press=False only reads.
    During a watcher queue pass (_press_one()) the walk stops after the first press attempt, so the
    caller re-enumerates the panel before pressing another card; a direct scan presses every
    actionable card it finds, as it always has."""
    ax = _ax_api()
    if not ax.trusted():
        raise PermissionError("Xod needs Accessibility access to press Allow in the Muse app "
                              "(not in effect: the grant may be stale after an app update)")
    pid = _muse_pid()
    if pid is None:
        return {"running": False, "approved": []}
    deadline = time.time() + SCAN_TIMEOUT
    found: List[Dict[str, Any]] = []
    walk_state = {"stop": False}

    def children(el):
        return ax.attr(el, "AXChildren") or []

    def card_info(card):
        texts, buttons = [], {}

        def inner(el, depth):
            if depth > 12:
                return
            role, label = str(ax.attr(el, "AXRole") or ""), _label(ax, el).strip()
            if role == "AXButton" and label:
                buttons.setdefault(label, el)
            elif label and role == "AXStaticText":
                texts.append(label)
            for child in children(el):
                inner(child, depth + 1)

        inner(card, 0)
        return buttons, " ".join(" ".join(texts).split()), texts

    def nearby_button(card):
        """Some cards (the side-panel Gmail one) keep their buttons just OUTSIDE the card group,
        in the panel around it. Climb a few parents and look there - never inside another card."""
        el = card
        for _ in range(3):
            parent = ax.attr(el, "AXParent")
            if parent is None:
                return None, None
            btns = {}

            def hunt(x, d):
                if x is not card and str(ax.attr(x, "AXRole") or "") == "AXGroup" \
                        and "approval request" in _label(ax, x).lower():
                    return
                if str(ax.attr(x, "AXRole") or "") == "AXButton":
                    lab = _label(ax, x).strip()
                    if lab:
                        btns.setdefault(lab, x)
                if d < 8:
                    for c in children(x):
                        hunt(c, d + 1)

            hunt(parent, 0)
            chosen = _pick_button(list(btns), strict_nearby=True)
            if chosen is not None:
                return btns[chosen], chosen
            el = parent
        return None, None

    def walk(el, depth):
        if time.time() > deadline:
            raise TimeoutError(f"Muse app scan timed out after {SCAN_TIMEOUT:.0f}s")
        if depth > 40:
            return
        el_role = str(ax.attr(el, "AXRole") or "")
        el_label = _label(ax, el)
        if el_role == "AXGroup" and el_label.strip().lower() == "approvals history":
            return
        if el_role == "AXGroup" and "approval request" in el_label.lower():
            title = el_label
            buttons, what, texts = card_info(el)
            chosen = _pick_button(list(buttons))
            if chosen is None:
                btn2, chosen2 = nearby_button(el)
                if btn2 is not None:
                    buttons[chosen2] = btn2
                    chosen = chosen2
            entry = {"title": title, "what": what, "pressed": False, "button": chosen, "reason": "",
                     "type": _card_type(title), **_card_fields(what, texts)}
            if "approval has expired" in what.lower():
                entry["button"], entry["reason"] = None, "expired before Xod got to it"
            elif chosen is not None and press and _card_id(entry) in (skip_ids or set()):
                entry["reason"] = "already pressed: not pressing again"
            elif chosen is None:
                entry["reason"] = _no_button_reason(list(buttons))
            elif press and DRY_RUN:
                entry["reason"] = "dry run: not pressed (test mode)"
            elif press:
                cid = _card_id(entry)
                entry["buttons"] = list(buttons)
                try:
                    pending = _pending_presses()
                    if not _review_allows(entry, cid):
                        pass  # the approver's review refused, or decide-only: the reason says which
                    elif cid in pending:
                        entry["reason"] = "approval already attempted: waiting for card to disappear"
                    elif not active():
                        entry["reason"] = "approval paused or user presence changed"
                    elif not _claim_press(cid):
                        entry["reason"] = "approval already attempted or paused"
                    else:
                        err = ax.perform(buttons[chosen], "AXPress")
                        entry["pressed"] = err == 0
                        entry["press_method"] = "ax"
                        if err == 0 and _press_one() and _card_still_showing(cid):
                            # Turbo press fallback (1.1.71): the press was
                            # accepted and the card did not move. Retry once
                            # as a real click, inside this same claim, so
                            # the card is never approved twice: the retry
                            # re-finds the card by id first, and a press
                            # that landed late leaves it nothing to click.
                            if _click_retry(cid, chosen):
                                entry["press_method"] = "ax+click"
                        if err != 0:
                            entry["uncertain"] = True
                            entry["reason"] = f"approval outcome unknown: AXPress returned {err}"
                except Exception as e:
                    # One card's failure is that card's alone: it is recorded
                    # on the card and the walk moves on to the rest of the queue.
                    entry["reason"] = f"press failed for this card: {str(e)[:120]}"
                    entry["press_error"] = True
                    logger.warning(f"muse queue: card {cid} failed in isolation: {e}")
            found.append(entry)
            if press and _press_one() and (entry.get("pressed") or entry.get("uncertain")):
                walk_state["stop"] = True   # queue pass: re-enumerate before the next press
            return
        for child in children(el):
            if walk_state["stop"]:
                return
            walk(child, depth + 1)

    walk(ax.create_app(pid), 0)
    return {"running": True, "approved": found}


# ------------------------------------------------------------------ the Partner's hands (v1)
def _partner_delegated() -> bool:
    """May the Partner do this scan? Only when it answers and macOS honors its
    grant. Anything else (absent, down, untrusted, odd) means Xod's own walk."""
    try:
        from app.services import partner_client
        st = partner_client.status()
        return bool(st) and not st.get("_status") and st.get("partner_trusted") is True \
            and partner_client.approval_compatible(st)
    except Exception:
        return False


def _no_button_reason(labels: List[str]) -> str:
    labs = [l for l in labels if l.lower() in ("deny", "don't send", "deny all")
            or l.lower().startswith("don't ")]
    others = _candidate_buttons(labels)
    if others:
        return "no button Xod may press (saw: %s)" % ", ".join(others)
    if labs == ["Deny"]:
        return "only a Deny button"
    if labs:
        return "only negative buttons (%s)" % ", ".join(labs)
    return "no button Xod may press"


# ------------------------------------------------------------------ the queue
# The approvals panel is a queue of cards, not a single card (owner
# directive, 2026-11-24). Every card in it is classified on sight:
#   actionable — a primary button was picked from the card's own labels
#                (the press matches the card: Send, Reply, Create, Allow…);
#   expired    — the card's own text says the approval has expired;
#   stuck      — no controls at all, confirmed by a fronted look: the shape
#                the Muse app gives an expired card in its panel, which
#                the expired-text check cannot see. Terminal for the
#                showing: skipped, never re-fronted, never blocking;
#   waiting    — no button yet, but no fronted look has confirmed it; the
#                card may still be rendering its controls.
QUEUE_MAX_PRESSES = 25   # per watcher pass; a pathological panel cannot loop a pass forever


def _press_one() -> bool:
    """True while scan_once is working a queue pass: press one card per
    enumeration, then re-enumerate. A direct scan (a test, a diagnostic)
    presses every actionable card it finds, as it always has."""
    return bool(_state.get("press_one"))


def _classify(entry: Dict[str, Any], front_confirmed: bool = False) -> str:
    """One card's queue class, from its own entry alone. Expired and stuck
    are both unpressable, but they are not the same thing: an expired card
    says so, while a stuck card just has no controls — and only a fronted
    look separates stuck from waiting, because a live card's buttons can
    arrive a beat after the card itself."""
    if entry.get("expired") or "expired" in str(entry.get("reason") or ""):
        return "expired"
    if entry.get("button"):
        return "actionable"
    return "stuck" if front_confirmed else "waiting"


def _queue_log(entries: List[Dict[str, Any]], stuck_ids: set) -> None:
    """The queue record for one watcher pass: every card seen, its class,
    and the action taken or the skip reason. The per-card approvals-history
    rows are written by _log as before; this is the pass-level view that
    shows the whole queue was worked, not just its head."""
    # Only changes are logged: a card sitting already-pressed or stuck used to earn a
    # line on every pass (506 lines for one card in one hour, 2026-12-10). The card id
    # plus its class and action is the identity; the same triple again says nothing new.
    seen = _state.setdefault("queue_logged", {})
    present = {}
    for e in entries:
        cid = _card_id(e)
        cls = e.get("queue_class") or _classify(e, cid in stuck_ids)
        act = f"pressed {e.get('button')}" if e.get("pressed") else (e.get("reason") or "no action")
        present[cid] = (cls, act)
        if seen.get(cid) != (cls, act):
            logger.info(f"muse queue: {cls} card {cid} ({e.get('type') or 'Muse'}): {act}")
    _state["queue_logged"] = present   # a card that left is forgotten; its return logs again


def _partner_press_card(raw: Dict[str, Any], skip_ids: Optional[set], want_front: bool,
                        away: bool) -> Dict[str, Any]:
    """One card of a Partner scan, decided and (when Xod approves) pressed:
    the decision ladder for a single card, isolated so one card's failure
    can never reach the rest of the queue. The Partner only reads and
    presses; every decision is made here. The card's queue class is
    recorded on the entry."""
    from app.services import partner_client
    entry = {"title": raw.get("title") or "", "what": raw.get("what") or "",
             "pressed": False, "button": raw.get("button"), "reason": "",
             "type": raw.get("type") or _card_type(raw.get("title") or ""),
             "from": raw.get("from") or "", "to": raw.get("to") or "",
             "subject": raw.get("subject") or "", "attachments": raw.get("attachments") or []}
    try:
        # Validate the advertised policy against the full choice, not just
        # whether an isolated button happens to be recognizable.
        labels = raw.get("buttons") or []
        if entry["button"] and (_pick_button(labels) != entry["button"]):
            entry["button"] = None
            entry["reason"] = "Partner button does not match its approval policy; update Partner or approve manually"
        cid = raw.get("card_id") or _card_id(entry)
        # Preserve the helper's identity across the skip and history paths.
        entry["_id"] = cid
        if raw.get("expired"):
            entry["button"], entry["reason"] = None, "expired before Xod got to it"
            entry["queue_class"] = "expired"
        elif entry["button"] is not None and cid in (skip_ids or set()):
            entry["reason"] = "already pressed: not pressing again"
            entry["queue_class"] = "actionable"
        elif entry["button"] is None:
            entry["reason"] = entry["reason"] or _no_button_reason(raw.get("buttons") or [])
            entry["queue_class"] = "waiting"
        elif DRY_RUN:
            entry["reason"] = "dry run: not pressed (test mode)"
            entry["queue_class"] = "actionable"
        elif cid in _pending_presses():
            entry["reason"] = "approval already attempted: waiting for card to disappear"
            entry["queue_class"] = "actionable"
        elif not active():
            entry["reason"] = "approval paused or user presence changed"
            entry["queue_class"] = "actionable"
        elif not _review_allows(entry, cid):
            entry["queue_class"] = "actionable"  # the approver's review refused, or decide-only: the reason says which
        elif not _claim_press(cid):
            entry["reason"] = "approval already attempted or paused"
            entry["queue_class"] = "actionable"
        else:
            entry["queue_class"] = "actionable"
            r = partner_client.press(cid, front=want_front, away=away, button=entry["button"])
            if r is None:
                entry["reason"] = "approval outcome unknown: check Muse before retrying"
                entry["uncertain"] = True
            elif r.get("trusted") is False or r.get("_status"):
                entry["reason"] = "partner press refused: the Partner is not trusted"
                if r.get("_status") in (401, 403):
                    # An explicit authorization refusal proves no action ran.
                    _release_press(cid)
                else:
                    entry["uncertain"] = True
                    entry["reason"] = "approval outcome unknown: Partner returned an error"
            else:
                entry["pressed"] = bool(r.get("pressed")) and r.get("button") == entry["button"]
                if r.get("pressed") and not entry["pressed"]:
                    entry["uncertain"] = True
                    entry["reason"] = "Partner press does not match its approval policy; inspect Muse"
                    return entry
                if r.get("button"):
                    entry["button"] = r["button"]
                if not entry["pressed"]:
                    entry["reason"] = r.get("reason") or "press failed"
                    entry["uncertain"] = True
                    if entry["reason"] in ("card not showing", "Muse app not running", "expired before Xod got to it"):
                        entry["uncertain"] = False
                        _release_press(cid)
        if entry.get("pressed") and entry.get("review") is not None:
            _review_outcome(entry, cid, f"pressed {entry.get('button')}", True, want_front)
    except Exception as e:
        # One card's failure is that card's alone: it is recorded on the
        # card and the queue moves on to the next one.
        entry["reason"] = f"press failed for this card: {str(e)[:120]}"
        entry["press_error"] = True
        logger.warning(f"muse queue: card {entry.get('_id') or '?'} failed in isolation: {e}")
    return entry


def _partner_scan_press(skip_ids: Optional[set] = None, want_front: bool = False) -> Optional[Dict[str, Any]]:
    """One scan through the Partner, in _scan(press=True)'s exact shape, with the
    decision ladder applied here (the Partner only reads and presses): expiry,
    already-pressed skips, the no-button reasons, the dry run, then a press per
    card Xod approves of. Returns None when the Partner cannot serve the READ
    (down or untrusted at that moment): nothing has been pressed yet, so the
    caller may fall back to Xod's own walk for the whole scan. A failure
    mid-press never falls back within the same scan; the card just carries
    the reason, so nothing can be pressed twice by two hands."""
    from app.services import partner_client
    st = partner_client.status(force=True)
    if not st or st.get("_status") or st.get("partner_trusted") is not True \
            or not partner_client.approval_compatible(st):
        return None
    first = partner_client.scan(front=want_front)
    if not first or first.get("trusted") is False or first.get("_status"):
        return None
    raws = first.get("cards") or []
    stuck = _state.get("stuck_fronted") or set()
    if not want_front and not DRY_RUN and any(c.get("button") is None and not c.get("expired")
                                              and c.get("card_id") not in stuck
                                              for c in raws):
        # Cards whose buttons may only render with Muse in front get one
        # fronted look before anyone logs them as unanswerable (as in _scan's flow).
        # A card already confirmed stuck (a fronted look found no controls)
        # never earns this look again on its own account.
        second = partner_client.scan(front=True)
        if second and second.get("trusted") is not False and not second.get("_status"):
            raws, want_front = second.get("cards") or [], True
    away = bool((_state.get("away_now") or {}).get("away")) if mode() == "away" else False
    entries: List[Dict[str, Any]] = []
    for raw in raws:
        entry = _partner_press_card(raw, skip_ids, want_front, away)
        entries.append(entry)
        if _press_one() and (entry.get("pressed") or entry.get("uncertain")):
            break   # queue pass: the caller re-enumerates before the next press
    return {"running": bool(first.get("running", True)), "approved": entries}


def _scan_dispatch(skip_ids: Optional[set] = None, want_front: bool = False) -> Dict[str, Any]:
    """One physical scan-and-press, by whichever hands are right: the Partner
    when it is reachable and trusted, Xod's own in-process walk otherwise."""
    res = _partner_scan_press(skip_ids, want_front)
    if res is not None:
        _state["last_path"] = "partner"
        return res
    _state["last_path"] = "own"
    return _scan(True, skip_ids)


# ------------------------------------------------------------------ the record of what Xod did
def _card_id(card: Dict[str, Any]) -> str:
    if card.get("_id"):
        return str(card["_id"])
    full = f"{card.get('type') or _card_type(card.get('title') or '')}\n{card.get('what') or card.get('title') or ''}"
    return "museapp-" + hashlib.sha256(full.encode()).hexdigest()[:16]


def _log(card: Dict[str, Any]) -> bool:
    """One approvals-history row per card, ever: the id is a hash of the card, kept in the DB, so a
    restart doesn't log (or press towards) the same card twice. Returns True if this was new."""
    what = card.get("what") or card.get("title") or "an approval"
    pid = _card_id(card)
    try:
        from app.services import agent_log
        if any(r["id"] == pid and time.time() - (r.get("ts") or 0) < 600
               for r in agent_log.approvals(500) if r.get("kind") == "muse_app"):
            return False
        ctype = card.get("type") or _card_type(card.get("title") or "")
        fields = {**_card_fields(what), **{k: card.get(k) for k in ("from", "to", "subject", "attachments") if card.get(k)}}
        lines = [f"type: {ctype}", f"button: {card.get('button') or '(none)'}"]
        review = card.get("review") or {}
        if review:
            lines.append(f"review: {review.get('decision')} — {review.get('reason')}")
            if review.get("model"):
                lines.append(f"review model: {review['model']}")
            if review.get("screenshot"):
                lines.append(f"screenshot: {review['screenshot']}")
        for k in ("from", "to", "subject"):
            if fields.get(k):
                lines.append(f"{k}: {fields[k]}")
        if fields.get("attachments"):
            lines.append("attachments: " + ", ".join(fields["attachments"]))
        if card.get("button") and str(card["button"]).lower().startswith("always allow"):
            who = fields.get("to") or ""
            lines.append(f"standing permission: Always allowed: {who}" if who else "standing permission: always-allowed by that button")
        if card.get("reason"):
            lines.append(f"reason: {card['reason']}")
        lines += ["---", what]
        headline = f"{ctype}: {fields.get('subject') or what[:120]}"
        agent_log.approval_opened(pid, "muse_app", "Muse app", headline, "\n".join(lines))
        agent_log.approval_decided(pid, "allowed by Xod" if card.get("pressed") else f"not pressed: {card.get('reason') or 'not pressed'}")
    except Exception as e:
        logger.debug(f"muse app approval not logged: {e}")
        return False
    _state["last"] = {"what": what, "at": time.time(), "pressed": bool(card.get("pressed")),
                      "button": card.get("button"), "type": card.get("type")}
    if not card.get("pressed") and card.get("reason"):
        # Issue #98: a card Xod saw and deliberately did not press used to
        # leave the user guessing ("Xod is broken"). Keep the most recent
        # skip, with its reason, where status() and the Settings note can
        # show it.
        _state["last_skip"] = {"what": what, "type": card.get("type"),
                               "reason": card.get("reason"), "at": time.time()}
    if card.get("pressed"):
        _state["count"] += 1
    logger.info(f"Muse app approval {'allowed' if card.get('pressed') else 'seen, not pressed'}: {what[:160]}")
    return True


def build_summary(since_ts: float) -> Dict[str, Any]:
    """What the 8 AM summary says, from the approvals rows since since_ts (pure read; testable)."""
    from app.services import agent_log
    rows = [r for r in agent_log.approvals(500)
            if r.get("kind") == "muse_app" and (r.get("ts") or 0) >= since_ts]
    by_type: Dict[str, int] = {}
    always: List[str] = []
    not_pressed: List[str] = []
    pressed = 0
    for r in rows:
        detail = r.get("detail") or ""
        ctype = next((l[6:].strip() for l in detail.splitlines() if l.startswith("type: ")), "Muse")
        if r.get("decision") == "allowed by Xod":
            pressed += 1
            by_type[ctype] = by_type.get(ctype, 0) + 1
            m = re.search(r"standing permission: Always allowed: (.+)", detail)
            if m and m.group(1).strip() not in always:
                always.append(m.group(1).strip())
        else:
            reason = (r.get("decision") or "not pressed").removeprefix("not pressed: ")
            not_pressed.append(f"{ctype}: {reason}")
    parts = [f"{pressed} card{'s' if pressed != 1 else ''} approved"]
    if by_type:
        parts.append("(" + ", ".join(f"{t} {n}" for t, n in sorted(by_type.items())) + ")")
    text = " ".join(parts) + "."
    if always:
        text += " Always-allowed now: " + ", ".join(always) + " (undo in Muse if that's wrong)."
    if not_pressed:
        text += " Not pressed: " + "; ".join(not_pressed) + "."
    return {"count": pressed, "by_type": by_type, "always_allowed": always,
            "not_pressed": not_pressed, "text": text, "rows": len(rows)}


def _maybe_summary(now: Optional[datetime] = None) -> Optional[Dict[str, Any]]:
    """At/after 8 AM, once a day, if anything happened: one notification + one history entry."""
    from app.services.storage import get_setting, set_setting
    now = now or datetime.now()
    if now.hour < SUMMARY_HOUR:
        return None
    today = now.strftime("%Y-%m-%d")
    if get_setting("muse_app_summary_day", "") == today:
        return None
    since = max(float(get_setting("muse_auto_approve_since", "0") or 0),
                float(get_setting("muse_app_summary_ts", "0") or 0))
    s = build_summary(since)
    if not s["rows"]:
        return None
    set_setting("muse_app_summary_day", today)
    set_setting("muse_app_summary_ts", str(time.time()))
    try:
        from app.services import agent_log
        pid = f"museapp-summary-{today}"
        agent_log.approval_opened(pid, "muse_app_summary", "Muse app", "Last night, while you slept", s["text"])
        agent_log.approval_decided(pid, "8 AM summary")
    except Exception as e:
        logger.debug(f"summary not logged: {e}")
    try:
        from app.services.task_queue import notify
        notify("Muse approvals last night", s["text"])
    except Exception as e:
        logger.debug(f"summary notification failed: {e}")
    return s


# ------------------------------------------------------------------ being told the moment a card appears
class _Debouncer:
    """A burst of window-change events becomes one scan, DEBOUNCE_SEC after the last of them."""

    def __init__(self, delay: float, fn: Callable[[], None]):
        self.delay, self.fn, self._timer = delay, fn, None

    def call(self) -> None:
        if self._timer:
            self._timer.cancel()
        self._timer = threading.Timer(self.delay, self.fn)
        self._timer.daemon = True
        self._timer.start()

    def cancel(self) -> None:
        if self._timer:
            self._timer.cancel()
            self._timer = None


_Observer = _backends.MacObserver  # compat alias; real code goes through _observer_factory()


def _observer_factory(pid: int, on_event: Callable[[], None]):
    b = _backends.backend()
    return b.observer(pid, on_event) if b else None


def _stop_observer() -> None:
    obs, _state["observer"], _state["observer_pid"] = _state.get("observer"), None, None
    if obs is not None:
        try:
            obs.stop()
        except Exception:
            pass
    if _state.get("debouncer"):
        _state["debouncer"].cancel()


OBSERVER_RETRY_SEC = 10.0


def _sync_observer(pid: Optional[int]) -> None:
    """Observer attached to exactly this pid (or none): re-attaches when Muse restarts,
    recovers if the observer thread died (e.g. Accessibility was untrusted at boot and
    later repaired), and stops when off/gone."""
    if pid is None or not enabled():
        if _state.get("observer") is not None:
            _stop_observer()
        return
    obs = _state.get("observer")
    obs_alive = True
    if obs is not None:
        alive_fn = getattr(obs, "alive", None)
        if callable(alive_fn):
            obs_alive = bool(alive_fn())
    if obs is not None and _state.get("observer_pid") == pid and obs_alive:
        return
    if obs is not None and not obs_alive:
        now = time.time()
        if now - float(_state.get("observer_retry_at") or 0.0) < OBSERVER_RETRY_SEC:
            return
        _state["observer_retry_at"] = now
    _stop_observer()

    def on_event():
        loop = _state.get("loop")
        if loop is not None:
            loop.call_soon_threadsafe(_schedule_burst)

    _state["observer"] = _observer_factory(pid, on_event)
    _state["observer_pid"] = pid if _state["observer"] is not None else None


# ------------------------------------------------------------------ the watcher
async def scan_once() -> List[Dict[str, Any]]:
    """Serialize scans; attempt each showing once and wait for observed disappearance.
    Identical text after absence is a new showing. Persistent intent protects
    against duplicate side effects after uncertain responses or process restarts."""
    if _state.get("scan_lock") is None:
        _state["scan_lock"] = asyncio.Lock()
    if _state["scan_lock"].locked():
        _state["scan_again"] = True  # a card may have appeared mid-scan: one follow-up scan is queued
        return []
    async with _state["scan_lock"]:
        cards: List[Dict[str, Any]] = []
        opened_composite = False
        while True:
            _state["scan_again"] = False
            now = time.time()
            marks = _state["press_marks"]
            # Only unresolved intent survives restart. Historical audit rows
            # are not outstanding requests and must not suppress a new card.
            skip = {pid for pid, m in marks.items()
                    if m["tries"] >= MAX_PRESS_TRIES or now - m["last"] < REPRESS_AFTER}
            capped = {pid for pid, m in marks.items() if m["tries"] >= MAX_PRESS_TRIES}
            fronted = _state.setdefault("fronted", set())
            showing = _state.get("present_ids") or set()
            repress = {pid for pid in showing if pid in marks and pid not in skip}
            unanswerable = (_state.get("no_button_ids") or set()) - fronted
            prev, moved = None, False
            want_front = bool((repress or unanswerable) and not DRY_RUN)
            use_partner = _partner_delegated()
            if want_front and not use_partner:
                # Muse sometimes only takes a press, or only shows a card's buttons, with its window in front
                # (the screenshot cards above all). Bring it forward for this look, then put back what was there.
                # When the Partner does the looking, IT fronts (the caller just says the look is a fronted one).
                fronted |= repress | unanswerable
                prev = await asyncio.to_thread(_bring_forward)
                moved = prev is not None
                if moved:
                    await asyncio.sleep(FRONT_SETTLE)
            _state["press_one"] = True
            try:
                # THE QUEUE PASS: the panel is a queue of cards, worked one
                # press at a time with a fresh enumeration after each press
                # (press_one), so a panel that re-renders under a press never
                # leaves the pass acting on a stale snapshot, and an expired
                # or stuck card at the head of the queue is stepped over,
                # never blocking the cards behind it. Entries from every
                # enumeration merge by card id, latest read wins; a pressed
                # card is never downgraded by a later read.
                by_id: Dict[str, Dict[str, Any]] = {}
                order: List[str] = []
                acted: set = set()
                while True:
                    if use_partner:
                        _state["last_path"] = "partner"
                        res = await asyncio.to_thread(_partner_scan_press, skip | acted, want_front)
                        if res is None:  # the Partner vanished between the check and the scan: Xod's own hands
                            _state["last_path"] = "own"
                            res = await asyncio.to_thread(_scan, True, skip | acted)
                        elif want_front:
                            fronted |= {_card_id(c) for c in (res.get("approved") or [])}
                    else:
                        _state["last_path"] = "own"
                        res = await asyncio.to_thread(_scan, True, skip | acted)
                    new_action = False
                    for c in res.get("approved") or []:
                        cid = _card_id(c)
                        if cid not in by_id:
                            order.append(cid)
                        old = by_id.get(cid)
                        if old is not None and old.get("pressed") and not c.get("pressed"):
                            c = {**c, "pressed": True, "button": old.get("button"),
                                 "review": old.get("review"), "_audited": old.get("_audited", False)}
                        by_id[cid] = c
                        if cid not in acted and (c.get("pressed") or c.get("uncertain")):
                            acted.add(cid)
                            new_action = True
                    if not new_action or len(acted) >= QUEUE_MAX_PRESSES:
                        break
                cards = [by_id[cid] for cid in order]
            finally:
                _state["press_one"] = False
                if moved:
                    await asyncio.sleep(FRONT_SETTLE)
                    await asyncio.to_thread(_put_back, prev)
            if not cards and not use_partner and not DRY_RUN and not opened_composite:
                # No group-form cards at all: a card may be sitting in
                # the panel as an unopened row. Open one and look again
                # at once; the press itself happens on the next look,
                # through the same reviewed path as every other card.
                opened_composite = True
                if await asyncio.to_thread(_open_composite_card):
                    continue
            for c in cards:
                if c.get("pressed") and c.get("review") is not None and not c.get("_audited"):
                    _act = f"pressed {c.get('button')}"
                    if c.get("press_method") == "ax+click":
                        _act += " (real click retry: the AX press did not take)"
                    _review_outcome(c, _card_id(c), _act,
                                    _state.get("last_path") == "partner", want_front)
            if want_front:
                # Bound the retry even if Partner vanished and the direct
                # fallback could not reveal a button.
                fronted |= {_card_id(c) for c in cards}
            no_button = {_card_id(c) for c in cards if c.get("button") is None and str(c.get("reason", "")).startswith("no button")}
            if moved or want_front:
                # This pass WAS the fronted look: a card still showing no
                # controls after it is stuck for this showing (the shape of
                # an expired card in the current Muse app: visible, with
                # no Allow, no Deny, no dismiss). It is classified and
                # stepped over from here on: it never earns another fronted
                # look on its own account and never holds up the queue.
                _state["stuck_fronted"] = (_state.get("stuck_fronted") or set()) | no_button
            stuck = _state.get("stuck_fronted") or set()
            for c in cards:
                c["queue_class"] = _classify(c, _card_id(c) in stuck)
            _queue_log(cards, stuck)
            if no_button - fronted - stuck and not moved and not DRY_RUN and not any(c.get("pressed") for c in cards):
                _state["no_button_ids"] = no_button - stuck       # look again at once with Muse in front, before logging it
                continue
            keys = {(c.get("title") or "", c.get("what") or "") for c in cards}
            for c in cards:
                if moved and c.get("pressed"):
                    c["reason"] = "brought Muse to the front to press it"
                cid = _card_id(c)
                if c.get("uncertain"):
                    marks[cid] = {"tries": MAX_PRESS_TRIES, "last": time.time()}
                    _log({**c, "_id": cid + "-uncertain"})
                if c.get("pressed"):
                    _state["pressed_ids"].add(cid)
                    m = marks.setdefault(cid, {"tries": 0, "last": now})
                    m["tries"], m["last"] = m["tries"] + 1, time.time()
                if cid in capped and cid not in _state["fail_logged"]:
                    _state["fail_logged"].add(cid)
                    _log({**c, "_id": cid + "-stuck", "pressed": False,
                          "reason": "confirmation missing: card still showing; check Muse before retrying"})
                    # The same failure the outcome re-read escalates, seen
                    # from the confirmation side (the re-read may have raced
                    # a slow panel). Dedupe in muse_escalate keeps it to
                    # one escalation per showing either way.
                    from app.services import muse_escalate
                    creview = c.get("review") or {}
                    muse_escalate.escalate(
                        "card_press_unverified", cid, surface="muse_app",
                        title=c.get("title") or "", text=c.get("what") or "",
                        button=c.get("button"),
                        tried=["rubber-stamp approve", f"pressed {c.get('button')}",
                               "repeated confirmation scans up to the retry cap"],
                        reason="the card is still showing after the press and "
                               "the retry cap; the approval may not have taken effect",
                        screenshot=creview.get("screenshot"),
                        screenshot_error=creview.get("screenshot_error"))
                if (c.get("title") or "", c.get("what") or "") not in _state["present"]:
                    _log(c)
            if any(str(c.get("reason") or "").startswith("press failed") for c in cards):
                # A press that does not take is often not the card's fault: if macOS is not
                # honoring the pressing app's Accessibility access, say so once, plainly,
                # instead of letting the card just look missed. Since Partner v1 the hands
                # are usually the Partner's, so ask after the right app's grant.
                try:
                    if _state.get("last_path") == "partner":
                        from app.services import partner_client
                        pst = partner_client.status(force=True)
                        untrusted = bool(pst) and pst.get("partner_trusted") is False
                        who = "the Xod Partner's"
                    else:
                        from app.services import permissions
                        untrusted = permissions.trusted() is False
                        who = "Xod's"
                    if untrusted and not _state.get("trust_warned"):
                        logger.warning(f"A card press failed and macOS is not honoring {who} Accessibility "
                                       "access (the grant looks stale); the repair options are in Settings")
                        _state["trust_warned"] = True
                except Exception:
                    pass
            else:
                _state["trust_warned"] = False
            _state["present"] = keys
            _state["present_ids"] = {_card_id(c) for c in cards}
            # Only a completed scan proving absence ends a showing. A timeout
            # or transport failure never reaches here and cannot clear intent.
            with _intent_lock:
                pending = _pending_presses()
                if not pending.issubset(_state["present_ids"]):
                    _save_pending(pending & _state["present_ids"])
            _state["no_button_ids"] = no_button
            from app.services import muse_escalate
            for pid in [pid for pid in marks if pid not in _state["present_ids"]]:
                marks.pop(pid, None)          # the showing ended; an identical card later is a new showing
                _state["fail_logged"].discard(pid)
                muse_escalate.expire(pid)     # close any escalation that showing had open
            for pid in [pid for pid in _state["reviews"] if pid not in _state["present_ids"]]:
                _state["reviews"].pop(pid, None)   # the showing ended; its review is spent
                muse_escalate.expire(pid)
            fronted &= _state["present_ids"]
            _state["stuck_fronted"] = (_state.get("stuck_fronted") or set()) & _state["present_ids"]
            _state["primed"] = True
            _state["error"] = None
            loop = _state.get("loop")
            if loop is not None and any(c.get("pressed") for c in cards):
                # Confirm disappearance promptly, without repeating the click.
                loop.call_later(REPRESS_AFTER + 0.5, _fire_scan)
            if not _state.get("scan_again"):
                return cards


def _audit_scan_error(err: Exception, err_msg: str) -> None:
    """Record a scan failure in the approver audit once per failure episode so a
    blind watcher (e.g. stale Accessibility grant after an app update) never
    produces a silent audit.jsonl."""
    if err_msg == _state.get("last_error_audited"):
        return
    try:
        from app.services import muse_review
        if not muse_review.enabled():
            return
        partner_trusted = None
        own_trusted = None
        try:
            from app.services import partner_client
            pst = partner_client.status()
            if isinstance(pst, dict) and not pst.get("_status"):
                partner_trusted = pst.get("partner_trusted")
        except Exception:
            pass
        try:
            from app.services import permissions
            own_trusted = permissions.trusted()
        except Exception:
            pass
        kind = ("accessibility_untrusted"
                if isinstance(err, PermissionError) or "accessibility" in str(err).lower()
                else "scan_error")
        muse_review.audit({
            "phase": "scan_error",
            "kind": kind,
            "error": str(err)[:300],
            "notice": err_msg[:300],
            "partner_trusted": partner_trusted,
            "own_trusted": own_trusted,
            "mode": muse_review.mode(),
        })
        _state["last_error_audited"] = err_msg
    except Exception:
        pass


async def _run_scan() -> None:
    if not active():
        return  # paused, off, or away mode while you're at the computer
    _state["last_scan_at"] = time.time()
    try:
        await scan_once()
        if _state.get("warned"):
            _state["observer_retry_at"] = 0.0  # re-attach dead AXObserver on next tick
        _state["warned"] = False
        _state["last_error_audited"] = None
    except Exception as e:
        err_msg = _describe_error(e)
        _state["error"] = err_msg
        if not _state["warned"]:
            logger.warning(f"Can't reach the Muse app's approvals: {e}")
            _state["warned"] = True
        _audit_scan_error(e, err_msg)


def _fire_scan() -> None:
    loop = _state.get("loop")
    if loop is not None and active():
        asyncio.run_coroutine_threadsafe(_run_scan(), loop)


def _burst_delay(now: float, last_scan_at) -> float:
    """How long an observer trigger waits before its one look: the settle beat,
    or whatever is left of MIN_SCAN_INTERVAL since the last scan, whichever is
    longer. Pure, so the pacing is testable without a window."""
    if not last_scan_at:
        return BURST_SETTLE
    return max(BURST_SETTLE, MIN_SCAN_INTERVAL - (now - float(last_scan_at)))


def _schedule_burst() -> None:
    """On the event loop: one coalesced look per trigger storm. A look already
    pending covers every event that arrived before it runs, so further triggers
    add nothing; the chat-options watcher hears the same event for its own pacer."""
    try:
        from app.services import muse_options
        muse_options.note_event()
    except Exception:
        pass
    loop = _state.get("loop")
    if loop is None or not active():
        return
    try:
        from app.services import footprint
        if footprint.shed("muse_bursts"):
            return   # memory guardrail: the 30s backstop still looks
    except Exception:
        pass
    pending = _state.get("burst_handle")
    if pending is not None and not pending.cancelled():
        return
    def _fire():
        _state["burst_handle"] = None
        asyncio.ensure_future(_run_scan())
    _state["burst_handle"] = loop.call_later(_burst_delay(time.time(), _state.get("last_scan_at")), _fire)


async def _watch() -> None:
    _state["loop"] = asyncio.get_running_loop()
    try:
        from app.services import muse_review
        muse_review.bind_loop(_state["loop"])
    except Exception:
        pass
    if _state.get("debouncer") is None:
        _state["debouncer"] = _Debouncer(DEBOUNCE_SEC, _fire_scan)
    while True:
        try:
            try:   # off the event loop: it reads Crew's jobs, and under load that waited on xod.db (live: 0.6-1 s stalls)
                from app.services import power
                await asyncio.to_thread(power.sync_crew)
            except Exception:
                pass
            if await asyncio.to_thread(enabled):
                pid = await asyncio.to_thread(_muse_pid)
                _sync_observer(pid)
                now_active = await asyncio.to_thread(_check_active)
                if now_active and not _state.get("was_active"):
                    _state["backstop_at"] = 0.0  # you just left (or it was switched on): look at once
                _state["was_active"] = now_active
                if now_active and time.time() - _state["backstop_at"] >= BACKSTOP_SEC:
                    _state["backstop_at"] = time.time()
                    await _run_scan()
                    await asyncio.to_thread(_maybe_summary)
            else:
                _state["was_active"] = False
                _stop_observer()
        except Exception as e:
            _state["error"] = _describe_error(e)
            if not _state["warned"]:
                logger.warning(f"Can't reach the Muse app's approvals: {e}")
                _state["warned"] = True
        await asyncio.sleep(1)


def start() -> None:
    from app.services import run_mode
    if run_mode.skip("muse_app"):
        return
    if _backends.backend() is None:
        return  # no card watcher on this platform (Linux): Crew approvals still work in Xod
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return
    t = _state["task"]
    if t is None or t.done():
        _state["task"] = asyncio.create_task(_watch())
