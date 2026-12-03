#!/usr/bin/env python3
"""The Partner's read of Grok Bot's approval cards (2026-12-02).

Xod's Muse presser presses buttons in other apps on the owner's behalf;
the Grok Bot app (bundle id com.anysphere.sand) is where Bible, the
Main Bot, presents its cards: X quote posts (button Post), X replies
(Reply), a Mail card (Send) — each with Discard as the deny twin,
arriving in carousels ("Next" button, slider) in batches.

This module is partner_ax.py's walk pointed at that app, under the
Grok Bot rules, frozen beside partner_ax.py's Muse rules. It only
READS and PRESSES: every decision (the privacy gate, the thread
reply cap, the daily counter, the approver stamp, the press claim)
lives in Xod's app/services/grokbot_app.py, which mirrors these
rules for its own walk. A build carrying this module advertises
grokbot_surface in its status; older Partners never do, and Xod
serves the window itself.

Card signature: the smallest container holding BOTH a Discard
button and an approve button (Post / Reply / Send). The picker
strips the deny and navigation labels BEFORE picking (through
partner_ax.pick_button) and accepts only Post / Reply / Send —
Discard can never come back as an approve, not even as a lone
button (the failure mode the Muse picker's single-candidate
fallback would allow here).
"""
from __future__ import annotations

import hashlib
import re
import subprocess
import time
from typing import Any, Callable, Dict, List, Optional

from partner_ax import _activate, _frontmost_pid, _label, pick_button

BUNDLE_ID = "com.anysphere.sand"
APP_NAME = "Grok Bot"
FRONT_SETTLE = 0.6   # partner_ax's fronting settle, same order

APPROVE_VERBS = ("post", "reply", "send")
DENY_LABELS = {"discard", "cancel", "close", "dismiss", "don't allow",
               "do not allow", "deny", "reject", "block", "report",
               "not now", "skip", "later", "delete", "remove", "decline",
               "no", "stop", "back"}
NAV_LABELS = {"next", "previous", "open on x", "copy draft",
              "copy", "show details", "details", "view", "expand",
              "see more"}
_HEADER_LABELS = {"post", "quote post", "reply", "mail", "email", "send",
                  "verified", "following", "follow"}
_AGE_RE = re.compile(r"^\d+\s*(s|m|h|d|w)$")
_HANDLE_RE = re.compile(r"@[A-Za-z0-9_]+")
_LINK_RE = re.compile(r"^https?://\S+$")
_FLIP_RE = re.compile(r"^(posted|replied to)\b", re.IGNORECASE)
_BATCH_RE = re.compile(r"you'?ll be at\s+(\d+)\s+for the day", re.IGNORECASE)


def _children(ax: Any, el: Any):
    return ax.attr(el, "AXChildren") or []


def _subtree(ax: Any, el: Any, depth: int = 0,
             out: Optional[List] = None) -> List:
    out = [] if out is None else out
    out.append(el)
    if depth > 14:
        return out
    for c in _children(ax, el):
        _subtree(ax, c, depth + 1, out)
    return out


def _parts(ax: Any, node: Any):
    """(texts, buttons-by-label) inside one container — partner_ax's
    card_info shape."""
    texts, buttons = [], {}
    for el in _subtree(ax, node):
        role, label = str(ax.attr(el, "AXRole") or ""), _label(ax, el).strip()
        if role == "AXButton" and label:
            buttons.setdefault(label, el)
        elif label and role == "AXStaticText":
            texts.append(label)
    return texts, buttons


def _is_card(buttons: Dict[str, Any]) -> bool:
    lows = [str(l).strip().casefold() for l in buttons]
    if "discard" not in lows:
        return False
    return any(l == v or l.startswith(v + " ") for l in lows
               for v in APPROVE_VERBS)


def _pick_grokbot_button(labels: List[str]) -> Optional[str]:
    """The button this walk would press for a Grok Bot card: deny and
    navigation labels removed first, then partner_ax.pick_button's
    verb order, and the answer is accepted only when it is Post /
    Reply / Send. A card whose only button is Discard gets None —
    it is never, ever pressed."""
    kept = []
    for label in labels:
        low = str(label).strip().casefold()
        if low in DENY_LABELS or low in NAV_LABELS:
            continue
        if low.startswith(("discard", "don't allow", "do not allow")):
            continue
        kept.append(label)
    picked = pick_button(kept)
    if picked is None:
        return None
    low = str(picked).strip().casefold()
    if any(low == v or low.startswith(v + " ") for v in APPROVE_VERBS):
        return picked
    return None


def _card_id(kind: str, context: str, text: str, source_url: str) -> str:
    """Must match app/services/grokbot_app.py._card_id exactly: the
    same card read by either hand carries the same id."""
    full = "\n".join([kind, context, text, source_url])
    return "grokbot-" + hashlib.sha256(full.encode()).hexdigest()[:16]


def _extract(texts: List[str], buttons: Dict[str, Any]) -> Dict[str, Any]:
    """One card's context, the frozen port of
    app/services/grokbot_app.py._extract. Kind strings are the gate
    module's, verbatim ("quote_post", not "quote")."""
    pick = _pick_grokbot_button(list(buttons))
    context = next((t for t in texts
                    if t.endswith(":") and t.startswith("Reply to")), "")
    replying_at = next((i for i, t in enumerate(texts)
                        if t.startswith("Replying to")), None)
    handle, author = "", ""
    for i, t in enumerate(texts):
        if re.fullmatch(r"@[A-Za-z0-9_]+", t):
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
        kind = "reply"
    elif pick is not None and pick.casefold().startswith("post") and link:
        kind = "quote_post"
    elif pick is not None and pick.casefold().startswith("post"):
        kind = "post"
    elif context:
        kind = "reply"
    else:
        kind = "post"

    def droppable(t: str) -> bool:
        return (t == context or t == link or t == handle or t == author
                or t.casefold() in _HEADER_LABELS or _AGE_RE.match(t)
                or t.startswith("Replying to"))

    if kind == "email":
        joined = " ".join(texts)
        mail = {}
        for key, pat in (("from", r"\bFrom\s+(\S+@\S+)"),
                         ("to", r"\bTo\s+(\S+@\S+)")):
            m = re.search(pat, joined, re.IGNORECASE)
            mail[key] = (m.group(1).strip() if m else "")
        body_pool = [t for t in texts if not droppable(t)
                     and not t.casefold().startswith(("from", "to", "cc", "bcc"))]
        body = max(body_pool, key=len) if body_pool else ""
        mail["subject"] = next((t for t in body_pool if t != body), "")
        mail["body"] = body
        return {"kind": kind, "context_label": context, "pick": pick,
                "email": mail, "text": body, "source": None}
    if replying_at is not None:
        proposed = " ".join(texts[replying_at + 1:])
        source_pool = [t for t in texts[:replying_at] if not droppable(t)]
    else:
        pool = [t for t in texts if not droppable(t)]
        proposed = max(pool, key=len) if pool else ""
        source_pool = []
    source_text = max(source_pool, key=len) if source_pool else ""
    source = None
    if handle or source_text or link:
        source = {"author": author, "handle": handle, "text": source_text,
                  "url": link, "verified": False, "age": ""}
    return {"kind": kind, "context_label": context, "pick": pick,
            "text": proposed, "source": source, "email": None}


def grokbot_pid() -> Optional[int]:
    """The Grok Bot app's pid, via AppKit's running-apps list, with a
    pgrep fallback (partner_ax._muse_pid's shape)."""
    try:
        from AppKit import NSWorkspace
        for app in NSWorkspace.sharedWorkspace().runningApplications():
            if str(app.bundleIdentifier() or "") == BUNDLE_ID:
                return int(app.processIdentifier())
    except Exception:
        pass
    try:
        out = subprocess.run(["pgrep", "-x", APP_NAME], capture_output=True,
                             text=True, timeout=5)
        for line in out.stdout.splitlines():
            line = line.strip()
            if line.isdigit():
                return int(line)
    except Exception:
        pass
    return None


class GrokWalk:
    """Reads and presses Grok Bot cards through the injected AX
    bridge — partner_ax.CtypesAx in production, a fake in tests.
    Mirrors partner_ax.Walk's shape (scan / press re-walking the
    live tree) under the Grok Bot rules above."""

    def __init__(self, ax: Any, log: Callable[[str], None] = lambda msg: None,
                 pid_of: Optional[Callable[[], Optional[int]]] = None):
        self.ax = ax
        self.log = log
        self.pid_of = pid_of or grokbot_pid

    # -- fronting (partner_ax.Walk's, for this app) ------------------
    def _bring_forward(self, pid: int):
        prev = _frontmost_pid()
        if prev == pid:
            return None
        app = self.ax.create_app(pid)
        if app is not None:
            for w in self.ax.attr(app, "AXWindows") or []:
                if self.ax.attr(w, "AXMinimized"):
                    self.ax.set_attr(w, "AXMinimized", False)
        _activate(pid)
        return prev

    def _put_back(self, prev):
        if prev:
            _activate(prev)

    # -- the walk ------------------------------------------------------
    def _cards(self, pid: int):
        """(entries, shells, flips, batch_total) in the app's tree.
        Each entry is (raw, texts, buttons-by-label)."""
        ax = self.ax
        app = ax.create_app(pid)
        if app is None:
            return [], [], [], None
        all_els = _subtree(ax, app)
        nodes = []
        for el in all_els:
            if str(ax.attr(el, "AXRole") or "") in ("AXWindow", "AXApplication"):
                continue
            _, buttons = _parts(ax, el)
            if buttons and _is_card(buttons):
                nodes.append(el)
        nodes = [n for n in nodes
                 if not any(o is not n and o in _subtree(ax, n)
                            for o in nodes)]
        sliders = set()
        for node in nodes:
            el = node
            for _ in range(6):
                parent = ax.attr(el, "AXParent")
                if parent is None:
                    break
                inside = [n for n in nodes if n in _subtree(ax, parent)]
                _, pbuttons = _parts(ax, parent)
                if len(inside) >= 2 and any(
                        str(l).strip().casefold() == "next" for l in pbuttons):
                    if inside[0] is not node:
                        sliders.add(node)
                    break
                el = parent
        entries = []
        for node in nodes:
            texts, buttons = _parts(ax, node)
            raw = _extract(texts, buttons)
            raw["slider"] = node in sliders
            raw["card_id"] = _card_id(
                raw["kind"], raw.get("context_label") or "", raw["text"],
                (raw.get("source") or {}).get("url") or "")
            entries.append((raw, texts, buttons))
        card_els = set()
        for node in nodes:
            card_els.update(_subtree(ax, node))
        shells, flips = [], []
        for el in all_els:
            if el in card_els or str(ax.attr(el, "AXRole") or "") in (
                    "AXWindow", "AXApplication"):
                continue
            texts, buttons = _parts(ax, el)
            if buttons and _is_card(buttons):
                continue
            head = next((t for t in texts if _FLIP_RE.match(t)), "")
            context = next((t for t in texts if t.endswith(":")
                            and t.startswith("Reply to")), "")
            if head and len(texts) >= 2:
                flips.append({"head": head, "texts": texts, "context": context})
            elif context and len(texts) >= 2 and not buttons:
                raw = _extract(texts, buttons)
                raw["slider"] = False
                raw["card_id"] = _card_id(
                    raw["kind"], context, raw["text"],
                    (raw.get("source") or {}).get("url") or "")
                shells.append(raw)
        flips.sort(key=lambda f: len(f["texts"]))
        batch_total = None
        for el in all_els:
            if str(ax.attr(el, "AXRole") or "") == "AXStaticText":
                m = _BATCH_RE.search(_label(ax, el))
                if m:
                    batch_total = int(m.group(1))
        return entries, shells, flips, batch_total

    # -- the two operations ----------------------------------------------
    def scan(self, front: bool = False) -> Dict[str, Any]:
        """Read-only: the cards showing now. Never presses anything."""
        pid = self.pid_of()
        if pid is None:
            return {"running": False, "cards": [], "shells": [], "flips": [],
                    "batch_total": None}
        prev = self._bring_forward(pid) if front else None
        if front and prev is not None:
            time.sleep(FRONT_SETTLE)
        try:
            entries, shells, flips, batch_total = self._cards(pid)
        finally:
            if front and prev is not None:
                time.sleep(FRONT_SETTLE)
                self._put_back(prev)
        cards = []
        for raw, texts, buttons in entries:
            what = " ".join(" ".join(texts).split())
            cards.append({
                "card_id": raw["card_id"], "kind": raw["kind"],
                "context_label": raw.get("context_label") or "",
                "text": raw["text"], "source": raw.get("source"),
                "email": raw.get("email"), "slider": bool(raw["slider"]),
                "buttons": list(buttons), "button": raw["pick"],
                "expired": "approval has expired" in what.lower(),
                "batch_total": batch_total,
                "what": what[:600]})
        return {"running": True, "cards": cards,
                "shells": [{"card_id": s["card_id"], "kind": s["kind"],
                            "context_label": s.get("context_label") or "",
                            "text": s["text"]} for s in shells],
                "flips": flips, "batch_total": batch_total}

    def press_by_id(self, card_id: str, front: bool = False,
                    away: bool = False,
                    expected_button: Optional[str] = None) -> Dict[str, Any]:
        """Press one named card's approving button, re-derived at
        press time: the card is re-found by id, its button re-picked
        under the frozen rules, and any drift from what Xod approved
        (expected_button) refuses the press. `away` is accepted for
        route symmetry with the Muse press; the Grok Bot rules do
        not change with presence (Xod decides presence upstream)."""
        pid = self.pid_of()
        if pid is None:
            return {"pressed": False, "button": None, "card_id": card_id,
                    "reason": "Grok Bot is not running", "running": False}
        prev = self._bring_forward(pid) if front else None
        if front and prev is not None:
            time.sleep(FRONT_SETTLE)
        try:
            entries, _shells, _flips, _bt = self._cards(pid)
            for raw, texts, buttons in entries:
                if raw["card_id"] != card_id:
                    continue
                what = " ".join(" ".join(texts).split())
                base = {"button": None, "card_id": card_id, "kind": raw["kind"]}
                if "approval has expired" in what.lower():
                    return {**base, "pressed": False,
                            "reason": "expired before Xod got to it"}
                picked = raw["pick"]
                if expected_button is not None and picked != expected_button:
                    return {**base, "pressed": False,
                            "reason": "the card's approving button changed "
                                      "since the scan; rescan required"}
                if picked is None:
                    return {**base, "pressed": False,
                            "reason": "no button Xod may press on this card"}
                err = self.ax.perform(buttons[picked], "AXPress")
                if err == 0:
                    self.log("grokbot press: pressed %r on %s card (away=%s)"
                             % (picked, raw["kind"], away))
                    return {**base, "pressed": True, "button": picked,
                            "reason": ""}
                return {**base, "pressed": False, "button": picked,
                        "reason": "approval outcome unknown: AXPress "
                                  "returned %d" % err}
            return {"pressed": False, "button": None, "card_id": card_id,
                    "reason": "card not showing"}
        finally:
            if front and prev is not None:
                time.sleep(FRONT_SETTLE)
                self._put_back(prev)
