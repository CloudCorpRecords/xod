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

import ctypes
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

# Bible's own MCP tool-permission prompts (owner's screenshots,
# 2026-12-03): inside the Grok Bot app, before a card can surface,
# Bible asks "Allow Bible to send from <tool>?" with Deny / Always
# allow / Allow once. These are NOT cards (no Discard twin), so the
# card walk never saw them and the queue stalled behind them. Xod
# presses Always allow itself (grant once, never asked again);
# Deny is never pressed and Allow once is never pressed (it would
# just re-stack the prompt on the next card). The matcher is
# data-driven: a prompt is eligible only when its title matches
# the pattern AND the tool it names is a known surface below.
PERMISSION_TITLE_RE = re.compile(r"^Allow Bible to send from (.+)\?$")
KNOWN_PERMISSION_TOOLS = ("X (default)",)
ALWAYS_ALLOW = "always allow"

# Bible's "Secrets" cards (owner's screenshot, 2026-12-03): a named
# code (the X Chat PIN, field label CHAT_PIN under the heading
# "X Chat PIN") with a secure/empty text field and a Submit button.
# The registry is data, mirroring app/services/grokbot_secrets.py:
# a card matches when its field label (or heading) equals an
# entry's name or any of its labels, case-insensitively. This walk
# only reads, fills (with a value Xod hands it for one named card,
# over the authenticated Partner channel) and presses Submit: the
# decision — known name? value stored? stamp? claim? — lives in
# Xod's grokbot_app, and the value is never logged here, never
# echoed, never carried in any scan output (scans carry the secret
# NAME and id only).
KNOWN_SECRETS = (
    {"name": "CHAT_PIN", "labels": ("X Chat PIN", "CHAT_PIN"), "app": "X"},
)
SUBMIT_LABEL = "submit"


def _secret_for_label(label: str) -> Optional[Dict[str, Any]]:
    """The registry entry a Secrets card's field label or heading
    names, or None. Must mirror grokbot_secrets.match_secret."""
    want = str(label or "").strip().casefold()
    if not want:
        return None
    for e in KNOWN_SECRETS:
        names = (e["name"],) + tuple(e.get("labels") or ())
        if any(want == str(n).strip().casefold() for n in names):
            return e
    return None


def _secret_id(name: str, title: str) -> str:
    """Must match app/services/grokbot_app.py._secret_id and
    grokbot_approvals.secret_id exactly."""
    full = "\n".join([name, title])
    return "grokbot-secret-" + hashlib.sha256(full.encode()).hexdigest()[:16]


def _permission_tool(title: str) -> Optional[str]:
    """The tool a permission prompt names, when the prompt is one
    Xod may grant: the title matches "Allow Bible to send from
    <tool>?" and the tool is a known surface. Anything else (an
    unknown tool, a differently worded ask) is not eligible and is
    never pressed."""
    m = PERMISSION_TITLE_RE.match(str(title or "").strip())
    if not m:
        return None
    tool = m.group(1).strip()
    return tool if tool in KNOWN_PERMISSION_TOOLS else None


def _prompt_id(tool: str, subtitle: str) -> str:
    """Must match app/services/grokbot_app.py._prompt_id and
    grokbot_approvals.prompt_id exactly."""
    full = "\n".join([tool, subtitle])
    return "grokbot-perm-" + hashlib.sha256(full.encode()).hexdigest()[:16]


def _prompt_parts(ax: Any, texts: List[str],
                  buttons: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """One container's permission prompt, or None: a title text
    matching the permission pattern for a known tool, plus the
    prompt's full button shape (Always allow AND Deny — a partial
    shape is not pressed). The subtitle is the longest remaining
    text (the line under the title naming the exact action)."""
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


def _fields(ax: Any, node: Any):
    """Named input fields inside one container: (name, element)
    pairs for AXTextField / AXTextArea / AXSecureTextField
    elements, the name being the element's AXDescription or
    AXTitle (CHAT_PIN on a Secrets card). Values are never read
    here: a field's current content is Bible's, not Xod's."""
    out = []
    for el in _subtree(ax, node):
        role = str(ax.attr(el, "AXRole") or "")
        if role not in ("AXTextField", "AXTextArea", "AXSecureTextField"):
            continue
        name = str(ax.attr(el, "AXDescription")
                   or ax.attr(el, "AXTitle") or "").strip()
        if name:
            out.append((name, el))
    return out


def _secret_parts(ax: Any, node: Any, texts: List[str],
                  buttons: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """One container's Secrets card, or None: a Submit button AND
    a named text field whose label (or the card's heading text)
    matches the secret registry. An unknown label matches the
    field shape but no registry entry, and is returned with
    name None so Xod can log it as awaiting the owner — this walk
    never fills anything on its own say-so."""
    lows = {str(l).strip().casefold() for l in buttons}
    if SUBMIT_LABEL not in lows:
        return None
    fields = _fields(ax, node)
    if not fields:
        return None
    submit_el = next(el for l, el in buttons.items()
                     if str(l).strip().casefold() == SUBMIT_LABEL)
    for fname, fel in fields:
        entry = _secret_for_label(fname)
        if entry is not None:
            title = next((t for t in texts
                          if _secret_for_label(t) is entry), fname)
            return {"secret_id": _secret_id(entry["name"], title),
                    "name": entry["name"], "title": title,
                    "app": entry.get("app") or "",
                    "field_label": fname, "field_el": fel,
                    "submit_el": submit_el, "buttons": list(buttons)}
    # Shape matches but no label is a known secret: report the
    # first field's label as an unknown secret, name None.
    fname, fel = fields[0]
    title = next((t for t in texts if t.strip() != fname), fname)
    return {"secret_id": _secret_id("unknown:" + fname, title),
            "name": None, "title": title, "app": "",
            "field_label": fname, "field_el": fel,
            "submit_el": submit_el, "buttons": list(buttons)}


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
    elif pick is None and link:
        kind = "quote_post"   # a card shape with no pressable button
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
        import objc
        from AppKit import NSWorkspace
        # One pool per look: the Partner polls this for its whole life, and an
        # undrained NSWorkspace list is exactly what leaked the backend to
        # 40 GB (app/services/objc_pool.py; the Partner imports no app code).
        with objc.autorelease_pool():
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


class _CGPoint(ctypes.Structure):
    _fields_ = [("x", ctypes.c_double), ("y", ctypes.c_double)]


_CG_EVENTS = None


def _mouse_click(x: float, y: float) -> int:
    """One real left click at the screen point (x, y): the CGEvent
    sequence a trackpad tap produces (move, down, up), posted to the
    HID tap. 0 when the events posted, -1 when CoreGraphics cannot
    be loaded (the caller then falls back to AXPress)."""
    global _CG_EVENTS
    try:
        if _CG_EVENTS is None:
            cg = ctypes.CDLL(
                "/System/Library/Frameworks/CoreGraphics.framework/"
                "CoreGraphics")
            mk = cg.CGEventCreateMouseEvent
            mk.restype, mk.argtypes = (ctypes.c_void_p,
                                       [ctypes.c_void_p, ctypes.c_int,
                                        _CGPoint, ctypes.c_int])
            post = cg.CGEventPost
            post.restype, post.argtypes = None, [ctypes.c_int,
                                                 ctypes.c_void_p]
            _CG_EVENTS = (mk, post)
        mk, post = _CG_EVENTS
        pt = _CGPoint(float(x), float(y))
        post(0, mk(None, 5, pt, 0))   # kCGEventMouseMoved
        time.sleep(0.1)
        post(0, mk(None, 1, pt, 0))   # kCGEventLeftMouseDown
        time.sleep(0.09)
        post(0, mk(None, 2, pt, 0))   # kCGEventLeftMouseUp
        return 0
    except Exception:
        return -1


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

    def _press_button(self, pid: int, el: Any) -> int:
        """Press one button on this surface so the press lands.

        AXPress is accepted by the Grok Bot app (it returns 0) but
        never reaches the app's handlers — proven live 2026-12-05:
        three AXPress presses on a card's Post button changed
        nothing at all, while a real mouse click on the same
        surface's 'View conversation details' button opened its
        panel on the first try (and AXPress on that same button,
        moments earlier, had not). This app honors mouse events,
        not AX actions. So the press is a real click at the
        button's center: the app comes forward, the click posts,
        and the previously front app is restored. (The caller's
        own fronting composes: an already-front app is left alone
        here and restored by the caller.) A button with no readable
        geometry, or a machine where the click cannot be posted,
        keeps the AXPress path. Whether the press TOOK is still
        decided by the read-back on Xod's side, never here."""
        pos = self.ax.attr(el, "AXPosition")
        size = self.ax.attr(el, "AXSize")
        if not (isinstance(pos, tuple) and isinstance(size, tuple)
                and len(pos) == 2 and len(size) == 2):
            return self.ax.perform(el, "AXPress")
        prev = self._bring_forward(pid)
        if prev is not None:
            time.sleep(FRONT_SETTLE)
        try:
            rc = _mouse_click(pos[0] + size[0] / 2.0,
                              pos[1] + size[1] / 2.0)
        finally:
            if prev is not None:
                time.sleep(FRONT_SETTLE)
                self._put_back(prev)
        if rc != 0:
            return self.ax.perform(el, "AXPress")
        return 0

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

    def _prompts_unpressables(self, pid: int):
        """(prompts, unpressables) in the app's tree, beside the
        cards. A prompt is the smallest container carrying a
        known-tool permission title and its Always allow button.
        An unpressable is the smallest container carrying a Discard
        button and card text but NO button Xod may press (the
        quote card Bible renders with no Post button): it is read
        and logged, never pressed, and never stalls the queue."""
        ax = self.ax
        app = ax.create_app(pid)
        if app is None:
            return [], []
        all_els = _subtree(ax, app)
        cnodes = []
        for el in all_els:
            _, buttons = _parts(ax, el)
            if buttons and _is_card(buttons):
                cnodes.append(el)
        cnodes = [n for n in cnodes
                  if not any(o is not n and o in _subtree(ax, n)
                             for o in cnodes)]
        card_els = set()
        for n in cnodes:
            card_els.update(_subtree(ax, n))
        prompts = []
        for el in all_els:
            if el in card_els or str(ax.attr(el, "AXRole") or "") in (
                    "AXWindow", "AXApplication"):
                continue
            texts, buttons = _parts(ax, el)
            if not buttons:
                continue
            p = _prompt_parts(ax, texts, buttons)
            if p is not None:
                p["node"] = el
                prompts.append(p)
        prompts = [p for p in prompts
                   if not any(q is not p and q["node"] in _subtree(ax, p["node"])
                              for q in prompts)]
        prompt_els = set()
        for p in prompts:
            prompt_els.update(_subtree(ax, p["node"]))
        unpressables = []
        for el in all_els:
            if el in card_els or el in prompt_els or str(
                    ax.attr(el, "AXRole") or "") in ("AXWindow", "AXApplication"):
                continue
            texts, buttons = _parts(ax, el)
            lows = [str(l).strip().casefold() for l in buttons]
            if "discard" not in lows or len(texts) < 2:
                continue
            if _pick_grokbot_button(list(buttons)) is not None:
                continue
            if any(_FLIP_RE.match(t) for t in texts):
                continue
            raw = _extract(texts, buttons)
            raw["card_id"] = _card_id(
                raw["kind"], raw.get("context_label") or "", raw["text"],
                (raw.get("source") or {}).get("url") or "")
            unpressables.append({"node": el, "raw": raw, "texts": texts})
        unpressables = [u for u in unpressables
                        if not any(v is not u
                                   and v["node"] in _subtree(ax, u["node"])
                                   for v in unpressables)]
        return prompts, unpressables

    def _secrets_list(self, pid: int):
        """Secrets cards in the app's tree: the smallest containers
        carrying a Submit button and a registry-shaped named field.
        Scan output carries the secret NAME and id only — never a
        field value."""
        ax = self.ax
        app = ax.create_app(pid)
        if app is None:
            return []
        all_els = _subtree(ax, app)
        out = []
        for el in all_els:
            if str(ax.attr(el, "AXRole") or "") in ("AXWindow", "AXApplication"):
                continue
            texts, buttons = _parts(ax, el)
            if not buttons:
                continue
            s = _secret_parts(ax, el, texts, buttons)
            if s is not None:
                s["node"] = el
                out.append(s)
        return [s for s in out
                if not any(q is not s and q["node"] in _subtree(ax, s["node"])
                           for q in out)]

    # -- the operations ----------------------------------------------
    def scan(self, front: bool = False) -> Dict[str, Any]:
        """Read-only: the cards showing now. Never presses anything."""
        pid = self.pid_of()
        if pid is None:
            return {"running": False, "cards": [], "shells": [], "flips": [],
                    "prompts": [], "unpressables": [], "secrets": [],
                    "batch_total": None}
        prev = self._bring_forward(pid) if front else None
        if front and prev is not None:
            time.sleep(FRONT_SETTLE)
        try:
            entries, shells, flips, batch_total = self._cards(pid)
            prompts, unpressables = self._prompts_unpressables(pid)
            secrets_found = self._secrets_list(pid)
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
                "flips": flips, "batch_total": batch_total,
                "prompts": [{"prompt_id": p["prompt_id"], "tool": p["tool"],
                             "title": p["title"], "subtitle": p["subtitle"],
                             "buttons": p["buttons"]} for p in prompts],
                "unpressables": [{"card_id": u["raw"]["card_id"],
                                  "kind": u["raw"]["kind"],
                                  "context_label":
                                      u["raw"].get("context_label") or "",
                                  "text": u["raw"]["text"]}
                                 for u in unpressables],
                "secrets": [{"secret_id": s["secret_id"],
                             "name": s["name"], "title": s["title"],
                             "app": s["app"],
                             "field_label": s["field_label"],
                             "buttons": s["buttons"]}
                            for s in secrets_found]}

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
                err = self._press_button(pid, buttons[picked])
                if err == 0:
                    self.log("grokbot press: pressed %r on %s card (away=%s)"
                             % (picked, raw["kind"], away))
                    return {**base, "pressed": True, "button": picked,
                            "reason": ""}
                return {**base, "pressed": False, "button": picked,
                        "reason": "approval outcome unknown: press "
                                  "returned %d" % err}
            return {"pressed": False, "button": None, "card_id": card_id,
                    "reason": "card not showing"}
        finally:
            if front and prev is not None:
                time.sleep(FRONT_SETTLE)
                self._put_back(prev)

    def press_prompt_by_id(self, prompt_id: str, front: bool = False,
                           away: bool = False) -> Dict[str, Any]:
        """Press Always allow on one named tool-permission prompt,
        re-derived at press time: the prompt is re-found by id and
        its eligibility re-checked (known tool, full button shape)
        before anything is pressed. Only the Always allow button
        can ever be pressed here — Deny and Allow once are not
        candidates on any path. A permission press is not a post
        and touches no card counter; Xod logs it from its side."""
        pid = self.pid_of()
        if pid is None:
            return {"pressed": False, "button": None,
                    "prompt_id": prompt_id,
                    "reason": "Grok Bot is not running", "running": False}
        prev = self._bring_forward(pid) if front else None
        if front and prev is not None:
            time.sleep(FRONT_SETTLE)
        try:
            prompts, _unpressables = self._prompts_unpressables(pid)
            for p in prompts:
                if p["prompt_id"] != prompt_id:
                    continue
                base = {"button": None, "prompt_id": prompt_id,
                        "tool": p["tool"], "title": p["title"],
                        "subtitle": p["subtitle"]}
                err = self._press_button(pid, p["always_el"])
                if err == 0:
                    self.log("grokbot prompt press: pressed 'Always allow' "
                             "on %r (%s) (away=%s)"
                             % (p["title"], p["subtitle"], away))
                    return {**base, "pressed": True, "button": "Always allow",
                            "reason": ""}
                return {**base, "pressed": False, "button": "Always allow",
                        "reason": "permission outcome unknown: press "
                                  "returned %d" % err}
            return {"pressed": False, "button": None,
                    "prompt_id": prompt_id, "reason": "prompt not showing"}
        finally:
            if front and prev is not None:
                time.sleep(FRONT_SETTLE)
                self._put_back(prev)

    def fill_secret_by_id(self, secret_id: str, value: str,
                          front: bool = False,
                          away: bool = False) -> Dict[str, Any]:
        """Fill one named Secrets card's field with the value Xod
        hands over for it, then press Submit. The card is re-found
        by id and its shape re-checked at fill time (known registry
        name, Submit button, named field); an unknown-name card is
        never filled. The value is set on the field and nowhere
        else: it is never logged, never echoed in the answer, and
        never carried in a scan. Every decision (eligibility,
        stored value, stamp, claim, record) stays in Xod."""
        pid = self.pid_of()
        if pid is None:
            return {"filled": False, "button": None,
                    "secret_id": secret_id,
                    "reason": "Grok Bot is not running", "running": False}
        if not value:
            return {"filled": False, "button": None,
                    "secret_id": secret_id,
                    "reason": "no value was provided for the fill"}
        prev = self._bring_forward(pid) if front else None
        if front and prev is not None:
            time.sleep(FRONT_SETTLE)
        try:
            for s in self._secrets_list(pid):
                if s["secret_id"] != secret_id:
                    continue
                base = {"button": None, "secret_id": secret_id,
                        "name": s["name"], "title": s["title"]}
                if s["name"] is None:
                    return {**base, "filled": False,
                            "reason": "the card names a secret Xod "
                                      "does not hold: not filled"}
                try:
                    self.ax.set_attr(s["field_el"], "AXValue", value)
                except Exception as exc:
                    return {**base, "filled": False,
                            "reason": "the field could not be set: %s"
                                      % type(exc).__name__}
                err = self._press_button(pid, s["submit_el"])
                if err == 0:
                    self.log("grokbot secret fill: filled %s and "
                             "pressed Submit (away=%s)"
                             % (s["name"], away))
                    return {**base, "filled": True, "button": "Submit",
                            "reason": ""}
                return {**base, "filled": False, "button": "Submit",
                        "reason": "secret outcome unknown: press "
                                  "returned %d" % err}
            return {"filled": False, "button": None,
                    "secret_id": secret_id, "reason": "secret card not showing"}
        finally:
            if front and prev is not None:
                time.sleep(FRONT_SETTLE)
                self._put_back(prev)
