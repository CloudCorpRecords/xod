"""
partner_ax: the Partner's hands. macOS Accessibility through ctypes, so the
Partner (a plain system-python process riding on its own app bundle's
identity) can read the Muse app's approval cards and press the approving
button, exactly as Xod's in-process walk did before v1.

The card rules here are a faithful, frozen port of app/services/muse_app.py
(the pick order, the expiry check, the card-text fields, the card id). Policy
lives in Xod; this module only reads trees and presses what the rules say.
It takes no other AX actions: no typing, no other apps, no other buttons.

Fronting (bringing Muse to the front for a card that only answers there)
is done with two System Events calls (frontmost pid, set frontmost), never
per element: per-element scripting is what made that route take ~25s a scan
in Xod's earlier life. The tree itself is walked with raw AX calls.
"""
import ctypes
import hashlib
import re
import subprocess
import time

SCAN_TIMEOUT = 10.0   # a healthy walk takes well under a second; this guards a stuck tree
APPROVAL_POLICY = "always-allow-v1"
ONE_TIME_POLICY = "one-time-v1"
FRONT_SETTLE = 0.6    # after bringing Muse forward (or before putting the other app back)
UTF8 = 0x08000100     # kCFStringEncodingUTF8

_AS = "/System/Library/Frameworks/ApplicationServices.framework/ApplicationServices"
_CF = "/System/Library/Frameworks/CoreFoundation.framework/CoreFoundation"


# ------------------------------------------------------------------ elements
_cf = None  # the CoreFoundation handle, set by CtypesAx when it loads


def _release(ref):
    if ref and _cf is not None:
        try:
            _cf.CFRelease(ref)
        except Exception:
            pass


class _CGPoint(ctypes.Structure):
    _fields_ = [("x", ctypes.c_double), ("y", ctypes.c_double)]


class _CGSize(ctypes.Structure):
    _fields_ = [("w", ctypes.c_double), ("h", ctypes.c_double)]


class _CGRect(ctypes.Structure):
    _fields_ = [("origin", _CGPoint), ("size", _CGSize)]


class El:
    """One AXUIElementRef, owned (+1). Equality is by ref, like the pyobjc walk."""

    __slots__ = ("ref",)

    def __init__(self, ref):
        self.ref = ref

    def __del__(self):
        _release(self.ref)

    def __eq__(self, other):
        return isinstance(other, El) and self.ref == other.ref

    def __hash__(self):
        return hash(self.ref)


class CtypesAx:
    """The MacAX surface (trusted / create_app / attr / perform / set_attr)
    over raw ApplicationServices calls. Any load failure leaves every method
    answering None or an error code, never raising into callers."""

    def __init__(self):
        global _cf
        self.ok = False
        self._prompt = None
        self._prompt_key = None
        self._strings = {}
        try:
            cf, asv = ctypes.CDLL(_CF), ctypes.CDLL(_AS)
            vp, cp, ul, lg, bl, it, fl = (ctypes.c_void_p, ctypes.c_char_p, ctypes.c_ulong,
                                          ctypes.c_long, ctypes.c_bool, ctypes.c_int, ctypes.c_float)
            for lib, name, restype, argtypes in (
                    (cf, "CFRelease", None, [vp]), (cf, "CFRetain", vp, [vp]),
                    (cf, "CFGetTypeID", ul, [vp]), (cf, "CFStringGetTypeID", ul, []),
                    (cf, "CFArrayGetTypeID", ul, []), (cf, "CFBooleanGetTypeID", ul, []),
                    (cf, "CFNumberGetTypeID", ul, []),
                    (cf, "CFStringCreateWithCString", vp, [vp, cp, ctypes.c_uint32]),
                    (cf, "CFStringGetLength", lg, [vp]),
                    (cf, "CFStringGetMaximumSizeForEncoding", lg, [lg, ctypes.c_uint32]),
                    (cf, "CFStringGetCString", bl, [vp, cp, lg, ctypes.c_uint32]),
                    (cf, "CFStringGetCStringPtr", cp, [vp, ctypes.c_uint32]),
                    (cf, "CFArrayGetCount", lg, [vp]),
                    (cf, "CFArrayGetValueAtIndex", vp, [vp, lg]),
                    (cf, "CFBooleanGetValue", bl, [vp]),
                    (cf, "CFNumberGetValue", bl, [vp, lg, vp]),
                    (asv, "AXIsProcessTrusted", bl, []),
                    (asv, "AXUIElementCreateApplication", vp, [it]),
                    (asv, "AXUIElementCopyAttributeValue", it, [vp, vp, ctypes.POINTER(vp)]),
                    (asv, "AXUIElementPerformAction", it, [vp, vp]),
                    (asv, "AXUIElementSetAttributeValue", it, [vp, vp, vp]),
                    (asv, "AXUIElementSetMessagingTimeout", it, [vp, fl]),
                    (asv, "AXUIElementGetTypeID", ul, []),
                    (asv, "AXValueGetTypeID", ul, []),
                    (asv, "AXValueGetType", it, [vp]),
                    (asv, "AXValueGetValue", bl, [vp, it, vp])):
                fn = getattr(lib, name)
                fn.restype, fn.argtypes = restype, argtypes
            self._cf, self._asv = cf, asv
            self._str_t, self._arr_t = cf.CFStringGetTypeID(), cf.CFArrayGetTypeID()
            self._bool_t, self._num_t = cf.CFBooleanGetTypeID(), cf.CFNumberGetTypeID()
            self._el_t = asv.AXUIElementGetTypeID()
            self._axv_t = asv.AXValueGetTypeID()
            _cf = cf
            self.ok = True
        except Exception:
            self.ok = False
        # The prompt variant is registered on its own: a machine where it
        # cannot be set up must not cost the Partner its plain trust check
        # or its tree walk.
        if self.ok:
            try:
                cf.CFDictionaryCreate.restype = vp
                cf.CFDictionaryCreate.argtypes = [vp, ctypes.POINTER(vp),
                                                  ctypes.POINTER(vp), lg, vp, vp]
                prompt = asv.AXIsProcessTrustedWithOptions
                prompt.restype, prompt.argtypes = bl, [vp]
                # The options dictionary built in request_access compares
                # its keys by pointer, and the framework looks the prompt
                # option up under its own exported constant, so the key
                # must BE that constant: a same-text CFString misses the
                # lookup, the framework reads NULL for the value, and it
                # dereferences the NULL (EXC_BAD_ACCESS at 0x8 inside
                # CFGetTypeID; the 2026-10-30 21:52 crash reports, and
                # Xod's own 20:05 report with the identical stack). If the
                # constant cannot be read, the ask stays unavailable
                # (_prompt None) rather than dangerous.
                self._prompt_key = ctypes.c_void_p.in_dll(
                    asv, "kAXTrustedCheckOptionPrompt")
                if not self._prompt_key:
                    raise ValueError("kAXTrustedCheckOptionPrompt unreadable")
                self._prompt = prompt
            except Exception:
                self._prompt = None
                self._prompt_key = None

    # -- primitives ---------------------------------------------------
    def _name(self, s):
        ref = self._strings.get(s)
        if ref is None:
            ref = self._cf.CFStringCreateWithCString(None, s.encode(), UTF8)
            self._strings[s] = ref
        return ref

    def trusted(self):
        if not self.ok:
            return None
        try:
            return bool(self._asv.AXIsProcessTrusted())
        except Exception:
            return None

    def request_access(self):
        """Ask macOS to show the Accessibility prompt for THIS process.

        This is the step that makes the system create the Accessibility
        row bound to this live build, so the user has a real row to flip;
        the plain trust check can only ever read a row something else
        created. Exactly one prompt call per invocation. Returns the
        trust state the call reports (True or False), or None when the
        framework call cannot be made at all.
        """
        prompt = getattr(self, "_prompt", None)
        key = getattr(self, "_prompt_key", None)
        if not self.ok or prompt is None or not key:
            return None
        cf = self._cf
        options = None
        try:
            value = ctypes.c_void_p.in_dll(cf, "kCFBooleanTrue")
            if not value:
                return None
            # The key is the framework's own kAXTrustedCheckOptionPrompt
            # constant, read in __init__: the dictionary compares keys by
            # pointer, so only the constant itself is found by the
            # framework's lookup (see the note at the registration site).
            # The constant is framework-owned; it is never released here.
            keys = (ctypes.c_void_p * 1)(key)
            values = (ctypes.c_void_p * 1)(value)
            options = cf.CFDictionaryCreate(None, keys, values, 1, None, None)
            if not options:
                return None
            return bool(prompt(options))
        except Exception:
            return None
        finally:
            if options:
                _release(options)

    def create_app(self, pid):
        if not self.ok:
            return None
        ref = self._asv.AXUIElementCreateApplication(int(pid))
        if not ref:
            return None
        try:
            self._asv.AXUIElementSetMessagingTimeout(ref, ctypes.c_float(3.0))
        except Exception:
            pass
        return El(ref)

    def attr(self, el, name):
        if not self.ok or el is None:
            return None
        out = ctypes.c_void_p()
        err = self._asv.AXUIElementCopyAttributeValue(el.ref, self._name(name), ctypes.byref(out))
        if err != 0 or not out.value:
            return None
        return self._convert(out.value)

    def _convert(self, ref):
        """Take ownership of a +1 ref and hand back a plain Python value."""
        cf = self._cf
        tid = cf.CFGetTypeID(ref)
        if tid == self._el_t:
            return El(ref)
        if tid == self._str_t:
            text = self._str_value(ref)
            _release(ref)
            return text
        if tid == self._bool_t:
            value = bool(cf.CFBooleanGetValue(ref))
            _release(ref)
            return value
        if tid == self._num_t:
            buf = ctypes.c_double()
            ok = cf.CFNumberGetValue(ref, 13, ctypes.byref(buf))  # kCFNumberDoubleType
            _release(ref)
            return buf.value if ok else None
        if tid == self._axv_t:
            value = self._axvalue(ref)
            _release(ref)
            return value
        if tid == self._arr_t:
            items = []
            for i in range(cf.CFArrayGetCount(ref)):
                item = cf.CFArrayGetValueAtIndex(ref, i)
                if item:
                    cf.CFRetain(item)
                    items.append(El(item))
            _release(ref)
            return items
        _release(ref)
        return None

    def _axvalue(self, ref):
        """Decode one AXValue: CGPoint -> (x, y), CGSize -> (w, h),
        CGRect -> (x, y, w, h); anything else None. The bridge used
        to drop AXValues on the floor, so AXPosition / AXSize read
        back None and no reader could aim at a button by point."""
        try:
            t = int(self._asv.AXValueGetType(ref))
            if t == 1:
                buf = _CGPoint()
            elif t == 2:
                buf = _CGSize()
            elif t == 3:
                buf = _CGRect()
            else:
                return None
            if not self._asv.AXValueGetValue(ref, t, ctypes.byref(buf)):
                return None
            if t == 1:
                return (float(buf.x), float(buf.y))
            if t == 2:
                return (float(buf.w), float(buf.h))
            return (float(buf.origin.x), float(buf.origin.y),
                    float(buf.size.w), float(buf.size.h))
        except Exception:
            return None

    def _str_value(self, ref):
        cf = self._cf
        ptr = cf.CFStringGetCStringPtr(ref, UTF8)
        if ptr:
            return ptr.decode("utf-8", "replace")
        size = cf.CFStringGetMaximumSizeForEncoding(cf.CFStringGetLength(ref), UTF8) + 1
        buf = ctypes.create_string_buffer(size)
        if cf.CFStringGetCString(ref, buf, size, UTF8):
            return buf.value.decode("utf-8", "replace")
        return ""

    def perform(self, el, action):
        if not self.ok or el is None:
            return -1
        return int(self._asv.AXUIElementPerformAction(el.ref, self._name(action)))

    def set_attr(self, el, name, value):
        if not self.ok or el is None:
            return -1
        raw = ctypes.c_void_p.in_dll(self._cf, "kCFBooleanTrue" if value else "kCFBooleanFalse")
        return int(self._asv.AXUIElementSetAttributeValue(el.ref, self._name(name), raw))


# ------------------------------------------------------------------ the card rules (frozen port of muse_app)
# Ported from muse_app's picker as of 2026-11-22, connector action cards
# included: on those cards the primary action is a verb (Reply on a send
# card, Create on an event card), and the card's own description is one big
# button holding the whole request text. Neither that body-text button, nor
# the details toggles, nor the Don't/Deny twins are ever the pick. What is
# left, in muse_app's preference order, is what gets pressed.
_TOGGLE_LABELS = {"hide details", "show details", "see details", "details", "learn more"}
_NEGATIVE_LABELS = {"deny", "deny all", "cancel", "block", "dismiss", "no", "not now"}
_ACTION_VERBS = ("reply", "create", "post", "share", "continue", "approve", "confirm",
                 "upload", "submit", "accept", "proceed", "pay", "sign", "verify",
                 "grant", "enable", "book", "schedule", "invite", "add", "save",
                 "join", "follow", "react", "update", "remove", "delete", "manage")


def _candidate_buttons(labels):
    """A card's plausible primary actions: real buttons only — no body text,
    no toggles, no Don't/Deny side, no unscoped Always allow."""
    out = []
    for l in labels:
        s = str(l).strip()
        if not s:
            continue
        low = s.lower()
        if len(s) > 80:  # the request text itself, rendered as one big button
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


def pick_button(labels, policy=APPROVAL_POLICY):
    """The approving button to press, or None. muse_app's order: a scoped
    recipient/site Always allow (unless using one-time-v1), then Allow all
    once, then the one-time approvals (Send / Allow once / Allow for this
    task / Allow), then any other task-scoped approval (an Allow... button
    ending in 'for this task'), then the card's primary action verb, then a
    single remaining candidate. Deny and friends are never picked."""
    if policy not in (APPROVAL_POLICY, ONE_TIME_POLICY):
        return None
    clean = [str(l).strip() for l in labels if str(l).strip()]
    if policy == APPROVAL_POLICY:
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
    for want in _ACTION_VERBS:
        for l in cands:
            low = l.lower()
            if low == want or low.startswith(want + " "):
                return l
    if len(cands) == 1:
        return cands[0]
    return None


def card_type(title):
    m = re.match(r"(?i)approval request for\s+(.+)", str(title or "").strip())
    return (m.group(1).strip() if m else "Muse") or "Muse"


_FIELD_NEXT = r"(?=\s+(?:From|To|Cc|Bcc|Subject|Attachments?|Date|Send|Allow|Always|Don\'t send|Deny)\b|$)"


def _field(text, name):
    m = re.search(rf"(?i)\b{name}\s*:?\s*(.+?){_FIELD_NEXT}", text or "")
    return " ".join(m.group(1).split()).strip(" <>") if m else ""


def card_fields(what, texts=None):
    """From/To/Subject/Attachments from the card; same logic as Xod's _card_fields."""
    out = {"from": "", "to": "", "subject": "", "attachments": []}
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


def card_id(card):
    full = "%s\n%s" % (card.get("type") or card_type(card.get("title") or ""),
                       card.get("what") or card.get("title") or "")
    return "museapp-" + hashlib.sha256(full.encode()).hexdigest()[:16]


def no_button_reason(labels):
    labs = [l for l in labels if l.lower() in ("deny", "don't send", "deny all")]
    others = [l for l in labels if l.lower() not in ("deny", "don't send", "deny all")]
    if others:
        return "no button Xod may press (saw: %s)" % ", ".join(others)
    if labs == ["Deny"]:
        return "only a Deny button"
    if labs:
        return "only negative buttons (%s)" % ", ".join(labs)
    return "no button Xod may press"


def _label(ax, el):
    for name in ("AXTitle", "AXDescription", "AXValue"):
        value = ax.attr(el, name)
        if value:
            return str(value)
    return ""


def _muse_pid():
    r = subprocess.run(["pgrep", "-x", "Muse"], capture_output=True, text=True, timeout=5)
    pids = (r.stdout or "").split()
    return int(pids[0]) if pids else None


def _frontmost_pid():
    try:
        r = subprocess.run(["osascript", "-e",
                            'tell application "System Events" to return unix id of '
                            'first application process whose frontmost is true'],
                           capture_output=True, text=True, timeout=10)
        s = (r.stdout or "").strip()
        return int(s) if s.isdigit() else None
    except Exception:
        return None


def _activate(pid):
    try:
        subprocess.run(["osascript", "-e",
                        'tell application "System Events" to set frontmost of '
                        'first application process whose unix id is %d to true' % int(pid)],
                       capture_output=True, timeout=10)
    except Exception:
        pass


# ------------------------------------------------------------------ the walk
class Walk:
    """One tree walk over the Muse app, against an injected ax surface
    (CtypesAx in production, a fake tree in the tests)."""

    def __init__(self, ax, log=lambda msg: None, pid_of=_muse_pid):
        self.ax, self.log, self.pid_of = ax, log, pid_of

    def request_access(self):
        """Ask macOS for the grant, through the ax surface when the surface
        can ask at all. Answers what the surface answers: a bool, or None
        when the ask cannot be made (a surface without the ask, or the
        framework missing)."""
        fn = getattr(self.ax, "request_access", None)
        if fn is None:
            return None
        return fn()

    # -- shared tree machinery (mirrors muse_app._scan) ----------------
    def _cards(self, pid, policy=APPROVAL_POLICY):
        """Every approval card in Muse's tree: (entry, buttons-by-label)."""
        ax = self.ax
        deadline = time.time() + SCAN_TIMEOUT
        found = []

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
            el = card
            for _ in range(3):
                parent = ax.attr(el, "AXParent")
                if parent is None:
                    return None, None
                btns = {}

                def hunt(x, d):
                    if x != card and str(ax.attr(x, "AXRole") or "") == "AXGroup" \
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
                chosen = pick_button(list(btns), policy)
                if chosen is not None:
                    return btns[chosen], chosen
                el = parent
            return None, None

        def walk(el, depth):
            if time.time() > deadline:
                raise TimeoutError("Muse app scan timed out after %ds" % SCAN_TIMEOUT)
            if depth > 40:
                return
            if str(ax.attr(el, "AXRole") or "") == "AXGroup" \
                    and "approval request" in _label(ax, el).lower():
                title = _label(ax, el)
                buttons, what, texts = card_info(el)
                chosen = pick_button(list(buttons), policy)
                if chosen is None:
                    btn2, chosen2 = nearby_button(el)
                    if btn2 is not None:
                        buttons[chosen2] = btn2
                        chosen = chosen2
                entry = {"title": title, "what": what, "type": card_type(title),
                         **card_fields(what, texts)}
                entry["buttons"] = list(buttons)
                entry["button"] = chosen
                entry["expired"] = "approval has expired" in what.lower()
                entry["card_id"] = card_id(entry)
                found.append((entry, buttons))
                return
            for child in children(el):
                walk(child, depth + 1)

        app = ax.create_app(pid)
        if app is None:
            return []
        walk(app, 0)
        return found

    # -- fronting -------------------------------------------------------
    def _bring_forward(self, pid):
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

    # -- the two operations ----------------------------------------------
    def scan(self, front=False):
        """Read-only: the cards showing now and the labels on their buttons.
        Never presses anything."""
        pid = self.pid_of()
        if pid is None:
            return {"running": False, "cards": []}
        prev = self._bring_forward(pid) if front else None
        if front and prev is not None:
            time.sleep(FRONT_SETTLE)
        try:
            cards = [entry for entry, _ in self._cards(pid)]
        finally:
            if front and prev is not None:
                time.sleep(FRONT_SETTLE)
                self._put_back(prev)
        return {"running": True, "cards": cards}

    def press(self, want_id, front=False, away=False, policy=APPROVAL_POLICY,
              expected_button=None):
        """Press the approving button on one card (identified by its card_id),
        re-walking the live tree. Approve-only, exactly the frozen rules; a
        failed, buttonless, or not-showing first attempt may be retried once
        with Muse in front when the caller allows fronting (a card can be
        absent from the unfronted tree yet answer at once once Muse is in
        front, the same reason a failed press can)."""
        pid = self.pid_of()
        if pid is None:
            return {"pressed": False, "button": None, "card_id": want_id,
                    "reason": "Muse app not running", "running": False}
        result, needs_front = self._press_attempt(pid, want_id, policy, expected_button)
        if needs_front and front:
            prev = self._bring_forward(pid)
            if prev is not None:
                time.sleep(FRONT_SETTLE)
            try:
                result, _ = self._press_attempt(pid, want_id, policy, expected_button)
            finally:
                if prev is not None:
                    time.sleep(FRONT_SETTLE)
                    self._put_back(prev)
        if result["pressed"]:
            self.log("ax press: pressed %r on %s card (away=%s)"
                     % (result["button"], result.get("type") or "Muse", away))
        else:
            self.log("ax press: not pressed (%s) for card %s (away=%s)"
                     % (result["reason"], want_id, away))
        return result

    def _press_attempt(self, pid, want_id, policy=APPROVAL_POLICY, expected_button=None):
        for entry, buttons in self._cards(pid, policy):
            if entry["card_id"] != want_id:
                continue
            base = {"button": None, "card_id": want_id, "type": entry["type"]}
            if entry["expired"]:
                return {**base, "pressed": False, "reason": "expired before Xod got to it"}, False
            chosen = entry["button"]
            if expected_button is not None and chosen != expected_button:
                return {**base, "pressed": False,
                        "reason": "approval policy choice changed; rescan required"}, False
            if chosen is None:
                return {**base, "pressed": False,
                        "reason": no_button_reason(entry["buttons"])}, len(buttons) == 0
            err = self.ax.perform(buttons[chosen], "AXPress")
            if err == 0:
                return {**base, "pressed": True, "button": chosen, "reason": ""}, False
            return {**base, "pressed": False, "button": chosen,
                    "reason": "approval outcome unknown: AXPress returned %d" % err}, False
        return {"pressed": False, "button": None, "card_id": want_id,
                "reason": "card not showing"}, True
