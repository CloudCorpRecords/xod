"""Short-lived receipts for interrupted, explicitly unsubmitted browser drafts.

Only store a tab identifier, chat message reference and fingerprints. Recover
values from the live page, never from a stored copy of the form.
"""
from contextlib import asynccontextmanager, closing
import asyncio
import hashlib
import json
import re
import time
from urllib.parse import urlsplit

from app.services import activity, storage, surface_policy

COMMAND = re.compile(r"(?:(?:please )?(?:continue|resume|finish) (?:my |the |that )?(?:browser )?draft)[.!]?", re.I)
TTL = 1800


def owner():
    value = activity.origin.get()
    return value[5:] if value.startswith("chat:") else ""


def load():
    session = owner()
    if not session:
        return None
    try:
        with closing(storage.get_db_connection()) as db:
            row = db.execute("SELECT receipt FROM browser_draft WHERE session=?", (session,)).fetchone()
        item = json.loads(row[0]) if row else None
        if not item or not 0 <= time.time() - item["ts"] <= TTL:
            return None
        message = storage.get_message(item["turn"])
        if not message or message["session_id"] != session or message["role"] != "user":
            return None
        return {**item, "goal": message["content"]}
    except Exception:
        return None


def immediate_resume():
    """Only the next user turn in this chat can implicitly select a draft."""
    from app.services import browser_choice, desktop_resume
    saved = load()
    current = activity.chat_turn.get()
    if not saved or not current:
        return None
    try:
        message = storage.get_message(current)
        if (message and desktop_resume.command(message["content"])
                and browser_choice.next_chat_turn(owner(), saved["turn"], current)):
            return saved
    except Exception:
        return None


def forget(tab=None):
    if not owner():
        return
    try:
        with closing(storage.get_db_connection()) as db, db:
            db.execute("DELETE FROM browser_draft WHERE session=? AND (? IS NULL OR tab=?)",
                       (owner(), tab, tab))
    except Exception:
        pass


def fingerprint(sb, goal, elements, text, targets, *, complete=False, blank=False, original_tab=None):
    """Demand the same positive identity, URL, labels, controls and visible text."""
    identity = surface_policy.extract_signed_in_identity(text)
    expected = surface_policy.expected_account_for(sb.current_url, {}, goal)
    if (not identity or not expected or identity.casefold() != expected.casefold()
            or not sb.active_tab_id
            or sb.claimed_tab_id != sb.active_tab_id or not elements or len(elements) > 16
            or urlsplit(sb.current_url).scheme not in ("https", "http")):
        return None
    controls, completed, empty = [], [], []
    labels, indices = set(), set()
    for element in elements:
        tag = element.get("tag")
        controls.append([element.get(k) for k in ("index", "tag", "type", "role", "label", "text",
                                                   "href", "value", "is_disabled")])
        if tag in ("a", "button"):
            continue
        label = element.get("label") or element.get("text") or ""
        idx = element.get("index")
        if (tag != "input" or element.get("type") not in (None, "", "text", "number")
                or not isinstance(idx, int) or not re.fullmatch(r"[\w -]{2,50}", label)
                or not re.search(r"\b" + re.escape(label) + r"\b", goal, re.I)
                or re.search(r"password|passcode|login|security|verification|otp|card|secret", label, re.I)):
            return None
        if label.casefold() in labels or idx in indices:
            return None
        labels.add(label.casefold())
        indices.add(idx)
        value = element.get("value")
        if value:
            if idx not in targets or not re.fullmatch(r"[\w.-]{1,60}", value):
                return None
            completed.append({"action": "type", "target": idx, "verified": "read-back", "status": "success",
                              "url": sb.current_url, "landing": f'field read back: "{label}" now = "{value}"',
                              "reasoning": f"Rechecked the existing {label} field without retyping it.",
                              "recovered": True, "verified_existing": True, "step_num": len(completed) + 1})
        else:
            empty.append(idx)
    if blank:
        if targets or complete or completed or not empty:
            return None
    elif bool(empty) == complete or not completed or sorted(targets) != sorted(s["target"] for s in completed):
        return None
    data = [sb.browser_mode, original_tab or sb.active_tab_id, sb.current_url, text, controls, goal]
    return hashlib.sha256(json.dumps(data, ensure_ascii=False).encode()).hexdigest(), completed, empty


# Same synchronous DOM check at observation, before focus, and after focus.
# This transient state stays out of the mission history and model messages.
DOM_STATE = r"""(linked=false) => {
    const inputs = __xodCollect('input:not([type=hidden]),textarea' + (linked ? ',select' : '')).map(hit => hit.el);
    const menu = e => e.tagName === 'SELECT';
    if (inputs.some(e => menu(e) && e.options.length > 300)) return null;
    const label = (e,l) => {
        if (!menu(e)) return l.innerText;
        const copy = l.cloneNode(true);
        copy.querySelectorAll('select').forEach(node => node.remove());
        return copy.textContent.trim();
    };
    if (inputs.length > 16 || inputs.some(e => e.type === 'password')) return null;
    return [location.href, __xodPageText(), inputs.map(e => [
        e.ownerDocument.URL, e.getAttribute('data-xod-idx'), e.id, e.name,
        linked && e.matches('input[role=combobox]') ? 'combobox' : e.type,
        menu(e) && e.multiple ? Array.from(e.selectedOptions,o=>o.value) : e.value, e.disabled, !!e.readOnly,
        e.getAttribute('aria-disabled'), e.getAttribute('aria-label'), e.getAttribute('aria-labelledby'),
        e.placeholder, e.title, Array.from(e.labels || [], l => label(e,l)),
        e.form && [e.form.id, e.form.name, e.form.action, e.form.method],
        ...(linked && e.matches('input[role=combobox]') ? [[e.type, e.getAttribute('aria-controls'),
            e.getAttribute('aria-expanded'), e.matches(':disabled')]] : []),
        ...(menu(e) ? [Array.from(e.options,o=>[o.label,o.value,
            o.matches(':disabled') || !!o.closest('[hidden],[aria-disabled=true]')])] : [])
    ])];
}"""


async def wait_for_open_menu(sb):
    from app.services.browser_sandbox import _JS_DEEP_QUERY_HELPERS
    probe = "(() => {" + _JS_DEEP_QUERY_HELPERS + r"""
        if (!document.hidden) return false;
        return __xodCollect('input[role=combobox][aria-expanded=true][aria-controls]').some(({el}) => {
            const list = el.getRootNode().getElementById(el.getAttribute('aria-controls'));
            return !list || list.getAttribute('aria-busy') === 'true' ||
                !list.querySelector('[role=option]');
        });
    })()"""
    deadline = asyncio.get_running_loop().time() + 3
    while asyncio.get_running_loop().time() < deadline:
        if (await sb.evaluate_js(probe)).get("result") is not True:
            break
        await asyncio.sleep(.1)


def display_value(value):
    return ", ".join(value) if isinstance(value, tuple) else value


def linked_fields(state, edits, written, *, diagnostic=None, resume_menu=None):
    """Bind every requested linked-draft field to the current DOM_STATE inventory."""
    if (not isinstance(state, list) or len(state) != 3 or not isinstance(state[2], list)
            or not isinstance(edits, dict) or not isinstance(written, dict)
            or not 1 <= len(edits) <= len(state[2]) <= 16 or not written.keys() <= edits.keys()):
        return None
    result = {}
    for field in state[2]:
        if (not isinstance(field, list) or len(field) < 15
                or len(field) != (16 if field[4] in ("select-one","select-multiple","combobox") else 15)
                or field[4] not in ("text", "number", "textarea", "select-one", "select-multiple", "combobox")
                or field[6] is not False or (field[7] is not False and field[4] != "combobox") or field[8] not in (None, "false")
                or field[10] or not isinstance(field[13], list)):
            return None
        if field[4] == "combobox":
            meta = field[15]
            if (not isinstance(meta, list) or len(meta) != 4 or meta[0] not in ("text","search")
                    or not isinstance(meta[1], str) or not re.fullmatch(r"\S+", meta[1])
                    or meta[2] not in ("false", "true") or meta[3] is not False):
                return None
        # A hidden or unobserved input has no numbered index. Never invent one
        # from the page order, a placeholder, or a partial label match.
        raw = field[1]
        if not isinstance(raw, str) or not re.fullmatch(r"[1-9][0-9]{0,8}", raw):
            return None
        index = int(raw)
        labels = [*field[13]]
        if field[9] is not None:
            labels.append(field[9])
        if not labels or any(not isinstance(label, str) for label in labels):
            return None
        names = {" ".join(label.split()).rstrip(":").strip().casefold() for label in labels}
        if len(names) != 1:
            return None
        name, = names
        if (not name or name in result or index in result.values()
                or re.search(r"password|passcode|login|security|verification|otp|card|secret", name)):
            return None
        if field[4] == "combobox" and meta[2] == "true":
            if name != resume_menu or name not in edits or name in written:
                return None
        result[name] = index
        if name not in edits:
            continue
        value = edits[name]
        expected = written.get(name, "")
        multiple = field[4]=="select-multiple"
        if isinstance(value,tuple) != multiple:
            return None
        if multiple or field[4] == "select-one":
            # Match the displayed option, never an internal code or substring.
            # Do this for every requested menu before the first draft edit.
            options = field[15]
            labels = value if multiple else (value,)
            if not labels or any(not isinstance(v,str) or not v.strip() for v in labels):
                return None
            if not isinstance(options, list) or any(
                    not isinstance(o,list) or len(o)!=3 or not isinstance(o[0],str)
                    or not isinstance(o[1],str) or type(o[2]) is not bool for o in options):
                return None
            codes = set()
            problem = None
            for choice in labels:
                hits = [o for o in options if o[0].casefold()==choice.casefold()]
                if len(hits)>1:
                    problem = "has multiple options with the requested name"
                elif not hits or hits[0][0]!=choice:
                    problem = "has no exact match for the requested option"
                elif hits[0][2]:
                    problem = "has the requested option disabled or hidden"
                elif not hits[0][1].strip() or sum(o[1]==hits[0][1] for o in options)!=1:
                    problem = "doesn't provide a unique value for that option"
                elif name not in written and field[5]:
                    problem = "already has a selection"
                if problem:
                    break
                codes.add(hits[0][1])
            if problem:
                if diagnostic is not None:
                    diagnostic["menu_issue"] = f"The {name} dropdown {problem}."
                return None
            if len(codes)!=len(labels):
                return None
            if multiple:
                expected = [o[1] for o in options if o[1] in codes] if name in written else []
            else:
                expected = hits[0][1] if name in written else ""
        if (not multiple and (not isinstance(value, str) or not value.strip())
                or (field[4] == "number" and not re.fullmatch(r"-?(?:[0-9]+(?:\.[0-9]+)?|\.[0-9]+)(?:[eE][+-]?[0-9]+)?", value))
                or (name in written and written[name] != value)
                or field[5] != expected):
            return None
    return result if edits.keys() <= result.keys() else None


def allow_replacement(guard, index, goal, value):
    """An explicit change on an unchanged prior tab can replace one named field."""
    if not isinstance(value,str) or not value.strip() or len(value)>200:
        return
    fields = guard["state"][2]
    if len(fields)!=1 or str(fields[0][1])!=str(index) or not fields[0][5]:
        return
    field = fields[0]
    labels = [field[9], *field[13]]
    for label in labels:
        name = " ".join((label or "").split()).rstrip(":")
        if not name or len(name)>80:
            continue
        instruction = (r"^(?:now[,\s]+)?(?:in|on|use|using)\s+(?:that (?:same )?|the same |this same )tab[,.:\s]+"
                       r"(?:please\s+)?(?:change|rename|set|update)\s+(?:the\s+)?"+re.escape(name)+
                       r"(?:\s+(?:name|field))?\s+to\s+")
        match = re.match(instruction,goal.strip(),re.I)
        escaped = re.escape(value)
        target = r'(?:"'+escaped+r'"|“'+escaped+r'”|'+escaped+r')'
        boundary = r'(?:[.!?]?$|(?:[,.;]\s+|\s+and\s+)(?:and\s+)?(?:save|leave|keep|show|report|tell|give|then|do|don)\b)'
        if match and re.match(target+boundary,goal.strip()[match.end():]):
            guard["replace"] = [str(index),value]
            return


def guard_script(guard):
    # No selector or index fallback on a page which has lost its original target.
    return r"""
        const expected = """ + json.dumps(guard["state"]) + r""";
        const replacement = """ + json.dumps(guard.get("replace")) + r""";
        const snapshot = """ + DOM_STATE + r""";
        const linked = """ + json.dumps(bool(guard.get("linked"))) + r""";
        const safe = () => {
            const validType = act === 'select' ? linked && (el.type === 'select-one' || el.type === 'select-multiple')
                : el.matches('input,textarea') && ['text','number','textarea'].includes(el.type);
            if (__xodIndex(targetIdx)?.el !== el || !validType || el.matches(':disabled')
                || (el.value !== '' && !(clear && replacement?.[0]===targetIdx && replacement[1]===val))
                || el.readOnly || el.getAttribute('aria-disabled') === 'true'
                || JSON.stringify(snapshot(linked)) !== JSON.stringify(expected)) return false;
            const r = viewportRect(hit.frames, el.getBoundingClientRect());
            return r && r.width > 3 && r.height > 3 && check('click',
                r.left + r.width / 2, r.top + r.height / 2);
        };
        const changed = {found:false, error:'Draft changed before entry.'};
        // A tab can be selected after the last Python-side account check.
        // Check here as well, in the same JS task as the actual value setter.
        const handedOff = () => """ + json.dumps(bool(guard.get("background_only"))) + r""" &&
            (document.visibilityState !== 'hidden' || document.hasFocus());
        const paused = {found:false, handoff:true, error:'Draft tab is no longer in the background.'};
        if (handedOff()) return paused;
        if (!safe()) return changed;
        el.focus();
        if (handedOff()) return paused;
        if (!check('focus') || !safe()) return changed;
    """


class DraftBatch:
    """One explicit model decision, executed one verified field at a time."""

    @classmethod
    def propose(cls, sb, goal, elements, text, options):
        if (not 2 <= len(options) <= 9 or not re.search(r"\bdraft\b", goal, re.I)
                or not re.search(r"\b(?:do not|don['’]t|never) submit\b|\bwithout submitting\b", goal, re.I)
                or any(o.get("action") != "type" or set(o) != {"action", "index", "text"}
                       or not re.fullmatch(r"[\w.-]{1,60}", o["text"]) for o in options)):
            return None
        snap = fingerprint(sb, goal, elements, text, [], blank=True)
        if not snap or snap[2] != [o["index"] for o in options]:
            return None
        return cls(snap[0], options)

    def __init__(self, digest, options):
        self.digest = digest
        self.pending = [o.copy() for o in options]
        self.written = {}
        self.started = time.monotonic()

    def advance(self):
        done = self.pending.pop(0)
        self.written[done["index"]] = done["text"]

    async def valid(self, sb, goal, *, guard=None):
        fresh = await sb.observe(max_results=70, draft_guard=guard)
        elements = fresh.get("elements") or []
        normalized = []
        for el in elements:
            if el.get("tag") == "input":
                if (el.get("value", "") != self.written.get(el.get("index"), "")
                        or el.get("is_disabled") or el.get("is_in_viewport") is False):
                    return False
                el = dict(el, value="")
            normalized.append(el)
        text = await sb._page_text_snapshot()
        if guard is not None and (not guard.get("state") or guard["state"][:2] != [sb.current_url, text]):
            return False
        snap = fingerprint(sb, goal, normalized, text, [], blank=True)
        return bool(snap and snap[0] == self.digest and 0 <= time.monotonic() - self.started <= 300)


async def completed_fields(sb, goal, steps, *, checkpoint=None):
    """Require stable, pinned observations matching the mission's verified writes."""
    from app.services.browser_choices import draft_receipt
    previous = None
    for _ in range(2):
        elements = (await sb.observe(max_results=70)).get("elements") or []
        fields = draft_receipt(goal, steps, elements, sb.current_url)
        if not fields or await sb._invalid_form_fields():
            return None
        targets = [el.get("index") for el in elements if el.get("tag") == "input"]
        snap = fingerprint(sb, goal, elements, await sb._page_text_snapshot(), targets, complete=True)
        if not snap or (previous and snap[0] != previous):
            return None
        previous = snap[0]
    if checkpoint is not None:
        checkpoint.update(tab=sb.active_tab_id, mode=sb.browser_mode, digest=previous, goal=goal,
                          mission=(sb.latest_mission or {}).get("mission_id"), fields=fields)
    return fields


@asynccontextmanager
async def export_guard(sb, checkpoint):
    """Re-pin the completed mission only during the final check and file write."""
    lock = sb._mission_lock
    if not checkpoint or not lock or lock.locked():
        yield False
        return
    async with lock:
        tab = checkpoint["tab"]
        mission = sb.latest_mission or {}
        if (not tab or sb.active_tab_id != tab or sb.browser_mode != checkpoint["mode"]
                or not checkpoint["mission"] or mission.get("mission_id") != checkpoint["mission"]
                or mission.get("status") != "completed" or sb.claimed_tab_id or sb.pending_submit
                or sb._mission_steers):
            yield False
            return
        claim = "export:" + checkpoint["mission"]
        try:
            fresh = {}
            try:
                pinned = await sb.claim_tab(tab, owner=claim)
                if pinned.get("success") and sb.claimed_tab_id == tab:
                    await completed_fields(sb, checkpoint["goal"], mission["steps"], checkpoint=fresh)
            except Exception:
                fresh = {}
            # Conflict recovery retains only metadata. Obtain values from the
            # still-open form after proving it matches the original fingerprint.
            fields = fresh.pop("fields", None)
            original = {k: v for k, v in checkpoint.items() if k != "fields"}
            if (fields and fresh == original and fields == checkpoint.get("fields", fields)
                    and sb.claimed_tab_id == tab and sb.claim_owner == claim
                    and not sb.pending_submit and not sb._mission_steers):
                yield fields
            else:
                yield False
        finally:
            if sb.claim_owner == claim:
                sb.release_tab_claim()


def _digest(value):
    return hashlib.sha256(json.dumps(value,ensure_ascii=False).encode()).hexdigest()


async def _restart_proof(sb, receipt, state):
    """Bind to a single browser-managed history entry without saving form data."""
    from app.services import browser_signin
    if (sb.browser_mode != "sandbox" or not state or not state[2]
            or state[0] != sb.current_url or sb.active_tab_id != sb.claimed_tab_id):
        return
    try:
        async with asyncio.timeout(3):
            profile = await browser_signin._profile(sb)
            if not profile:
                return
            keys = await browser_signin._entries(sb, receipt["tab"], state[0], True)
            if len(keys) == 1 and sb.claimed_tab_id == receipt["tab"]:
                receipt["restart"] = dict(port=sb.active_port(), url=_digest(state[0]),
                                          entry=browser_signin._entry_stamp(profile, keys[0]),
                                          form=_digest(state))
    except Exception:
        # The exact-tab checkpoint remains usable on older Chrome versions.
        return


async def resolve_tab(sb, receipt):
    """Find a restored tab only when the original target ID no longer exists."""
    from app.services import browser_signin
    proof = receipt.get("restart")
    if not proof or sb.browser_mode != "sandbox":
        return receipt
    if sb.active_port() != proof["port"]:
        return
    tabs = (await sb.manage_tabs("list")).get("tabs", [])
    if any(t.get("id") == receipt["tab"] for t in tabs):
        profile = await browser_signin._profile(sb)
        if profile:
            return dict(receipt, original_tab=receipt["tab"], profile=profile)
        return
    candidates = [t for t in tabs if t.get("type")=="page" and _digest(t.get("url"))==proof["url"]]
    if not candidates:
        return
    tab = await browser_signin._restored_tab(sb, candidates, candidates[0]["url"], proof["entry"], current=True)
    if tab:
        profile = await browser_signin._profile(sb)
        if profile:
            return dict(receipt,original_tab=receipt["tab"],tab=tab,profile=profile)


async def snapshot(sb, goal, steps, turn=None, *, complete=False):
    """An in-memory checkpoint scoped to one live, explicitly unsubmitted draft."""
    if (not re.search(r"\bdraft\b", goal, re.I)
            or not re.search(r"\b(?:do not|don['’]t|never) submit\b|\bwithout submitting\b", goal, re.I)):
        return None
    try:
        writes = {s["target"]: s for s in steps if s.get("url") == sb.current_url
                  and s.get("action") == "type" and s.get("verified") == "read-back" and s.get("status") == "success"}
        guard = {} if turn and sb.browser_mode=="sandbox" else None
        fresh = await sb.observe(max_results=70, **({"draft_guard":guard} if guard is not None else {}))
        snap = fingerprint(sb, goal, fresh.get("elements") or [], await sb._page_text_snapshot(), list(writes), complete=complete)
        if not snap or any(writes[s["target"]].get("landing") != s["landing"] for s in snap[1]):
            return None
        receipt = {"tab": sb.active_tab_id, "mode": sb.browser_mode, "turn": turn, "ts": time.time(),
                   "targets": list(writes), "digest": snap[0]}
        # Preserve only verified actions and constraint names for the final
        # review. No message body or draft value belongs in the checkpoint.
        verified = [s for s in steps if s.get("status")=="success"]
        opened = next((s for s in reversed(verified) if s.get("verified_mail_open")), None)
        previous = verified[0] if verified and verified[0].get("verified_existing") else {}
        checks = (opened or {}).get("mail_checks") or previous.get("prior_mail_checks")
        if checks:
            receipt["mail_checks"] = checks
            actions = [s["action"] for s in verified if not s.get("verified_existing")
                       and s.get("action") in ("navigate","type","click","open_tab","switch_tab","extract")]
            receipt["actions"] = (previous.get("prior_actions", []) + actions)[-16:]
        if guard:
            await _restart_proof(sb, receipt, guard.get("state"))
        return receipt
    except Exception:
        return None


async def capture(sb, goal, steps, turn):
    if not owner() or not turn:
        return None
    try:
        message = storage.get_message(turn)
        if not message or message["session_id"] != owner() or message["role"] != "user" or message["content"] != goal:
            return None
        receipt = await snapshot(sb, goal, steps, turn)
        if not receipt:
            return None
        with closing(storage.get_db_connection()) as db, db:
            db.execute("CREATE TABLE IF NOT EXISTS browser_draft(session TEXT PRIMARY KEY,tab TEXT,receipt TEXT)")
            db.execute("INSERT OR REPLACE INTO browser_draft VALUES(?,?,?)",
                       (owner(), sb.active_tab_id, json.dumps(receipt)))
            db.execute("DELETE FROM browser_draft WHERE session NOT IN "
                       "(SELECT session FROM browser_draft ORDER BY rowid DESC LIMIT 50)")
        return receipt
    except Exception:
        return None


async def validate(sb, goal, receipt, filled=None, *, complete=False, guard=None):
    try:
        if (not receipt or receipt["tab"] != sb.active_tab_id or receipt["mode"] != sb.browser_mode
                or not 0 <= time.time() - receipt["ts"] <= TTL):
            return None
        if receipt.get("original_tab") and guard is None:
            guard = {}
        fresh = await sb.observe(max_results=70, draft_guard=guard)
        elements = fresh.get("elements") or []
        if filled:
            idx, value = filled
            matches = [e for e in elements if e.get("index") == idx]
            if (len(matches) != 1 or idx in receipt["targets"] or not value
                    or matches[0].get("value") != value):
                return None
            # Compare all other fields, labels and account against the pre-write snapshot.
            elements = [dict(e, value="") if e.get("index") == idx else e for e in elements]
        text = await sb._page_text_snapshot()
        if guard is not None and (not guard.get("state") or guard["state"][:2] != [sb.current_url, text]):
            return None
        original = receipt.get("original_tab")
        if original:
            proof = receipt["restart"]
            state = guard["state"]
            if filled:
                fields = [f[:5]+[""]+f[6:] if f[1]==str(idx) and f[5]==value else f for f in state[2]]
                state = [*state[:2],fields]
            if _digest(state)!=proof["form"] or sb.active_port()!=proof["port"]:
                return None
            # Recheck the history entry after every inference call.
            from app.services import browser_signin
            async with asyncio.timeout(3):
                keys = await browser_signin._entries(sb,receipt["tab"],sb.current_url,True)
            if len(keys)!=1 or browser_signin._entry_stamp(receipt["profile"],keys[0])!=proof["entry"]:
                return None
        snap = fingerprint(sb, goal, elements, text, receipt["targets"], complete=complete, original_tab=original)
        if snap and snap[0] == receipt["digest"]:
            return snap
    except Exception:
        pass
    return None
