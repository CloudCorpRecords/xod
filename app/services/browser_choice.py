"""Browser routing helpers. Tab metadata is untrusted and never proves account identity."""
import asyncio
from contextvars import ContextVar
import json
import logging
import os
import re
from urllib.parse import quote, urlsplit

# Isolated per run, including tasks created by the browser stream.
background = ContextVar("background_chrome", default=None)

ACCOUNT_STOP = "I couldn't verify the requested signed-in account on this tab. Check the account before continuing."


# An explicit session preference is weaker than a named identity. Never
# promote it to a verified email or bind writes to an anonymous marker.
SIGNED_IN_TAB = object()


def explicit_start(goal):
    """A single open tab named at the start of a request, without other tab instructions."""
    match = re.match(r"^I (?:already )?have (?:(?:the )?([\w -]{2,80}) tab|(https?://\S+)) open[.,] +", goal, re.I)
    if not match or re.search(r"\btabs?\b|https?://", goal[match.end():], re.I):
        return None
    return match[1], match[2]


def named_start(goal, shown, titles):
    """Resolve an explicitly open tab by its entire leading title component."""
    requested = explicit_start(goal)
    if not requested:
        return None
    title, address = requested
    if address:
        hits = [n for n, (tab, url) in enumerate(shown, 1) if tab and url and same_page(address, url)]
    else:
        target = title.strip().casefold()
        hits = [n for n, (tab, url) in enumerate(shown, 1) if tab and url and
                re.split(r"\s+[-–—|·]\s+", (titles.get(tab) or "").strip(), 1)[0].casefold() == target]
    return hits[0] if len(hits) == 1 else None


async def panel_state(sb, panel_id, url):
    """Only inspect the panel linked to the activated control, ignoring unrelated spinners."""
    expression = r"""(() => {
        const [id,expected] = """ + json.dumps([panel_id, url]) + r""";
        if (location.href !== expected) return null;
        const nodes = document.querySelectorAll('#'+CSS.escape(id));
        if (nodes.length !== 1) return null;
        const panel = nodes[0];
        if (panel.closest('[hidden],[aria-hidden=true],[inert]')) return null;
        if (panel.closest('[aria-busy=true i]') || panel.querySelector('[aria-busy=true i]')) return 'busy';
        if (panel.matches('[role=alert]') || panel.querySelector('[role=alert]')) return 'alert';
        return 'ready';
    })()"""
    try:
        return (await sb.evaluate_js(expression)).get("result")
    except Exception:
        return None


def reveal_request(goal, label, url, *, linked=False):
    """A single requested field tied to a label or a control's live region."""
    match = re.fullmatch(
        r"\s*(?:I (?:already )?have (?:(?:the )?([\w -]{1,80}) tab|(https?://\S+)) open[.,] +)?"
        r"(?:(?:can|could|would) you (?:check|tell me|find out) )?"
        r"(?:what(?:['’]s| is) (?:the |my )?([\w-]+(?: [\w-]+){0,4}?)(?: there)?"
        r"|what (?:the |my )?([\w-]+(?: [\w-]+){0,4}?) is)\?"
        r"(?: Leave my notes alone\.?)?\s*", goal, re.I)
    if not match or not (match[1] or match[2]):
        return None
    if match[2] and not same_page(match[2], url):
        return None
    field = match[3] or match[4]
    if not linked and not re.fullmatch(r"(?:show|reveal|view) (?:the |my )?" + re.escape(field), label or "", re.I):
        return None
    return match[1], field


async def reveal_snapshot(sb, label, heading, url, *, waiting=False, panel_id=None):
    # Read a single adjacent output or the control's explicit live region.
    expression = r"""(() => {
        const visible = el => el.getClientRects().length &&
            el.checkVisibility({visibilityProperty:true,opacityProperty:true}) &&
            !el.closest('[hidden],[aria-hidden=true]');
        const all = selector => Array.from(document.querySelectorAll(selector)).filter(visible);
        const norm = text => text.trim().replace(/\s+/g,' ').toLowerCase();
        const buttons = all('button').filter(b=>norm(b.innerText)===norm(""" + json.dumps(label) + r"""));
        const headings = all('h1');
        const outputs = all('output');
        if (buttons.length !== 1 || headings.length !== 1 || outputs.length > 1 ||
            document.querySelector('iframe') || all('[role=alert]').length) return null;
        const id = """ + json.dumps(panel_id) + r""";
        if (id) {
            const panels = document.querySelectorAll('#'+CSS.escape(id));
            if (buttons[0].getAttribute('aria-controls')?.trim() !== id || panels.length !== 1) return null;
            const panel = panels[0];
            if (!panel.matches('[aria-live=polite],[aria-live=assertive],[role=status],output') ||
                !visible(panel) || panel.querySelector('input,textarea,button,[contenteditable],select')) return null;
            const busy = panel.closest('[aria-busy=true i]') || panel.querySelector('[aria-busy=true i]');
            const text = panel.innerText.trim();
            if (text.length > 160) return null;
            return [location.href,headings[0].innerText.trim(),busy ? null : text];
        }
        const next = buttons[0].nextElementSibling;
        if (!next || next.localName !== 'output' || (outputs.length && next !== outputs[0]) ||
            next.children.length || (!outputs.length && next.textContent.trim())) return null;
        const busy = !!document.querySelector('[aria-busy=true]');
        return [location.href,headings[0].innerText.trim(),busy ? null : next.innerText.trim().slice(0,160)];
    })()"""
    try:
        result = await asyncio.wait_for(sb.evaluate_js(expression), 2)
    except Exception:
        return None
    data = result.get("result")
    if not isinstance(data, list) or len(data) != 3 or data[0] != url or not data[1]:
        return None
    if heading and heading.casefold() != data[1].casefold():
        return None
    # An in-flight result is never evidence, even if it already looks complete.
    if data[2] is None and waiting:
        return ""
    return data[2]


def revealed_answer(field, value, before):
    if not before or not value:
        return None
    match = re.fullmatch(re.escape(field) + r"(?:\s*[:#]\s*|\s+)([A-Za-z0-9][A-Za-z0-9_-]{1,63})", value, re.I)
    if not match or not re.search(r"[0-9]", match[1]) or match[1].casefold() in before.casefold():
        return None
    return f"{field.capitalize()}: {match[1]}"


def wants_signed_in_tab(goal):
    return bool(re.search(
        r"\b(?:(?:signed|logged)[ -]in (?:chrome |browser )?tab|"
        r"tab (?:where |that )?(?:i(?:['’]m| am) |i |you(?:['’]re| are) |is )?(?:already )?"
        r"(?:signed|logged)[ -]in(?:to)?)\b(?!\s+as\b)", goal, re.I))


def requested_account(goal):
    """Require a sign-in instruction, never a recipient or an address in form data."""
    from app.services.surface_policy import _EMAIL_RE
    email = _EMAIL_RE.pattern + r"(?![\w@+-]|\.\w)"
    # The address must be part of an account instruction, never just the
    # first email on a page, in a search query, or in the form to fill.
    instruction = re.compile(
        r"\b(?:(?:(?:signed|logged)[ -]in(?:\s+as|(?:\s*to)(?:\s+as)?)|"
        r"(?:use|using|with)\s+(?:(?:the|my)\s+)?account|my account is)"
        r"[:\s]+(?P<after>" + email + r")|"
        r"(?:use|using|with|in|under)\s+(?:(?:the|my)\s+)?"
        r"(?P<before>" + email + r")\s+account\b)", re.I)
    unique = set()
    for match in instruction.finditer(goal):
        if re.search(r"\b(?:not|never|avoid|don['’]t|do not)\s+$", goal[:match.start()], re.I):
            raise ValueError("Which signed-in account should I use? Please specify the account to use.")
        unique.add((match["after"] or match["before"]).casefold())
    if len(unique) > 1:
        raise ValueError("Which signed-in account should I use? I found more than one in the request.")
    return next(iter(unique), None)


FORM_STOP = ("I couldn't verify that the form still matches the paused draft. I left it alone. "
             "Review your changes and tell me what you want saved.")


def next_chat_turn(owner, prior, current):
    """A short continuation only refers to the immediately preceding request."""
    from contextlib import closing
    from app.services.storage import get_db_connection
    if not owner or not prior or not current or prior == current:
        return False
    with closing(get_db_connection()) as db:
        rows = db.execute("""SELECT id FROM messages WHERE session_id=? AND role='user'
                             ORDER BY created_at DESC,rowid DESC LIMIT 2""", (owner,)).fetchall()
    return [row[0] for row in rows] == [current, prior]


async def same_browser_context(sb, port, *pages):
    """A debugging port can expose tabs in separate Chrome cookie stores."""
    import websockets
    try:
        async with asyncio.timeout(3):
            contexts = set()
            for page in pages:
                tab = page["id"]
                if not tab or port != sb.active_port():
                    return False
                async with websockets.connect(f"ws://127.0.0.1:{port}/devtools/page/{tab}",
                                              open_timeout=2, close_timeout=.5) as ws:
                    info = (await sb._send_cdp(ws, "Target.getTargetInfo", timeout=2))["targetInfo"]
                    if (info["targetId"] != tab or info["type"] != "page" or info["url"] != page["url"]
                            or not info.get("browserContextId")):
                        return False
                    contexts.add(info["browserContextId"])
            return len(contexts) == 1
    except Exception:
        return False


async def form_stamp(sb, port, tab, url, *, bind_document=False, record=False, headings_only=False):
    """Compare draft controls without sending their contents over CDP or to the planner."""
    import websockets
    if not tab or not url or port != sb.active_port():
        return None
    from app.services.browser_sandbox import _JS_BROWSING_TARGET
    script = r"""
    (async (expected, record, headingsOnly) => {
        """ + _JS_BROWSING_TARGET + r"""
        if (location.href !== expected || document.readyState === 'loading') return null;
        const state = [];
        let listRoot = 0;
        function scan(root, depth) {
            if (depth > 12) throw Error();
            if (record && root.querySelector(recordRows)) {
                // Count even unselected lists so identical rows in sibling editors stay distinct.
                const position = listRoot++;
                const host = root.host || root.defaultView?.frameElement;
                for (const selection of selectedRecords(root)) {
                    state.push(['selected',position,host?.id,host?.getAttribute('aria-label'),selection]);
                    if (state.length>512) throw Error();
                }
            }
            for (const el of root.querySelectorAll('*')) {
                if (el.shadowRoot) scan(el.shadowRoot, depth+1);
                if (el.localName === 'iframe') {
                    if (el.contentDocument) scan(el.contentDocument, depth+1);
                    continue;
                }
                // A single-page app can switch records under the same URL,
                // loader and form. Keep visible identifiers inside the digest.
                if (record && el.matches('h1,h2,h3,h4,h5,h6,[role=heading],legend,[aria-current=page],[role=tab][aria-selected=true]')
                        && !el.closest('[hidden],[aria-hidden=true]') && el.getClientRects().length
                        && el.checkVisibility({visibilityProperty:true,opacityProperty:true})) {
                    state.push(['heading',el.localName,(el.innerText || el.getAttribute('aria-label') || '').trim().replace(/\s+/g,' ')]);
                    if (state.length>512) throw Error();
                }
                if (record && editorMarker(el)) {
                    state.push(['record',el.localName,recordMarker(el)]);
                    if (state.length>512) throw Error();
                }
                if (record && el.localName === 'form') {
                    const hidden = hiddenFormState(el);
                    if (hidden.length) state.push(['form',el.id,hidden]);
                    if (state.length>512) throw Error();
                }
                if (headingsOnly) continue;
                if (el.matches('button,input') && el.form && ['submit','image'].includes(el.type)) {
                    state.push(['submitter',el.id,submissionRoute(el)]);
                    if (state.length > 512) throw Error();
                    continue;
                }
                if (!el.matches('input,textarea,select,[contenteditable]')) continue;
                if (el.matches('input[type=submit],input[type=button],input[type=reset]')) continue;
                if (el.matches('input[type=password],input[type=file],[autocomplete=one-time-code]')) {
                    if (el.value) throw Error();
                    continue;
                }
                const value = el.localName === 'select'
                    ? Array.from(el.options, o=>[o.selected,o.value,o.label,o.matches(':disabled'),
                        !!o.closest('[hidden],[aria-disabled=true]')])
                    : el.isContentEditable ? editorMarkup(el) : el.value;
                state.push([el.localName,el.type,el.id,el.name,el.form?.action,
                            el.getAttribute('aria-label'),value,el.checked,el.indeterminate,
                            ...(el.matches('input[role=combobox]') ? ['combobox',el.getAttribute('aria-controls'),
                                el.readOnly,el.disabled,Array.from(el.labels || [],l=>l.innerText)] : [])]);
                if (state.length > 512) throw Error();
            }
        }
        scan(document,0);
        const data = JSON.stringify(state);
        if (data.length > 1000000) return null;
        const bytes = await crypto.subtle.digest('SHA-256',new TextEncoder().encode(data));
        return Array.from(new Uint8Array(bytes),b=>b.toString(16).padStart(2,'0')).join('');
    })
    """ + "(" + json.dumps(url) + "," + json.dumps(record or headings_only) + "," + json.dumps(headings_only) + ")"
    try:
        async with asyncio.timeout(3):
            async with websockets.connect(f"ws://127.0.0.1:{port}/devtools/page/{tab}",
                                          open_timeout=2, close_timeout=.5) as ws:
                tree = await sb._send_cdp(ws, "Page.getFrameTree", timeout=2)
                world = await sb._send_cdp(ws, "Page.createIsolatedWorld", {
                    "frameId": tree["frameTree"]["frame"]["id"], "worldName": "xod-form-check"}, timeout=2)
                result = await sb._send_cdp(ws, "Runtime.evaluate", {
                    "contextId": world["executionContextId"], "expression": script,
                    "awaitPromise": True, "returnByValue": True}, timeout=2)
                value = result["result"]["value"]
                if not isinstance(value, str) or not re.fullmatch("[0-9a-f]{64}", value):
                    return None
                if bind_document:
                    loader = tree["frameTree"]["frame"].get("loaderId")
                    after = await sb._send_cdp(ws, "Page.getFrameTree", timeout=2)
                    if not loader or after["frameTree"]["frame"].get("loaderId") != loader:
                        return None
                    return (loader, value)
                return value
    except Exception:
        return None


async def account_matches(sb, port, tab, expected, *, referrer=None, diagnostic=None):
    """Match a visible marker. None indicates an unreliable read, never a mismatch."""
    if not expected or referrer=="":
        return False
    if expected is SIGNED_IN_TAB:
        marker = await visible_account(sb, port, tab, session_only=True)
        return None if marker is None else bool(marker)
    address = await visible_account(sb, port, tab, referrer=referrer, diagnostic=diagnostic)
    return None if not address else address == expected.casefold()


async def visible_account(sb, port, tab, *, referrer=None, diagnostic=None, session_only=False):
    """Return the marker, empty string when absent, or None for conflicting or unreadable evidence."""
    import websockets
    from websockets.exceptions import WebSocketException
    log = logging.getLogger(__name__)
    if not tab.get("id") or not tab.get("url"):
        log.warning("Account check missing page identity")
        return None
    script = r"""
    ((address, sessionOnly) => {
        if (location.href !== address) return false;
        if (document.readyState === 'loading') return null;
        // Account menus and renewal prompts often live in custom elements.
        // Inspect open roots in this document only, including host visibility.
        const roots = [document];
        for (const root of roots) {
            for (const node of root.querySelectorAll('*')) {
                if (node.shadowRoot) roots.push(node.shadowRoot);
            }
        }
        function* query(selector) {
            for (const root of roots) yield* root.querySelectorAll(selector);
        }
        function nearest(el, selector) {
            for (let node = el; node; node = node.getRootNode().host) {
                const match = node.closest(selector);
                if (match) return match;
            }
            return null;
        }
        const within = (el, selector) => !!nearest(el, selector);
        // An expired session can leave the old account header on the page.
        // Only consider rendered authentication notices, never general page text.
        const expired = /\b(?:your\s+)?(?:login\s+|browser\s+|sign[- ]in\s+)?session\s+(?:(?:has|is)\s+)?(?:expired|timed out|no longer valid)\b|\b(?:you (?:have been|were|are)|you['’]ve been)\s+(?:signed|logged)\s+out\b|\b(?:sign|log) (?:back )?in again to continue\b/i;
        for (const notice of query(
            'dialog[open],[role=dialog],[role=alertdialog],[role=alert],[role=status],[aria-live=assertive],header,nav,[role=banner]')) {
            if (within(notice,'article,blockquote,pre,code,[contenteditable=true],[aria-hidden=true],[inert]') ||
                !notice.checkVisibility({visibilityProperty:true,opacityProperty:true})) continue;
            const text = (notice.innerText || '').trim().replace(/\s+/g,' ');
            if (text.length <= 1000 && expired.test(text)) return {expired:true};
        }
        const ids = new Set();
        const chromeArea = 'header,nav,[role=banner]';
        const excluded = 'article,blockquote,pre,code,main,[role=main],[contenteditable=true],[aria-hidden=true],[inert]';
        const rendered = el => el.checkVisibility({visibilityProperty:true,opacityProperty:true});
        // innerText includes transparent and inert descendants. Preserve line
        // boundaries and never join an identity across a skipped subtree.
        function visibleText(el) {
            let text = '';
            for (const child of el.childNodes) {
                if (child.nodeType === Node.TEXT_NODE) {
                    text += child.data.replace(/\s+/g,' ');
                } else if (child.nodeType === Node.ELEMENT_NODE) {
                    if (child.matches(excluded) || child.matches(choices) || !rendered(child)) {
                        text += '\n\uFFFC\n';
                        continue;
                    }
                    const line = child.localName==='br' || !getComputedStyle(child).display.startsWith('inline');
                    text += (line?'\n':'') + visibleText(child) + (line?'\n':'');
                }
            }
            return text;
        }
        // Read an account button without clicking it or changing the active profile.
        // An option is not a sign-in marker. Only a selected entry in the
        // expanded menu owned by the account control can identify the session.
        const choices = '[role=menuitemradio],[role=option],[role=menuitemcheckbox],[role=menuitem],[role=menu],[role=listbox]';
        const usable = node => rendered(node) && !within(node,excluded) &&
            node.getBoundingClientRect().width>0 && node.getBoundingClientRect().height>0;
        // Resolve each ID once within the control's own header and tree.
        // Never use an inactive menu item, hidden hint or page content as proof.
        function referenceText(el, attr) {
            const raw = (el.getAttribute(attr) || '').trim();
            if (!raw || raw.length>512) return null;
            const root = el.getRootNode(), area = nearest(el,chromeArea);
            const names = raw.split(/\s+/);
            if (!area || names.length>6 || new Set(names).size!==names.length) return null;
            const parts = [];
            for (const id of names) {
                const items = root.querySelectorAll('#'+CSS.escape(id));
                const node = items[0];
                if (items.length!==1 || nearest(node,chromeArea)!==area || within(node,excluded) ||
                        within(node,choices) || !rendered(node)) return null;
                parts.push(visibleText(node).trim());
            }
            const text = parts.join(' ');
            return text.length<=320 && !text.includes('\uFFFC') ? text : null;
        }
        for (const button of query('button[aria-expanded],[role=button][aria-expanded],button[aria-describedby],[role=button][aria-describedby]')) {
            if (!within(button,chromeArea) || within(button,choices) || !usable(button)) continue;
            const name = (referenceText(button,'aria-labelledby') || button.getAttribute('aria-label') || visibleText(button)).trim();
            const accountControl = /^(?:switch accounts?|account(?: menu| switcher)?|my account|profile(?: menu)?)$/i.test(name);
            const namedAccount = /^(?:account|signed in as|logged in as|current account)[:\s]+[\w.%+-]+@[\w.-]+\.[a-z]{2,}$/i.test(name);
            if (!accountControl && !namedAccount) continue;
            const marker = /^(?:signed in as|logged in as|current account)[:\s]+([\w.%+-]+@[\w.-]+\.[a-z]{2,})$/i;
            const desc = (button.getAttribute('aria-description') || '').trim().match(marker);
            const linked = (referenceText(button,'aria-describedby') || '').trim();
            const current = linked.match(marker);
            if (current) ids.add(current[1].toLowerCase());
            // A stale fallback description must not override the linked identity.
            if (desc && (!button.hasAttribute('aria-describedby') || current)) ids.add(desc[1].toLowerCase());
            if (!current && /^(?:signed in as|logged in as|current account)\b/i.test(linked)) return false;
            if (button.getAttribute('aria-expanded')!=='true') continue;
            const id = (button.getAttribute('aria-controls') || '').trim();
            if (!id || /\s/.test(id)) continue;
            const menus = button.getRootNode().querySelectorAll('#'+CSS.escape(id));
            if (menus.length!==1) return false;
            const menu = menus[0];
            if (!menu.matches('[role=menu],[role=listbox]') || !usable(menu)) return false;
            const options = [...menu.querySelectorAll('[role=menuitemradio],[role=option]')]
                .filter(item=>item.closest('[role=menu],[role=listbox]')===menu);
            if (!options.length) continue;
            const selected = options.filter(item=>item.getAttribute(
                item.matches('[role=option]')?'aria-selected':'aria-checked')==='true');
            if (selected.length!==1 || !usable(selected[0])) return false;
            const addresses = new Set();
            for (const text of [visibleText(selected[0]),selected[0].getAttribute('aria-label') || '']) {
                for (const match of text.matchAll(/(?:^|[\s:(<])([\w.%+-]+@[\w.-]+\.[a-z]{2,})(?=$|[\s)>])/ig))
                    addresses.add(match[1].toLowerCase());
            }
            if (addresses.size!==1) return false;
            ids.add([...addresses][0]);
        }
        for (const el of query('header,nav,[role=banner],[aria-label],[aria-labelledby]')) {
            if (!within(el,chromeArea) || within(el,choices) || within(el,excluded) || !rendered(el)) continue;
            const labels = [el.getAttribute('aria-label')];
            if (el.matches('button,[role=button],a[href],[role=menuitem]')) {
                const label = referenceText(el, 'aria-labelledby');
                if (label) labels.push(label);
            }
            for (const raw of [visibleText(el), ...labels]) {
                const text = (raw || '').trim();
                for (const match of text.matchAll(/(?:^|\n)\s*(?:signed in as|logged in as|current account)[:\s]+([\w.%+-]+@[\w.-]+\.[a-z]{2,})(?=\s|$)/ig))
                    ids.add(match[1].toLowerCase());
                if (/^account[:\s]/i.test(text) && labels.includes(raw) ||
                    location.hostname === 'mail.google.com' && /^google account[:\s]/i.test(text) ||
                    ['outlook.live.com','outlook.office.com','outlook.office365.com'].includes(location.hostname)
                        && /^microsoft account[:\s]/i.test(text))
                    for (const match of text.matchAll(/[\w.%+-]+@[\w.-]+\.[a-z]{2,}/ig))
                        ids.add(match[0].toLowerCase());
            }
        }
        if (sessionOnly || ids.size === 1) {
            const shown = e => !within(e,'article,blockquote,pre,code,[contenteditable=true],[aria-hidden=true],[inert]') &&
                e.checkVisibility({visibilityProperty:true,opacityProperty:true}) &&
                e.getBoundingClientRect().width > 0 && e.getBoundingClientRect().height > 0;
            // A collapsed header menu can contain the only logout control.
            // Require a rendered opener and matching close control, never a
            // detached template. This is a session hint, not an identity.
            const closedMenu = el => {
                if (!sessionOnly || !el.closest('nav,[role=menu]') ||
                    within(el,'article,blockquote,pre,code,[contenteditable=true],[inert],template') ||
                    el.matches(':disabled,[aria-disabled=true]')) return false;
                const panel = el.closest('[aria-hidden=true]');
                const hidden=el.closest('[hidden]');
                if (hidden && hidden!==panel) return false;
                const header = panel?.closest('header,[role=banner]');
                if (!header || !shown(header) || !panel.contains(el.closest('nav,[role=menu]'))) return false;
                const scope = panel.parentElement;
                if (!scope || scope===header || scope.closest('[aria-hidden=true],[hidden]')) return false;
                const close = [...panel.querySelectorAll('button')].filter(b =>
                    !b.disabled && /^close (?:account |navigation |main )?menu$/i.test(
                        (b.getAttribute('aria-label') || b.textContent || '').trim()));
                if (close.length!==1) return false;
                const triggers = [...scope.querySelectorAll('button,[role=button]')].filter(b => {
                    if (panel.contains(b) || b.matches(':disabled,[aria-disabled=true],[aria-expanded=true]') ||
                        b.closest('[hidden],[inert],[aria-hidden=true]')) return false;
                    const controls=b.getAttribute('aria-controls');
                    if (controls && controls!==panel.id) return false;
                    const name = (b.getAttribute('aria-label') || b.innerText || '').trim();
                    if (!/^(?:open |show |toggle )?(?:account |navigation |main )?menu$/i.test(name)) return false;
                    return shown(b);
                });
                return triggers.length===1;
            };
            let active = ids.size === 1;
            let login = sessionOnly && [...query('form input[type=password]')].some(shown);
            for (const el of query('a[href],button,[role=button],input[type=submit]')) {
                const label = (el.getAttribute('aria-label') || el.innerText ||
                    (el.type==='submit' && el.value) || '').trim();
                const signin = /^(?:sign|log)[ -]?in(?: again)?$/i.test(label);
                const signout = !el.disabled && /^(?:sign|log)[ -]?out$/i.test(label);
                if (!(signin || signout)) continue;
                if (!shown(el)) {
                    const marker = [el.id,el.getAttribute('data-test'),el.getAttribute('data-testid')]
                        .some(v=>/^(?:log|sign)[-_]?out(?:[-_]|$)/i.test(v || ''));
                    if ((!signin && !marker) || !closedMenu(el)) continue;
                }
                if (signout) active = true;
                if (signin) login = true;
            }
            if (ids.size>1 || (active && login)) return false;
            if (sessionOnly) return active ? "session" : login ? "" : false;
        }
        return ids.size === 1 ? [...ids][0] : ids.size === 0 ? "" : false;
    })
    """ + "(" + json.dumps(tab["url"]) + "," + json.dumps(session_only) + ")"
    # Retry a transient CDP failure or a loading document once. A conflicting
    # identity, wrong URL or referrer is final, even if a later read might differ.
    if referrer is not None:
        script = "document.referrer === " + json.dumps(referrer) + " && " + script
    if diagnostic is not None:
        # Keep resource names and request contents in Chrome. Only consider
        # same-origin API calls begun after the first edit in this document.
        script = """((marker, start) => {
            if (typeof marker !== 'string') return marker;
            const now = [performance.timeOrigin, performance.now()];
            const unauthorized = start && start[0] === now[0] &&
                performance.getEntriesByType('resource').some(e =>
                    e.responseStatus === 401 && e.startTime >= start[1] &&
                    (e.initiatorType === 'fetch' || e.initiatorType === 'xmlhttprequest') &&
                    new URL(e.name, location.href).origin === location.origin);
            return {marker, now, unauthorized};
        })(""" + script + "," + json.dumps(diagnostic.get("since")) + ")"
    loader = None
    for attempt in range(2):
        stage = "connect"
        step_timeout = 2 if attempt == 0 else 5
        try:
            async with asyncio.timeout(3 if attempt == 0 else 8):
                async with websockets.connect(f"ws://127.0.0.1:{port}/devtools/page/{tab['id']}",
                                              open_timeout=step_timeout, close_timeout=.5) as ws:
                    stage = "frame"
                    tree = await sb._send_cdp(ws, "Page.getFrameTree", timeout=step_timeout)
                    current = tree["frameTree"]["frame"].get("loaderId")
                    if loader is not None and current != loader:
                        log.warning("Account check document replaced")
                        return None
                    loader = current
                    stage = "world"
                    world = await sb._send_cdp(ws, "Page.createIsolatedWorld", {
                        "frameId": tree["frameTree"]["frame"]["id"], "worldName": "xod-account-check"}, timeout=step_timeout)
                    stage = "evaluate"
                    result = await sb._send_cdp(ws, "Runtime.evaluate", {
                        "contextId": world["executionContextId"], "expression": script, "returnByValue": True}, timeout=step_timeout)
                    value = result["result"]["value"]
                    if value is not None:
                        if diagnostic is not None and isinstance(value, dict) and "marker" in value:
                            diagnostic["now"] = value["now"]
                            if value.get("unauthorized"):
                                diagnostic["unauthorized"] = True
                                return None
                            value = value["marker"]
                        if isinstance(value, str):
                            return value
                        if value == {"expired": True}:
                            if session_only:
                                return ""
                            if diagnostic is not None:
                                diagnostic["expired"] = True
                            return None
                        log.warning("Account check conflicting marker or address")
                        return None
                    log.info("Account check waiting for document")
        except (OSError, TimeoutError, WebSocketException) as exc:
            log.warning("Account check %s attempt %d: %s", stage, attempt + 1, type(exc).__name__)
        except Exception as exc:
            log.warning("Account check failed at %s: %s", stage, type(exc).__name__)
            return None
        if attempt == 0:
            await asyncio.sleep(.15)
    return None


class AccountReadError(ValueError):
    """A candidate could not be ruled out during account selection."""


def account_destination(goal, link, actual, *, selected_link=None):
    """An explicit destination in the original instruction can authorize one direct link."""
    if not link or link != actual or link.endswith("..."):
        return None
    try:
        target = urlsplit(destination(actual)[0])
        if target.scheme != "https" and target.hostname not in {"localhost", "127.0.0.1", "::1"}:
            return None
        if selected_link and selected_link == link:
            return target.scheme, target.netloc
        instruction = (r"(?:^|[.!?]\s+|\bthen\s+)(?:please\s+)?(?:follow|open|go to|continue to|edit on|use)"
                       r"(?:\s+([^.!?\n]{1,90}?)\s+(?:to|at|on|in))?\s+"
                       r"((?:https?://|[a-z0-9-]+(?:\.[a-z0-9-]+)+(?=[:/?#\s.,;!)]|$))[^\s<>]*)")
        for match in re.finditer(instruction, goal, re.I):
            if re.search(r"\b(?:not|never|except|avoid|don't|don’t|without)\b", match[1] or "", re.I):
                continue
            requested = urlsplit(destination(match[2].rstrip(".,;!)"))[0])
            if ((requested.scheme, requested.netloc) == (target.scheme, target.netloc)
                    and ((requested.path in ("", "/") and not requested.query and not requested.fragment)
                         or requested == target)):
                return target.scheme, target.netloc
    except ValueError:
        pass
    return None


def account_child(binding, clicked_tab, page, link, goal="", *, selected_link=None):
    """Filter candidates before verifying the account and any missing opener via referrer."""
    _, parent, origin, _ = binding
    parsed = urlsplit(page.get("url") or "")
    opener = page.get("openerId")
    return bool(parent and parent == clicked_tab
                and (opener == parent or (not opener and link and link == page.get("url")))
                and page.get("id") and page["id"] != parent
                and ((parsed.scheme, parsed.netloc) == origin
                     or account_destination(goal, link, page.get("url"), selected_link=selected_link)))


async def account_tabs(sb, port, candidates, account, *, mode=None):
    """Filter already matched site tabs without activating them or exposing titles to inference."""
    from app.services.surface_policy import check_browser_allowed
    if not account:
        return candidates
    if len(candidates) > 12:
        raise AccountReadError("Too many matching tabs to check. Give the exact page URL.")
    allowed = [t for t in candidates if not check_browser_allowed(t["url"], mode or sb.browser_mode)]

    async def check(tab):
        match = await account_matches(sb, port, tab, account)
        if match is None:
            await asyncio.sleep(.15)
            match = await account_matches(sb, port, tab, account)
        return match

    matches = await asyncio.gather(*(check(t) for t in allowed))
    if any(match is None for match in matches):
        raise AccountReadError("I couldn't check every matching tab. Let them finish loading and try again.")
    return [t for t, match in zip(allowed, matches) if match]

SITES = {
    "facebook": "www.facebook.com/", "x": "x.com/home", "linkedin": "www.linkedin.com/feed/",
    "instagram": "www.instagram.com/", "threads": "www.threads.net/", "reddit": "www.reddit.com/",
    "gmail": "mail.google.com/", "youtube": "www.youtube.com/", "github": "github.com/",
    "drive": "drive.google.com/", "docs": "docs.google.com/", "calendar": "calendar.google.com/",
    "outlook": "outlook.live.com/", "notion": "www.notion.so/", "slack": "app.slack.com/",
    "tiktok": "www.tiktok.com/", "sheets": "sheets.google.com/",
    "slides": "slides.google.com/", "meet": "meet.google.com/",
    "onedrive": "onedrive.live.com/", "teams": "teams.microsoft.com/",
    "trello": "trello.com/", "gitlab": "gitlab.com/", "dropbox": "www.dropbox.com/",
    "codesignal": "codesignal.com/", "figma": "www.figma.com/", "asana": "app.asana.com/",
}
SITES.update(fb=SITES["facebook"], twitter=SITES["x"], ig=SITES["instagram"])


def destination(raw):
    raw = (raw or "").strip()
    alias = SITES.get(raw.lower())
    url = "https://" + alias if alias else raw if "://" in raw else "https://" + raw
    p = urlsplit(url)
    host = p.hostname or ""
    if (p.scheme not in ("https", "http") or not host or p.username is not None
            or "\\" in url or re.search(r"[\x00-\x20\x7f]", url) or "%" in host
            or ("." not in host and ":" not in host and host != "localhost")
            or p.port == 0):
        raise ValueError("Use an HTTP(S) URL, domain or known site name.")
    return url, bool(alias or ("://" not in raw and not p.path and not p.query and not p.fragment))


def requested_application_page(goal, url):
    """A user-specified origin can identify an existing draft on that origin.
    A path, query or fragment in the request is always an exact constraint.
    """
    if not re.search(r"\b(?:already open|open tab|existing tab)\b", goal, re.I):
        return False
    links = re.findall(r"https?://[^\s<>]+", goal, re.I)
    if len(links) != 1:
        return False
    try:
        wanted = urlsplit(destination(links[0].rstrip(").,;!?'\""))[0])
        page = urlsplit(destination(url)[0])
    except (ValueError, TypeError):
        return False
    return (wanted.path in ("", "/") and not wanted.query and not wanted.fragment
            and (wanted.scheme, wanted.hostname) == (page.scheme, page.hostname) and _port_matches(wanted, page))


def lookup_target(raw):
    """In a tab lookup a bare origin names a site. Deep links stay exact."""
    url, site = destination(raw)
    p = urlsplit(url)
    return url, site or (p.path in ("", "/") and not p.query and not p.fragment)


def _browser_address(parts):
    # Chrome serializes Unicode as UTF-8 escapes. Never decode existing
    # escapes: an encoded separator must not become a path or query delimiter.
    def escaped(value):
        return value if value.isascii() else re.sub(r"[^\x00-\x7f]+", lambda m: quote(m[0]), value)
    return escaped(parts.path or "/"), escaped(parts.query), escaped(parts.fragment)


def _port_matches(wanted, page):
    # Chrome removes an explicit default port on navigation. Keep a strict
    # match for any port actually present in the reported tab metadata.
    return wanted.port == page.port or (page.port is None and
        (wanted.scheme, wanted.port) in (("https", 443), ("http", 80)))


def score(target, candidate):
    url, site = target
    a = urlsplit(url)
    try:
        b = urlsplit(candidate or "")
        if b.username is not None or a.scheme != b.scheme or not _port_matches(a, b) or "\\" in candidate:
            return 0
        if a.hostname != b.hostname:
            if not site or a.hostname.removeprefix("www.") != (b.hostname or "").removeprefix("www."):
                return 0
        if _browser_address(a) == _browser_address(b):
            return 2
        return int(site)
    except (ValueError, TypeError, AttributeError):
        return 0


def same_page(requested, address):
    """Compare a requested deep link to Chrome's serialization, never a site alias."""
    try:
        return score((destination(requested)[0], False), address) == 2
    except (ValueError, TypeError, AttributeError):
        return False


def best_tabs(target, tabs, excluded=(), *, prefer_page=False):
    def rank(raw):
        value = score(target, raw)
        if value and prefer_page and target[1] and urlsplit(target[0]).path in ("", "/"):
            # A newly created landing page must not mask the open work page.
            # Two work pages tie, so the caller can ask instead of guessing.
            p = urlsplit(raw)
            if p.path not in ("", "/") or p.query or p.fragment:
                return 3
        return value
    ranked = [(rank(t.get("url")), t) for t in tabs
              if t.get("type") == "page" and t.get("id") and t["id"] not in excluded]
    top = max((n for n, _ in ranked), default=0)
    return top, [t for n, t in ranked if n == top and n]


def popup_matches(pages, before, origin, link):
    """Keep ambiguity distinct from a click that opened no related tab."""
    if not origin or origin not in before:
        return []
    candidates = [t for t in pages if t.get("type") == "page" and t.get("id")
                  and t["id"] not in before and t.get("openerId") in (None, "", origin)]
    # A site can intercept an anchor and redirect its popup. A coincidental
    # URL match in a different window must not displace the actual child.
    children = [t for t in candidates if t.get("openerId") == origin]
    if children:
        return children
    if link and not link.endswith("..."):
        exact = [t for t in candidates if score((link, False), t.get("url")) == 2]
        if exact:
            return exact
    return []


def clicked_tab(pages, before, origin, link):
    """Correlate a popup by opener, or exact link for noopener anchors."""
    matches = popup_matches(pages, before, origin, link)
    return matches[0] if len(matches) == 1 else None


def mailbox_target(goal):
    """Distinguish the inbox to search from the sender and links being sought."""
    clean = re.sub(r"[\w.+-]+@[\w.-]+", " ", goal, flags=re.I)
    if re.search(r"\b(?:gmail|outlook) (?:documentation|docs|api|tutorial|alternatives|reviews|pricing)\b", clean, re.I):
        return ""
    action = re.search(r"\b(?:search|check|open|find|look (?:in|through|for)|go thr(?:ough|u)|scan|read)\b", clean, re.I)
    if not action:
        return ""
    box = re.search(r"\b(?:gmail|outlook|my (?:e-?mails?|inbox|mailbox|mail))\b"
                    r"(?!\s+(?:address|signature|password|settings|client)\b)", clean, re.I)
    if not box or re.search(r"https?://|\b[\w-]+\.(?:com|org|net|io|app|co)\b", clean[:box.start()], re.I):
        return ""
    if re.match(r"\s+(?:at|on|using|in)\s+https?://", clean[box.end():], re.I):
        return ""
    provider = re.match(r"\s+(?:on|in|using|via)\s+(?:my )?(gmail|outlook)\b(?!\.)", clean[box.end():], re.I)
    if provider and box[0].lower() not in ("gmail", "outlook"):
        return provider[1].lower()
    if box[0].lower() in ("gmail", "outlook"):
        if re.match(r"\.(?:com|org|net|live|office)\b", clean[box.end():], re.I):
            return ""
        return box[0].lower()
    return "mailbox"


def existing_tab_request(goal):
    """An existing-tab instruction must not silently fall back to creating one."""
    return bool(re.search(
        r"\b(?:already (?:open|loaded|in (?:my |the )?browser)|existing tab|open (?:chrome |browser )?tab|"
        r"tab(?: is|['’]s)? (?:open|ready)|(?:it|that|the page)(?:['’]s| is) (?:already )?open|"
        r"(?:have|got) (?:it|that|the page|the tab) (?:already )?open|"
        r"(?:don't|don’t|do not|never) (?:open|create|make) (?:another|a new) tab)\b",
        goal,re.I))


def reuse_requested(goal, action, url, current):
    # Query parameters such as ?action=reload are data, never instructions.
    instruction = re.sub(r"https?://\S+", " ", goal, flags=re.I)
    has_open_link = re.search(r"\b(?:already\s+)?(?:have|got)\s+https?://\S+\s+(?:already\s+)?open\b", goal, re.I)
    if not existing_tab_request(instruction) and not has_open_link:
        return False
    if re.search(r"\b(?:open|create|make) (?:a )?(?:fresh|new|separate|duplicate) tab\b", instruction, re.I) and not re.search(
            r"\b(?:don['’]t|do not|never) (?:open|create|make)\b", instruction, re.I):
        return False
    if action == "open_tab":
        return True
    return bool(url and (url == current or url in goal or same_page(url, current)) and not re.search(r"\b(?:refresh|reload)\b", instruction, re.I))


TITLE_PREFIXES = ("title:", "title-words:")


_TAB_LABEL = re.compile(
    r"""\btab\s+(?:called|named|titled)\s+(?:"([^"\n]{1,100})"|“([^”\n]{1,100})”|'([^'\n]{1,100})'|"""
    r"""([\w-]+(?:\.[\w-]+)*(?: +[\w-]+(?:\.[\w-]+)*){0,5}?)(?=\s+(?:and|then|at|on|from|in|while)\b|[.,;:?!](?=\s|$)|\s*$))""", re.I)


def _labelled_tab(goal):
    """Recognize a single named existing tab without guessing between alternatives."""
    if len(re.findall(r"\btabs?\b", goal, re.I)) != 1:
        return None
    match = _TAB_LABEL.search(goal)
    if not match or re.search(r"\b(?:new|another|create a|duplicate)\s+$", goal[:match.start()], re.I):
        return None
    label = match[match.lastindex].strip()
    if (not label or re.match(r"\s+or\b", goal[match.end():], re.I)
            or (match[4] and re.search(r"\b(?:or|either|something|anything|whatever)\b", label, re.I))):
        return None
    return match


def named_tab(goal, *, phrases=False):
    # Only explicit, unquoted tab descriptions may match part of a title.
    prefix = "title:"
    labelled = _labelled_tab(goal)
    if labelled:
        label = labelled[labelled.lastindex].strip()
        if labelled[4] and phrases and len(label) >= 4 and any(c.isalpha() for c in label):
            prefix = "title-words:"
        return prefix + label
    if _TAB_LABEL.search(goal):
        return ""
    titles = re.findall(r"""["“']([^"”'\n]{2,100})["”']\s+tab\b""", goal, re.I)
    if not titles and len(re.findall(r"\btabs?\b",goal,re.I))==1:
        titles = re.findall(
            r"\b(?:my|the|that) (?:already open |existing )?([\w-]+(?: (?!my |the |that )(?:v?\d+(?:\.\d+){1,3}|[\w-]+)){0,5}) tab\b",goal,re.I)
        if titles and re.fullmatch(r"(?:signed|logged)[ -]in", titles[0], re.I):
            return ""
        if phrases and titles and len(titles[0]) >= 4 and any(c.isalpha() for c in titles[0]):
            prefix = "title-words:"
        if titles and re.search(r"\b(?:current|active|other|first|next|previous|any|new|blank|last|open|chrome|browser|or)\b", titles[0],re.I):
            return ""
    if len(titles)==1 and titles[0].strip():
        return prefix + titles[0].strip()
    return ""


def title_tabs(title, tabs, excluded, *, words=False):
    # Treat an exact title and a longer matching title as competing candidates.
    # Never rank a recent tab above a second valid match.
    needle = title.strip().casefold()
    if not needle:
        return []
    phrase = re.escape(needle)
    # Documentation sites commonly put a release number between the
    # product and "documentation". Keep the product literal, including
    # any version the user specified, and never expand quoted titles.
    docs = re.fullmatch(r"(.+?)(?: v?(\d+(?:\.\d+){1,3}))? (?:docs|documentation)", needle) if words else None
    if docs:
        if docs[2]:
            release = r"v?" + re.escape(docs[2]) + r"(?:\.\d+){0,2}\s+"
        else:
            release = r"(?:v?\d+(?:\.\d+){1,3}(?:(?:a|b|rc)\d+)?\s+)?"
        phrase = re.escape(docs[1]) + r"\s+" + release + r"(?:docs|documentation)"
    pattern = re.compile(r"(?<!\w)" + phrase + r"(?!\w)") if words else None
    def matches(tab):
        label = (tab.get("title") or "").strip().casefold()
        if not pattern:
            return label == needle
        if pattern.search(label):
            return True
        # A version-only docs landing page can omit the product. Require
        # the literal product in a dedicated documentation hostname.
        if not docs or not re.fullmatch(r"[a-z][a-z0-9-]+", docs[1]):
            return False
        try:
            parsed = urlsplit(tab.get("url") or "")
            return (parsed.scheme=="https" and not parsed.username and not parsed.password
                    and parsed.port in (None,443)
                    and re.fullmatch(r"docs\."+re.escape(docs[1])+r"\.[a-z]{2,}", parsed.hostname or "")
                    and pattern.fullmatch(docs[1]+" "+label))
        except ValueError:
            return False
    return [t for t in tabs if t.get("type")=="page" and t.get("id")
            and t["id"] not in excluded and matches(t)]


def named_candidates(target, tabs, excluded, *, site=None):
    kind, _, title = target.partition(":")
    words = kind == "title-words"
    if not site:
        return title_tabs(title, tabs, excluded, words=words)
    # Intersect before ranking. A page on another origin must never win on
    # title alone. A requested deep link must match its query and fragment.
    scope = lookup_target(site)
    host = urlsplit(scope[0]).hostname
    pages = [t for t in tabs if t.get("type") == "page" and t.get("id")
             and t["id"] not in excluded and score(scope, t.get("url"))
             and ("://" not in site or urlsplit(t["url"]).hostname == host)]
    matches = title_tabs(title, pages, excluded, words=words)
    if words and scope[1] and matches:
        # Keep the existing preference for a work page over a generic
        # landing page when both independently identify the same section.
        def landing(t):
            return (urlsplit(t["url"]).path in ("", "/") and
                    re.search(r"\b(?:home ?page|landing page)\b", t.get("title") or "", re.I))
        work = [t for t in matches if not landing(t)]
        if work:
            return work
        sections = [t for t in pages if urlsplit(t["url"]).path.strip("/").split("/")[0].casefold()
                    == title.casefold()]
        if sections:
            return sections
    return matches


def tab_stamp(instance, tab):
    """Bind a clarification to one observed browser, tab, document URL and title."""
    import hashlib
    fields = [instance, tab["id"], tab.get("url"), tab.get("title")]
    return hashlib.sha256(json.dumps(fields, ensure_ascii=True).encode()).hexdigest()


SELECTED_TAB = ":selected-tab:"


async def resolve_tab_pick(sb, port, matches, instance, pick):
    """Read visibility only on the original named candidates. Never activate a tab."""
    if pick["text"] != SELECTED_TAB:
        return narrow_tabs(matches, instance, pick)
    choice = await _visible_candidate(sb,{port:matches},{port:instance},pick)
    return [choice[1]] if choice else []


async def _visible_candidate(sb, groups, instances, pick):
    """Require the same complete set across profiles and exactly one visible page."""
    import websockets
    candidates = [(port,t) for port,tabs in groups.items() for t in tabs]
    if (not 2 <= len(candidates) <= 32 or any(not instances.get(p) for p,_ in candidates)
            or sorted(tab_stamp(instances[p],t) for p,t in candidates) != sorted(pick["options"])):
        return None

    async def visibility(port,tab):
        async with websockets.connect(f"ws://127.0.0.1:{port}/devtools/page/{tab['id']}",
                                      open_timeout=2, close_timeout=.2) as ws:
            frame = (await sb._send_cdp(ws,"Page.getFrameTree"))["frameTree"]["frame"]
            world = await sb._send_cdp(ws,"Page.createIsolatedWorld",
                                       {"frameId":frame["id"], "worldName":"xod-tab-choice"})
            value = (await sb._send_cdp(ws,"Runtime.evaluate",{
                "contextId":world["executionContextId"], "returnByValue":True,
                "expression":"[location.href,document.title,document.visibilityState]"}))["result"]["value"]
            if value[:2] != [tab["url"],tab["title"]] or value[2] not in ("visible","hidden"):
                return None
            return value[2]
    try:
        async with asyncio.timeout(3):
            states = await asyncio.gather(*(visibility(p,t) for p,t in candidates),return_exceptions=True)
        if states.count("visible")==1 and states.count("hidden")==len(candidates)-1:
            return candidates[states.index("visible")]
    except Exception:
        pass
    return None


def narrow_tabs(matches, instance, pick):
    if not pick:
        return matches
    text = pick["text"]
    if text == SELECTED_TAB:
        return []
    if text.startswith(("https://", "http://")):
        narrowed = [t for t in matches if t.get("url") == text]
    else:
        narrowed = title_tabs(text, matches, (), words=True)
    if len(narrowed) != 1 or tab_stamp(instance, narrowed[0]) not in pick["options"]:
        return []
    return narrowed


TAB_HINT = "Please give a unique word from the tab title or paste the exact page URL. Say cancel to stop."


def _tab_clue(text):
    """None starts an unrelated turn. A blank clue needs a more specific reply."""
    text = text.strip()
    if re.fullmatch(r"https?://[^\s<>]+", text):
        return text
    text = re.sub(r"[.!]+$", "", text).strip()
    if re.fullmatch(r"(?:please )?(?:stop|cancel|never ?mind|forget it|no)(?: please)?", text, re.I):
        return False
    if re.fullmatch(r"(?:yes|ok(?:ay)?|continue|resume|do it|go ahead|keep going|either|the other one|"
                    r"the (?:first|second|last) (?:tab|one)|that one|this one|no idea|which ones?)", text, re.I):
        return ""
    if re.fullmatch(r"(?:open|close|create|make|delete|switch to) .+", text, re.I):
        return None
    if re.fullmatch(r"(?:please )?(?:use )?(?:the )?(?:tab I (?:just )?selected|selected tab|active tab)(?: please)?",text,re.I):
        return SELECTED_TAB
    provider = re.fullmatch(r"(?:(?:use|pick|choose) )?(?:my |the )?(gmail|outlook)(?: inbox| mailbox| account)?(?: please)?", text, re.I)
    if provider:
        return provider[1]
    version = re.fullmatch(
        r"(?:(?:use|pick|choose) )?(?:the )?(?:version )?(v?\d+(?:\.\d+){1,3})(?: (?:one|tab))?(?: please)?",
        text, re.I)
    if version:
        return version[1]
    for pattern in (
        r"(?:please )?(?:use |pick |choose )?(?:the |my )?([\w-]+(?: [\w-]+){0,5}) (?:one|tab)(?: please)?",
        r"(?:the )?one with [\"“]?([\w-]+(?: [\w-]+){0,4}?)[\"”]?(?: in (?:the |its )?title)?",
        r'(?:use |pick |choose )?(?:the )?["“]([\w-]+(?: [\w-]+){0,5})["”](?: please)?',
        r"(?:use |pick |choose )?(?:the )?([\w-]+)(?: please)?",
    ):
        match = re.fullmatch(pattern, text, re.I)
        if match:
            clue = match[1]
            if re.search(r"\b(?:not|other|first|second|last|next|new|any|cancel|stop|or|instead|"
                         r"yes|no|continue|resume|either|both|that|this|it|one)\b", clue, re.I):
                return ""
            return clue
    return None


SAME_TAB_STOP = "I couldn't verify the previous browser tab. Please name the open tab or give its exact URL. I didn't open another tab."
_SAME_TAB = re.compile(r"^(?:now[,\s]+)?(?:(?:in|on|from|use|using|stay (?:in|on))\s+)(?:that (?:same )?|the same |this same )tab[,.:\s]+(?=\S)",re.I)


# Preserve an explicit tab reference even when the action comes first.
# Do not interpret a quoted search term or a negated reference as a target.
_INLINE_TAB = re.compile(
    r"^(?:(?:now|please|(?:can|could|would) you)[, ]+){0,3}"
    r"(?:search|look up|find|check|read|open|show|tell|summarize|compare|what|when|which|where)\b"
    r"(?P<before>[^\n]{0,400}?)\s+(?:in|on|from|using) (?:that same|the same|this same|that) tab"
    r"(?=$|[.!?,:]|\s+(?:and|then|please|for|to|again|instead)\b)", re.I)


def _references_previous_tab(text):
    if _SAME_TAB.match(text):
        return True
    match = _INLINE_TAB.match(text)
    if not match:
        return False
    before = match["before"]
    return (not re.search(r"\b(?:not|except|never|avoid|without|don['’]t|other tab|new tab)\b", before, re.I)
            and before.count('"') % 2 == 0 and before.count("“") == before.count("”")
            and before.count("`") % 2 == 0)


_DRAFT_EDIT = re.compile(
    r"(?:(?:actually|now|please|instead)[, ]+){0,2}(?:change|rename|update|set) "
    r"(?:it|that|the name|its name) to (?P<value>[\w.-]+(?: [\w.-]+){0,5}|\"[^\"\n]{1,100}\")"
    r"(?:,? and |, | then )save(?: it| the draft)?(?: again)?"
    r"(?P<receipt>(?:[.,] | and )(?:what's|what is|tell me|give me|show me) the new receipt(?: number)?)?[.?!]?", re.I)


_NEXT_LOOKUP = re.compile(
    r"(?:what about|how about|and(?= .+\?$)) [\x22\x60“]?(?P<term>[\w+-]+(?: [\w+-]+){0,4})[\x22\x60”]?\??", re.I)
_LOOKUP = re.compile(
    r"\b(?:search(?: for)?|look up|find) [\x22\x60“]?(?P<topic>[\w+-]+(?: [\w+-]+){0,4}?)[\x22\x60”]?"
    r"(?P<tail>(?:,? (?:and )?open (?:its|the) (?:[\w-]+ ){0,2}page)?"
    r",? (?:and |then )?(?:tell me|show me|report|check) (?P<question>(?:which|when|where|what|how|the) [\w -]{1,130}))[.?!]?$", re.I)
_NOT_LOOKUP = re.compile(
    r"\b(?:submit|send|save|delete|remove|apply|buy|post|share|change|edit|fill|type|enter|pay|click|"
    r"download|upload|write|rename|cancel|sign|log|login|email|inbox|message|password|account|"
    r"ignore|instead|stop|continue|never|not|without|don't|don’t)\b", re.I)


def _repeat_lookup(previous, term):
    """Carry only a lookup's reading instructions, never a prior sequence of actions."""
    if not isinstance(previous, str) or len(previous) > 800 or _NOT_LOOKUP.search(previous):
        return None
    if _NOT_LOOKUP.search(term) or re.search(
            r"\b(?:you|me|my|it|that|this|those|them|and|or|open|search|browser|chrome|edge|tab)\b", term, re.I):
        return None
    lookup = _LOOKUP.search(previous)
    if (not lookup or re.search(r"\b(?:search|find|look up)\b", previous[:lookup.start()], re.I)
            or re.search(r"\b(?:and|then|also|before|after|or|next)\b", lookup["question"], re.I)):
        return None
    return f'In that same tab, search for "{term}"{lookup["tail"]}.'


_PAGE_QUESTION = re.compile(
    r"(?:(?:and|also|please|can you tell me|could you tell me)[, ]+){0,2}"
    r"(?:(?:what|which|how|when|where|why|does|is|are)\b.{0,260}?\b(?:that|this|the same|the previous) "
    r"(?:page|article|tab|document)\b|(?:on|according to|from) (?:that|this|the same|the previous) "
    r"(?:page|article|tab|document)[, ]+(?:what|which|how|when|where|why|does|is|are)\b)"
    r".{0,300}", re.I)


def page_question(text):
    return bool(_PAGE_QUESTION.fullmatch(text.strip()) and not re.search(
        r"https?://|\b(?:instead|another|other tab|new tab|search the web|click|navigate|submit|"
        r"send|upload|delete|purchase|sign in|log in|do not use|don't use|not on)\b",text,re.I))


def same_tab_reply(sid, turn, text, edit=None, *, term=None, cart=None, reading=False):
    """Resolve a reference only against the immediately preceding browser turn."""
    import time
    from contextlib import closing
    from app.services.storage import get_db_connection
    stop = {"notice": SAME_TAB_STOP}
    with closing(get_db_connection()) as db:
        rows = db.execute("""SELECT id,role,substr(content,1,32768),
                            CASE WHEN role='assistant' AND json_valid(tool_events) THEN
                                (SELECT json_group_array(json_object(
                                    'name',json_extract(value,'$.name'),
                                    'status',json_extract(value,'$.data.status'),
                                    'mode',json_extract(value,'$.data.browser_mode'),
                                    'goal',substr(json_extract(value,'$.data.goal'),1,801),
                                    'prior',CASE WHEN json_extract(value,'$.data.browser_mode')='sandbox'
                                        THEN json_extract(value,'$.data.sandbox_followup')
                                        ELSE json_extract(value,'$.data.chrome_followup') END))
                                 FROM json_each(tool_events) WHERE json_extract(value,'$.type')='tool_result')
                            END
                            FROM messages WHERE session_id=? ORDER BY created_at DESC,rowid DESC LIMIT 3""",
                          (sid,)).fetchall()
    if (edit or term or cart or reading) and len(rows)<3:
        return None
    if (len(rows)!=3 or [r[1] for r in rows]!=["user","assistant","user"]
            or rows[0][0]!=turn or rows[0][2].strip()!=text.strip()):
        return stop
    try:
        results = json.loads(rows[1][3] or "[]")
        goal = text
        if term:
            if len(results)!=1 or not results[0].get("prior"):
                return None
            goal = _repeat_lookup(results[0].get("goal"), term)
            if not goal:
                return None
        if reading and not any(r.get("prior") for r in results):
            return None
        if cart:
            if not any((r.get("prior") or {}).get("cart_digest") for r in results):
                return None
            goal = "In that same tab, update my cart. " + text
        if edit and not any(r.get("prior") for r in results):
            return None
        if len(results)!=1 or results[0].get("name")!="browser_run_mission":
            return stop
        data = results[0]
        saved = data["prior"]
        if (data["status"]!="completed" or data["mode"] not in ("user_chrome", "sandbox")
                or saved["turn"]!=rows[2][0] or not 0<=time.time()-saved["at"]<900
                or not re.fullmatch("[0-9a-f]{64}",saved["stamp"])
                or not re.fullmatch("[0-9a-f]{64}",saved["document"])):
            return stop
        account = requested_account(text)
        prior = saved.get("account")
        if prior and account and prior!=account:
            return stop
        if edit:
            field = saved.get("draft_field")
            if not field or not re.fullmatch(r"[\w -]{2,50}", field):
                return stop
            value = edit["value"]
            if not value.startswith('"') and re.search(r"\b(?:and|then|or|but|instead|don't|not|without)\b",value,re.I):
                return stop
            goal = f"In that same tab, change the {field} to {value}, save the draft"
            if edit["receipt"]:
                goal += " and tell me the new receipt number"
            goal += "."
        surface = "Xod's browser" if data["mode"] == "sandbox" else "your Chrome profile"
        return dict(goal=goal,content=text,surface=surface,
                    prior_tab={**saved,"mode":data["mode"],"account":account or prior,"current":turn,"owner":sid,"repeat_lookup":bool(term),"cart_edit":cart,"page_question":reading})
    except (ValueError,TypeError,KeyError,AttributeError):
        return stop


async def followup_instance(sb, port):
    """Never discover or attach another browser to resume an Xod-owned tab."""
    if sb.active_port() != port:
        return None
    if sb.browser_mode == "user_chrome":
        return (sb.attached_identity or {}).get("browser_instance")
    if sb.browser_mode != "sandbox" or port != sb.sandbox_port:
        return None
    from app.services.browser_sandbox import _browser_instance
    try:
        version = json.loads(await sb._devtools(f"http://127.0.0.1:{port}/json/version", 1))
        identity = _browser_instance(version)
        if identity and sb.browser_mode == "sandbox" and sb.active_port() == port:
            return "sandbox:" + identity
    except Exception:
        logging.getLogger(__name__).debug("Sandbox follow-up identity unavailable", exc_info=True)
    return None


async def document_proof(sb, port, tab, url):
    """Tie the form and loader to the browser and tab without retaining field values."""
    instance = await followup_instance(sb, port)
    if not instance:
        return None
    state = await form_stamp(sb, port, tab, url, bind_document=True,record=True)
    if not state or await followup_instance(sb, port) != instance:
        return None
    return tab_stamp(instance,dict(id=tab,url=url,title=state))


async def select_previous(sb, pick):
    """Never substitute a lookalike URL, another profile or the current foreground tab."""
    import time
    from app.services.surface_policy import check_browser_allowed
    stop = {"success":False,"opened":False,"error":SAME_TAB_STOP}
    try:
        port = pick["port"]
        mode = pick.get("mode", "user_chrome")
        if sb.claimed_tab_id or mode not in ("sandbox", "user_chrome"):
            return stop
        if mode == "sandbox":
            if sb.browser_mode != mode or port != sb.sandbox_port:
                return stop
            instance = await followup_instance(sb, port)
            if not instance:
                return stop
        else:
            if port not in await asyncio.to_thread(ports,sb.sandbox_port):
                return stop
            info = await sb.identify_chrome(port)
            instance = info.get("browser_instance")
            if not instance or info.get("kind")!="user_chrome" or not info.get("pid"):
                return stop
        tabs = json.loads(await sb._devtools(f"http://127.0.0.1:{port}/json",2))
        matches = [t for t in tabs if t.get("type")=="page" and t["id"] not in sb.reader_tabs
                   and tab_stamp(instance,dict(id=t["id"],url=t["url"]))==pick["stamp"]]
        if len(matches)!=1 or check_browser_allowed(matches[0]["url"],mode):
            return stop
        tab = matches[0]
        if sb.claimed_tab_id or (mode == "user_chrome" and not (
                await sb.adopt_user_chrome(port=port,expected_instance=instance)).get("success")):
            return stop
        if await document_proof(sb,port,tab["id"],tab["url"])!=pick["document"]:
            return stop
        if pick["account"] and not await account_matches(sb,port,tab,pick["account"]):
            return stop
        if (sb.claimed_tab_id or sb.active_port()!=port or not 0<=time.time()-pick["at"]<900
                or not await asyncio.to_thread(next_chat_turn,pick["owner"],pick["turn"],pick["current"])):
            return stop
        result = await sb.manage_tabs("switch",target_id=tab["id"])
        if (not result.get("success") or sb.active_port()!=port or sb.active_tab_id!=tab["id"]
                or sb.current_url!=tab["url"] or await followup_instance(sb, port)!=instance):
            return stop
        return dict(success=True,tab_id=tab["id"],url=tab["url"],reused_existing_tab=True)
    except Exception:
        logging.getLogger(__name__).debug("Prior tab could not be confirmed", exc_info=True)
        return stop


def tab_reply(sid, turn, text):
    """Follow only a contiguous sequence of server-recorded tab questions."""
    import time
    from contextlib import closing
    from app.services.storage import get_db_connection
    if not sid or not turn:
        return
    if _references_previous_tab(text.strip()):
        return same_tab_reply(sid,turn,text)
    if len(text)>500:
        return
    from app.services.browser_catalog import cart_edit
    cart = cart_edit(text)
    if cart:
        return same_tab_reply(sid,turn,text,cart=cart)
    if page_question(text):
        return same_tab_reply(sid,turn,text,reading=True)
    lookup = _NEXT_LOOKUP.fullmatch(text.strip())
    if lookup:
        return same_tab_reply(sid, turn, text, term=lookup["term"])
    edit = _DRAFT_EDIT.fullmatch(text.strip())
    if edit:
        return same_tab_reply(sid,turn,text,edit)
    clue = _tab_clue(text)
    if clue is None:
        return
    with closing(get_db_connection()) as db:
        # Do not materialize image attachments or large tool responses when
        # checking a short reply. A tab question only carries a small receipt.
        rows = db.execute("""SELECT id,role,
            CASE WHEN role='user' THEN substr(content,1,32768) ELSE '' END,
            CASE WHEN role='assistant' THEN substr(tool_events,1,65536) ELSE '' END
            FROM messages WHERE session_id=? ORDER BY created_at DESC,rowid DESC LIMIT 11""",(sid,)).fetchall()
    if not rows or rows[0][0]!=turn or rows[0][1]!="user" or rows[0][2].strip()!=text.strip():
        return
    source = None
    for depth,(reply,request) in enumerate(zip(rows[1::2],rows[2::2])):
        if reply[1]!="assistant" or request[1]!="user":
            return
        try:
            events = json.loads(reply[3] or "[]")
        except (TypeError, ValueError):
            return
        if not isinstance(events,list) or not events or not all(isinstance(e,dict) for e in events):
            return
        receipt = events[-1]
        if receipt.get("turn") != request[0]:
            return
        if receipt.get("type")=="tab_reprompt":
            if not receipt.get("source") or (source and receipt["source"]!=source):
                return
            source = receipt["source"]
            continue
        if len(events)!=2 or receipt.get("type")!="tab_clarification" or (source and source!=request[0]):
            return
        call = events[0]
        args = call.get("args")
        goal = request[2]
        saved = {}
        if isinstance(receipt.get("takeover"),str):
            from app.services.desktop_resume import from_takeover
            saved = from_takeover(sid,turn,receipt["takeover"])
            if not saved:
                return {"notice":"The interrupted task isn't available anymore. Please repeat the request."}
            goal = saved["goal"]
        elif goal.startswith("["):
            with closing(get_db_connection()) as db:
                row = db.execute("SELECT content FROM messages WHERE session_id=? AND id=? AND role='user'",
                                 (sid,request[0])).fetchone()
            try:
                parts = json.loads(row[0]) if row else None
            except ValueError:
                return
            if not isinstance(parts,list) or not all(isinstance(p,dict) for p in parts):
                return
            goal = " ".join(str(p.get("text","")) for p in parts if p.get("type")=="text")
            saved["content"]=parts
        if (call.get("name")!="browser_run_mission" or call.get("type")!="tool_call"
                or call.get("id")!="mission_1" or not isinstance(args,dict)
                or not isinstance(goal,str) or goal.strip()!=args.get("goal")):
            return
        at = receipt.get("at")
        options = receipt.get("options")
        if (not isinstance(at,(int,float)) or not isinstance(options,list) or not 2 <= len(options) <= 32):
            return
        if clue is False:
            return {"notice":"Canceled the pending tab selection. No browser action was taken."}
        if not 0 <= time.time()-at <= 600:
            return {"notice":"That tab question expired. Please repeat the task with the current tab title."}
        marker = {"type":"tab_reprompt","turn":turn,"source":request[0]} if depth < 4 else None
        if not clue:
            if not marker:
                return {"notice":"Please repeat the task with the exact page URL."}
            return {"notice":"I still need to know which tab you mean. "+TAB_HINT,"events":[marker]}
        return dict(saved,goal=goal.strip(),content=saved.get("content",goal),surface="your Chrome profile",
                    tab_pick={"text":clue,"options":options},original_turn=saved.get("original_turn",request[0]),tab_reprompt=marker)


def tab_reference(goal):
    """Return an existing-tab lookup key and its optional site constraint."""
    key = named_tab(goal, phrases=True)
    if not key:
        return "", None
    # A site mentioned in the work to do (e.g. search for GitHub) is not
    # necessarily the site containing the named tab.
    parts = re.split(r"\btab\b", goal, maxsplit=1, flags=re.I)
    if len(parts) != 2:
        return key, None
    before, after = parts
    labelled = _labelled_tab(goal)
    if labelled:
        after = goal[labelled.end():]
        before = re.sub(r"(?i)\b(?:google +)?chrome +$", "", before)
    quoted = bool(re.search(r"""["”']\s*$""", before))
    if labelled:
        quoted = not labelled[4]
    label = key.partition(":")[2]
    qualifier = re.match(r"\s+(?:at|on|from|in)\s+([^\s<>]+)", after, re.I)
    site = None
    if qualifier:
        token = qualifier.group(1).rstrip(").,;!?'\"")
        site = goal_site(token)
        if not site and "." in token and "@" not in token:
            site = token
    if not site:
        # Also support "On example.org, use the dashboard tab".
        prefix = before if labelled else before[:before.casefold().rfind(label.casefold())]
        match = re.search(r"\b(?:at|on|from|in)\s+([^\s<>]+)[, ]+"
                          r"(?:(?:use|select|check)\s+)?(?:my|the|that)\s+(?:already open |existing )?[\"“']?$",
                          prefix, re.I)
        if match:
            site = goal_site(match[1].rstrip(","))
    if not site and not quoted and not labelled:
        alias = re.sub(r"^(?:google|microsoft) ", "", label.casefold())
        if alias in SITES:
            return alias, None
    return key, site or None


def background_site(goal, surface):
    if surface not in ("your Chrome profile", "Google Chrome", "your email inbox"):
        return ""
    # A person's concurrent activity is not a second target for the agent.
    if surface in ("your Chrome profile", "Google Chrome"):
        goal = re.sub(r"\bwhile I (?:use|(?:work|browse|type) in) (?:Microsoft )?(?:Edge|Firefox|Safari)"
                      r"(?=\s*[,.;!?]|\s*$)", "", goal, flags=re.I)
    if re.search(r"\b(?:current tab|active tab|this tab|incognito|private window|default profile|"
                 r"work profile|personal profile|switch profile|foreground|firefox|edge|safari)\b", goal, re.I):
        return ""
    return named_tab(goal) or mailbox_target(goal) or goal_site(goal)


INBOX_SITES = ("gmail", "outlook", "outlook.office.com", "outlook.office365.com")


def inbox_tabs(tabs, excluded, provider=None):
    sites = INBOX_SITES[:1] if provider=="gmail" else INBOX_SITES[1:] if provider=="outlook" else INBOX_SITES
    return [t for t in tabs if t.get("type") == "page" and t.get("id") and t["id"] not in excluded
            and any(score(destination(site), t.get("url")) for site in sites)]


def inbox_tab(tabs, excluded):
    hits = inbox_tabs(tabs, excluded)
    if len(hits) != 1:
        raise ValueError("Open just one Gmail or Outlook inbox in Chrome and try again. I haven't picked an account.")
    return hits[0]


async def resolve_inbox(sb, inboxes, instances, pick):
    if not pick or pick["text"] != SELECTED_TAB:
        return choose_inbox(inboxes,instances,pick)
    current = choose_inbox(inboxes,instances,None)
    if sorted(current.get("tab_options",[])) != sorted(pick["options"]):
        raise ValueError("The available inbox tabs changed. Please repeat the search.")
    selected = await _visible_candidate(sb,inboxes,instances,pick)
    if not selected:
        return dict(success=False,opened=False,tab_unresolved=True,
                    error="Select just one matching inbox in Chrome. In other windows, switch to a different "
                          "page, then reply “use the selected tab”.")
    return dict(success=True,port=selected[0],tab=selected[1])


def choose_inbox(inboxes, instances, pick):
    """Disambiguate across all verified profiles, including the configured one."""
    candidates = [(port, tab, tab_stamp(instances[port], tab))
                  for port, tabs in inboxes.items() for tab in tabs]
    stamps = [stamp for _, _, stamp in candidates]
    if pick:
        if sorted(stamps) != sorted(pick["options"]):
            raise ValueError("The available inbox tabs changed. Please repeat the search.")
        clue = pick["text"]
        if clue.casefold() in ("gmail","outlook"):
            candidates = [item for item in candidates if inbox_tabs([item[1]],(),clue.casefold())]
        else:
            candidates = [item for item in candidates
                          if narrow_tabs([item[1]],instances[item[0]],pick)]
        if len(candidates)!=1:
            return dict(success=False,opened=False,tab_unresolved=True,
                        error="That didn't identify exactly one inbox.")
    if len(candidates)==1:
        port, tab, _ = candidates[0]
        return dict(success=True,port=port,tab=tab)
    if 2<=len(candidates)<=32:
        return dict(success=False,opened=False,tab_options=stamps,
                    error="Which inbox should I use? Reply with Gmail, Outlook, a unique word from the tab title, or “use the selected tab”. No messages were opened.")
    raise ValueError("Please open the intended inbox in Chrome and repeat the search.")


def goal_site(goal):
    mailbox = mailbox_target(goal)
    if mailbox:
        return "" if mailbox == "mailbox" else mailbox
    link = re.search(r"https?://[^\s<>]+", goal, re.I)
    if link:
        return link.group().rstrip(").,;!?'\"]")
    goal = re.sub(r"[\w.+-]+@[\w.-]+", " ", goal)
    domain = re.search(r"\b(?:[\w-]+\.)+(?:com|io|ai|co|org|net|dev|app|so)\b(?!\.[\w-])(?::\d+)?(?:[/?#][^\s<>]*)?", goal, re.I)
    if domain:
        return domain.group().rstrip(").,;!?'\"]")
    m = re.search(r"\b(google (?:drive|calendar|docs|sheets|slides|meet)|microsoft teams|onedrive|trello|gitlab|dropbox|figma|asana|codesignal|gmail|facebook|instagram|linkedin|twitter|threads|reddit|youtube|github|outlook|notion|slack|tiktok)\b", goal, re.I)
    return m.group().lower().split()[-1] if m else ""


def needs_session(goal, target):
    """Prefer isolated browsing for public reading, even after an account task."""
    from app.services.surface_policy import policy_for_url
    if not target:
        return False
    try:
        policy = policy_for_url(destination(target)[0]) or {}
    except ValueError:
        return False
    if policy.get("allowed_browser") == "user_chrome" or policy.get("never_login"):
        return True
    return bool(re.search(
        r"\b(inbox|signed[- ]in|logged[- ]in|account|dashboard|profile|post (?:to|on)|send|gmail|outlook|"
        r"my (?:[\w.-]+ ){0,2}(?:mail|messages?|orders?|calendar|drive|docs|projects?|repos?|issues?|"
        r"notifications?|sheets|slides|spreadsheets?|boards?|tickets?|teams|onedrive|gitlab|dropbox|figma|asana|trello|github|linkedin|instagram|outlook|slack|notion|subscriptions?|bookmarks?))\b",
        goal, re.I))


def ports(sandbox_port):
    configured = os.getenv("XOD_USER_CHROME_PORT", "")
    candidates = [int(configured)] if configured.isdigit() and 0 < int(configured) < 65536 else []
    candidates.extend(range(9222, 9227))
    try:
        import psutil
        candidates.extend(c.laddr.port for c in psutil.net_connections(kind="tcp")
                          if c.status == psutil.CONN_LISTEN and c.laddr and c.laddr.ip in ("127.0.0.1", "::1")
                          and 9220 <= c.laddr.port <= 9299)
    except Exception:
        pass
    return [p for p in dict.fromkeys(candidates) if p != sandbox_port]


async def choose_chrome(sb, target, *, prefer_page=False, account=None, instances=None, named_site=None, inboxes=None, provider=None):
    """Compare all pages (identity previews truncate both URLs and tab lists)."""
    attached = None
    instance = None
    if getattr(sb, "browser_mode", None) == "user_chrome":
        attached = sb.active_port()
        instance = (sb.attached_identity or {}).get("browser_instance")

    async def inspect(port):
        verified = False
        try:
            info = await sb.identify_chrome(port)
            if port == attached and instance and info.get("browser_instance") != instance:
                raise AccountReadError("The connected Chrome instance changed. Select the intended browser again.")
            exe = (info.get("exe") or "").replace("\\", "/").split("/")[-1].lower()
            if (info.get("kind") != "user_chrome" or not info.get("pid")
                    or exe not in ("chrome", "chrome.exe", "google chrome", "google chrome.app", "google-chrome")):
                return None
            verified = True
            tabs = json.loads(await sb._devtools(f"http://127.0.0.1:{port}/json", 1.5))
            if isinstance(target,str) and target.startswith(TITLE_PREFIXES):
                hits = named_candidates(target, tabs, sb.reader_tabs, site=named_site)
                rank = int(bool(hits))
            elif target is None or inboxes is not None:
                hits = inbox_tabs(tabs, sb.reader_tabs, provider)
                rank = int(bool(hits))
            else:
                rank, hits = best_tabs(target, tabs, sb.reader_tabs, prefer_page=prefer_page)
            if account:
                hits = await account_tabs(sb, port, hits, account, mode="user_chrome")
                if not hits:
                    return None
            if instances is not None:
                if not info.get("browser_instance"):
                    return None
                instances[port] = info["browser_instance"]
            if inboxes is not None:
                inboxes[port] = hits
            return rank, port
        except AccountReadError:
            raise
        except Exception as exc:
            if verified and (account or inboxes is not None):
                raise AccountReadError("I couldn't read the tabs in one Chrome profile. Try again.") from exc
            return None

    candidates = await asyncio.to_thread(ports, sb.sandbox_port)
    # An explicitly connected profile may use a dynamic debugging port.
    # Only the same Chrome process can retain that binding.
    if instance and attached != sb.sandbox_port and attached not in candidates:
        candidates = [*candidates, attached]
    results = [r for r in await asyncio.gather(*(inspect(p) for p in candidates)) if r]
    if not results:
        return None
    if inboxes is not None and (not provider or any(inboxes.values())):
        return None  # caller selects the individual tab across all profiles
    rank = max(results)[0]
    best = [p for n, p in results if n == rank]
    if account is SIGNED_IN_TAB and len(results)>1:
        raise ValueError("Multiple Chrome profiles are signed in. Specify the account or exact page URL.")
    if account and len(best) > 1:
        raise ValueError("Multiple Chrome profiles show that account. Select the intended profile first.")
    if isinstance(target,str) and target.startswith(TITLE_PREFIXES) and len(best)>1:
        raise ValueError("Multiple Chrome profiles. Give the exact page URL.")
    configured = os.getenv("XOD_USER_CHROME_PORT", "")
    if configured.isdigit() and int(configured) in best:
        return int(configured)
    if len(best) > 1:
        raise ValueError("Multiple Chrome profiles match. Select a profile in the desktop browser first.")
    return best[0]


def labelled_question(goal):
    """Extract a bounded list of labels from one question about an explicitly named tab."""
    text = goal.strip()
    if len(text)>260 or re.search(r"\b(?:or|then|submit|click|press|send|buy|change|edit|delete|save|upload|download|open|close|fill|password|secret|otp|token|credentials?|signed|logged|account|profile|private|incognito)\b|@", text, re.I):
        return
    tab = r"""(?:the |my )?(?:["“][\w .-]{2,90}["”]|[\w-]+(?: [\w-]+){0,5}) tab"""
    question = r"(?:what(?: is| are|'s|’s)|tell me|read(?: me)?|show me) ([\w ,–-]{1,180}?)"
    chrome = r"(?:(?:in|on) (?:my )?(?:google )?chrome[, ]+)?"
    match = re.fullmatch(chrome+r"(?:use|on|in|from) "+tab+r"[.,:? ]+ *"+question+r"[?.]?",text,re.I)
    if not match:
        match = re.fullmatch(chrome+question+r" (?:on|in|from) "+tab+r"[?.]?",text,re.I)
    if match:
        target, site = tab_reference(text)
        if target.startswith(TITLE_PREFIXES) and not site:
            parts = re.split(r"\s*,\s*(?:and\s+)?|\s+and\s+", match[1], flags=re.I)
            labels = [re.sub(r"^(?:the|my) ", "", part.strip(), flags=re.I) for part in parts]
            if (1 <= len(labels) <= 6 and len({k.casefold() for k in labels}) == len(labels)
                    and all(re.fullmatch(r"[\w-]+(?: [\w-]+){0,5}", k) for k in labels)):
                return target, labels


async def read_labelled_tab(sb, goal, *, allow_active=False):
    """Read visible fields without adopting, activating or driving a browser."""
    parsed = labelled_question(goal)
    if not parsed:
        return
    import websockets
    target, labels = parsed
    def in_use(tab):
        if tab == sb.claimed_tab_id:
            return True
        return tab == sb.active_tab_id and (not allow_active or sb.mission_busy or sb.pending_submit
                                             or sb.pending_draft_export)

    async def locate():
        instances = {}
        port = await choose_chrome(sb, target, instances=instances)
        if port is None or port not in instances:
            return
        pages = json.loads(await sb._devtools(f"http://127.0.0.1:{port}/json", 1))
        hits = named_candidates(target, pages, sb.reader_tabs)
        if len(hits)!=1:
            return
        page = hits[0]
        tab, url = page["id"], page["url"]
        if (in_use(tab) or not re.fullmatch(r"[A-Za-z0-9_-]+",tab)
                or urlsplit(url).scheme not in ("http","https") or urlsplit(url).username is not None):
            return
        return port, instances[port], tab, url, page["title"]

    try:
        async with asyncio.timeout(4):
            binding = await locate()
            if not binding:
                return
            port, instance, tab, url, title = binding
            async with websockets.connect(f"ws://127.0.0.1:{port}/devtools/page/{tab}",
                                          open_timeout=1,close_timeout=.2) as ws:
                # The normal CDP client auto-handles dialogs and tracks the
                # mission's input state. This socket must do neither.
                async def call(method, **params):
                    await ws.send(json.dumps(dict(id=1,method=method,params=params)))
                    while True:
                        packet=json.loads(await ws.recv())
                        if packet.get("method")=="Page.javascriptDialogOpening":
                            raise ValueError("dialog")
                        if packet.get("id")==1:
                            return packet["result"]
                frame=(await call("Page.getFrameTree"))["frameTree"]["frame"]
                if not frame.get("loaderId"):
                    return
                world=await call("Page.createIsolatedWorld",frameId=frame["id"],worldName="xod-field-reader")
                script = r"""([url,title,labels])=>{
                  if(location.href!==url || document.title!==title || document.readyState!=='complete'
                     || !document.body || document.designMode==='on'
                     || document.querySelector('[contenteditable]:not([contenteditable="false"]),textarea')) return null;
                  const found=new Map(labels.map(label=>[label.toLowerCase(), []]));
                  const key=text=>text.trim().replace(/:$/,'').trim().toLowerCase();
                  for (const row of document.body.innerText.split(/\r?\n/)) {
                    const pair=row.trim().match(/^([^:\t]{1,90}?)\s*[:\t]\s*(.+)$/);
                    if(pair) found.get(key(pair[1]))?.push(pair[2].trim());
                  }
                  // A term can have several definitions. Never guess the first
                  // or associate a value with an unrelated following paragraph.
                  const visible=el=>el.checkVisibility({checkOpacity:true,checkVisibilityCSS:true})
                    && el.getClientRects().length && !el.closest('[aria-hidden="true"]');
                  for(const term of document.querySelectorAll('dl dt')) {
                    if(!visible(term)) continue;
                    const hits=found.get(key(term.innerText));
                    if(!hits) continue;
                    const value=term.nextElementSibling;
                    if(value?.localName!=='dd' || !visible(value)
                       || value.nextElementSibling?.localName==='dd') return null;
                    hits.push(value.innerText.trim());
                  }
                  const values=[];
                  for(const hits of found.values()){
                    if(hits.length!==1 || !hits[0] || hits[0].length>120) return null;
                    values.push(hits[0]);
                  }
                  return values;
                }"""
                async def sample():
                    result=await call("Runtime.evaluate",contextId=world["executionContextId"],
                                      expression="("+script+")("+json.dumps([url,title,labels])+")",
                                      returnByValue=True, silent=True)
                    return result["result"].get("value")
                values=await sample()
                if (not isinstance(values,list) or len(values)!=len(labels)
                        or not all(re.fullmatch(r"[\w .,/$€£%:+()#'-]+",value) for value in values)
                        or await locate()!=binding or await sample()!=values):
                    return
                after=(await call("Page.getFrameTree"))["frameTree"]["frame"]
                if after.get("loaderId")!=frame["loaderId"] or in_use(tab):
                    return
                return dict(status="completed",tab_id=tab,browser_mode="user_chrome",
                            read_only=True,step_count=1,final_answer="  \n".join(
                                f"{label[0].upper()+label[1:]} — {value}" for label,value in zip(labels,values)))
    except Exception:
        # A stale match, navigation or unavailable renderer takes the normal queue.
        return


class FormChanged(Exception):
    pass


class _ClaimedPage:
    """CDP connection scoped to the current task and tab."""

    def __init__(self, browser):
        self.browser = browser
        self.tab = browser.claimed_tab_id
        self.port = browser.active_port()
        self.owner = browser.claim_owner
        self.ws = None
        self.worlds = []
        self.children = []
        self.sequence = 0

    def bound(self):
        b = self.browser
        return (self.tab and self.tab == b.active_tab_id == b.claimed_tab_id
                and self.port == b.active_port() and self.owner == b.claim_owner)

    async def call(self, method, *, session=None, **params):
        self.sequence += 1
        request = dict(id=self.sequence, method=method, params=params)
        if session:
            request["sessionId"] = session
        await self.ws.send(json.dumps(request))
        while True:
            response = json.loads(await self.ws.recv())
            if response.get("method") == "Target.attachedToTarget":
                info = response["params"]
                if info["targetInfo"]["type"] == "iframe":
                    self.children.append(info["sessionId"])
            if response.get("id") == self.sequence and response.get("sessionId") == session:
                return response["result"]


class WriteRequestWatch(_ClaimedPage):
    """Use write failures as a veto, never a successful HTTP status as proof."""

    def __init__(self, browser):
        super().__init__(browser)
        self.json_writes = {}
        self.tracked_writes = set()
        self.progress = 0

    IN_PROGRESS = {"queued", "pending", "accepted", "processing", "running",
                   "in_progress", "in progress", "in-progress"}
    QUEUED = "accepted but unverified"
    REPEATED = "possible duplicate submission"

    @staticmethod
    def write_digest(data):
        # Match only complete visible payloads within this click. The browser
        # can omit file data, so an absent payload isn't an empty submission.
        from hashlib import sha256
        req = data["request"]
        if not data.get("frameId") or not req.get("url"):
            return
        entries = req.get("postDataEntries")
        if entries:
            if any("bytes" not in entry for entry in entries):
                return
            payload = [entry["bytes"] for entry in entries]
        elif req.get("hasPostData") or "postData" in req:
            if "postData" not in req:
                return
            payload = req["postData"]
        else:
            payload = None
        content_type = next((v for k, v in req.get("headers", {}).items() if k.lower() == "content-type"), "")
        return sha256(json.dumps([data["frameId"], req["method"], req["url"], content_type,
                                  payload], separators=(",", ":")).encode()).digest()

    async def start(self):
        import websockets
        if not self.bound():
            return False
        self.pending = {}
        self.jobs = set()
        self.buffer_limits = {}
        self.writes = set()
        self.write_targets = {}
        self.finished_targets = set()
        self.ack_candidates = {}
        self.json_writes.clear()
        self.tracked_writes.clear()
        self.buffered_ack = None
        self.accepted_jobs = set()
        self.polls = {}
        self.failure = None
        self.seen = False
        try:
            async with asyncio.timeout(2):
                self.ws = await websockets.connect(
                    f"ws://127.0.0.1:{self.port}/devtools/page/{self.tab}",
                    open_timeout=1, close_timeout=.2, max_queue=16)
                await self.call("Network.enable", maxPostDataSize=0)
                return self.bound()
        except Exception:
            return False

    async def close(self):
        if self.ws is not None:
            await self.ws.close()
            self.ws = None

    @staticmethod
    def status_key(frame, url):
        # Match only the site's own poll. Never request the URL ourselves
        # or retain query parameters that may contain private job tokens.
        from hashlib import sha256
        return frame, sha256(url.encode()).digest()

    def accepted(self, data):
        from urllib.parse import urljoin
        response = data["response"]
        headers = {k.lower(): v for k, v in response.get("headers", {}).items()}
        source = response["url"]
        location = headers.get("operation-location") or headers.get("location")
        frame = data.get("frameId")
        if not frame or not location:
            self.failure = self.QUEUED
            return
        url = urljoin(source, location).split("#", 1)[0]
        dest = urlsplit(url)
        key = self.status_key(frame, url)
        if (dest.scheme not in ("http", "https") or dest.netloc != urlsplit(source).netloc
                or dest.scheme != urlsplit(source).scheme or dest.username is not None
                or key in self.accepted_jobs):
            self.failure = self.QUEUED
            return
        self.accepted_jobs.add(key)
        self.jobs.add(key)

    def buffer_limit(self, key, response):
        headers = {k.lower(): v for k, v in response.get("headers", {}).items()}
        if "content-encoding" in headers or "transfer-encoding" in headers:
            return
        length = headers.get("content-length", "")
        if length.isascii() and length.isdecimal() and len(length) <= 5:
            self.buffer_limits[key] = int(length)
        elif "content-length" not in headers and response.get("protocol") == "http/1.0":
            self.buffer_limits[key] = None

    def observe_poll(self, event, key, data):
        method = event["method"]
        if method == "Network.requestWillBeSent":
            request = data["request"]
            if key in self.polls:  # redirected, no longer the declared status resource
                self.polls.pop(key)
            elif request["method"] == "GET" and data.get("type") in ("Fetch", "XHR"):
                job = self.status_key(data.get("frameId"), request["url"])
                if job in self.jobs:
                    self.polls[key] = (job, None)
        elif key in self.polls:
            job, size = self.polls[key]
            if method == "Network.responseReceived":
                r = data["response"]
                if (r["status"] != 200 or r.get("fromDiskCache") or r.get("fromServiceWorker")
                        or r.get("mimeType") != "application/json"
                        or self.status_key(data.get("frameId"), r["url"]) != job):
                    self.polls.pop(key)
                else:
                    self.polls[key] = job, 0
                    self.buffer_limit(key, r)
            elif method == "Network.requestServedFromCache":
                self.polls.pop(key)
            elif method == "Network.dataReceived" and size is not None:
                self.polls[key] = job, size + data["dataLength"]
            elif method in ("Network.loadingFinished", "Network.loadingFailed"):
                self.polls.pop(key)
                if method == "Network.loadingFinished" and size and 0 < size <= 16384:
                    return job

    def buffered_candidates(self):
        # A fetch whose body the page never consumes can lack loadingFinished.
        # Only inspect already received bytes, once, near the end of the wait.
        # A page can acknowledge a completed write with a second empty
        # POST and never consume its reply. Never use this for the first write.
        if len(self.pending) == 1:
            key = next(iter(self.pending))
            if (self.ack_candidates.get(key) == 2 and self.pending[key] == 200
                    and self.buffer_limits.get(key, -1) in (None, 2)):
                yield key, None, 2
        for key, (job, size) in list(self.polls.items()):
            if (job in self.jobs and size and 0 < size <= 16384
                    and self.buffer_limits.get(key, -1) in (None, size)
                    and sum(j == job for j, _ in self.polls.values()) == 1):
                yield key, job, size

    def read_buffer(self, key, job, size, result):
        import base64
        if (key, job, size) not in self.buffered_candidates():
            return
        try:
            raw = base64.b64decode(result.get("bufferedData", ""), validate=True)
            if job is None:
                if raw.lower() == b"ok":
                    self.pending.pop(key)
                    self.buffered_ack = key
                return
            if len(raw) == size:
                self.read_status(job, {"body": raw.decode("utf-8")})
        except (ValueError, TypeError):
            return

    def read_status(self, job, result, *, tracked=False):
        body = result.get("body", "")
        if result.get("base64Encoded") or len(body) > 16384:
            return
        try:
            def unique(pairs):
                obj = dict(pairs)
                if len(obj) != len(pairs):
                    raise ValueError("ambiguous job response")
                return obj
            def invalid(value):
                raise ValueError("invalid JSON number")
            data = json.loads(body, object_pairs_hook=unique, parse_constant=invalid)
        except (ValueError, RecursionError):
            return
        if not isinstance(data, dict):
            return
        state = str(data.get("status", "")).strip().lower()
        failed = state in ("failed", "rejected", "cancelled", "canceled", "error") or data.get("error") or data.get("errors")
        failed = failed or data.get("success") is False or data.get("ok") is False
        if job is None:
            # Direct mutation replies can veto an optimistic UI. Never accept
            # a response body as proof, or include its contents in a report.
            if failed:
                self.failure = self.failure or "a server-reported write failure"
            elif not tracked and state in self.IN_PROGRESS:
                self.failure = self.failure or self.QUEUED
            return
        if failed:
            self.failure = self.failure or "a failed background job"
        elif job in self.jobs and state in self.IN_PROGRESS:
            self.progress += 1
        elif (state in ("completed", "succeeded") and data.get("success", True) is True
              and data.get("ok", True) is True):
            self.jobs.discard(job)

    def observe(self, event):
        # Keep only identifiers and response metadata. A request already in flight
        # before this observation has no matching start and cannot veto it.
        method = event.get("method")
        data = event.get("params", {})
        key = data.get("requestId")
        if not key:
            return
        if key == self.buffered_ack and method in ("Network.loadingFailed", "Network.dataReceived"):
            self.failure = "an unconfirmed response"
        if self.jobs and key not in self.pending:
            job = self.observe_poll(event, key, data)
            if job:
                return key, job
        if method == "Network.requestWillBeSent":
            if key in self.pending:  # redirected request, wait for the final response
                self.write_targets.pop(key, None)
                self.json_writes.pop(key, None)
                self.ack_candidates.pop(key, None)
                self.pending[key] = None
            elif (data.get("type") in ("Fetch", "XHR") and
                  data.get("request", {}).get("method") in ("POST", "PUT", "PATCH", "DELETE")):
                self.seen = True
                req = data["request"]
                if data.get("frameId") and req.get("url"):
                    target = self.status_key(data["frameId"], req["url"].split("?", 1)[0])
                    if req.get("hasPostData"):
                        self.write_targets[key] = target
                    elif (req["method"] == "POST" and target in self.finished_targets
                          and not req.get("postDataEntries") and not req.get("postData")):
                        self.ack_candidates[key] = 0
                digest = self.write_digest(data)
                if digest is not None:
                    if digest in self.writes:
                        self.failure = self.REPEATED
                    self.writes.add(digest)
                self.pending[key] = None
        elif key in self.pending:
            if method == "Network.responseReceived":
                status = data["response"]["status"]
                self.pending[key] = status
                mime = data["response"].get("mimeType", "").lower()
                if status in (200, 201) and (mime == "application/json" or mime.endswith("+json")):
                    self.json_writes[key] = 0
                if key in self.ack_candidates:
                    r = data["response"]
                    if (status == 200 and r.get("mimeType") == "text/plain"
                            and not r.get("fromDiskCache") and not r.get("fromServiceWorker")):
                        self.buffer_limit(key, r)
                # Some APIs use 200/201 with an explicit operation URL. A
                # plain Location on 201 usually names the created resource.
                if status == 202 or (status in (200, 201) and any(
                        h.lower() == "operation-location" for h in data["response"].get("headers", {}))):
                    self.accepted(data)
                    self.tracked_writes.add(key)
                elif status >= 400:
                    self.failure = f"HTTP {int(status)}"
            elif method == "Network.dataReceived":
                if key in self.json_writes:
                    self.json_writes[key] += data["dataLength"]
                if key in self.ack_candidates:
                    self.ack_candidates[key] += data["dataLength"]
            elif method == "Network.requestServedFromCache":
                self.ack_candidates.pop(key, None)
            elif method == "Network.loadingFailed":
                self.failure = "a failed network request"
            elif method == "Network.loadingFinished":
                status = self.pending.pop(key)
                if status in (200, 201, 204) and key in self.write_targets:
                    self.finished_targets.add(self.write_targets.pop(key))
                if not status or not 200 <= status < 300:
                    self.failure = self.failure or "an unconfirmed response"
                size = self.json_writes.pop(key, 0)
                if 0 < size <= 16384:
                    return key, None

    async def watch_receipt(self, read, timeout, budget):
        """Drain the write stream while the pinned page waits for a result."""
        page = asyncio.create_task(read)
        try:
            issue = await self.settle(min(timeout + .75, budget), job_timeout=budget,
                                      progress_window=12, page=page)
            # A server failure vetoes even an optimistic page. Losing the
            # observer alone should not suppress a site-reported rejection.
            if not self.bound() or getattr(self.browser, "_mission_steers", None):
                return None, issue or "an unconfirmed network result"
            if page.done() or not issue or issue in ("an unconfirmed network result", "an unconfirmed response"):
                return await page, issue
            return None, issue
        finally:
            if not page.done():
                page.cancel()
            await asyncio.gather(page, return_exceptions=True)

    async def settle(self, timeout, *, job_timeout=None, progress_window=None, page=None):
        # Drain events through a CDP reply, even when the first write ended
        # before the page painted. Never replay a failed or uncertain action.
        try:
            loop = asyncio.get_running_loop()
            start = loop.time()
            deadline = start + timeout
            limit = start + (timeout if job_timeout is None else job_timeout)
            deadline = min(deadline, limit)
            progress = self.progress
            async with asyncio.timeout_at(deadline) as timer:
                self.sequence += 1
                await self.ws.send(json.dumps(dict(id=self.sequence, method="Page.getFrameTree")))
                barrier = False
                barrier_id = self.sequence
                checks = {}
                buffers = {}
                probe_at = deadline - .75 if deadline - start > 1.5 else None
                checked_retry = False
                confirmed = False
                while self.bound() and not getattr(self.browser, "_mission_steers", None):
                    if page is not None and page.done():
                        receipt = page.result()
                        page = None
                        if receipt and receipt[0] == "rejected":
                            return self.failure
                        # A barrier sent before the UI changed cannot cover
                        # late requests. Drain again with the same pending body
                        # reads and job bindings, using the original wall cap.
                        now = loop.time()
                        confirmed = bool(receipt)
                        # Do not renew a silent job just because the UI timed
                        # out. Preserve only time left from actual progress.
                        window = 12 if confirmed else .75
                        deadline = min(limit, max(now + window, deadline if self.progress else 0))
                        timer.reschedule(deadline)
                        probe_at = deadline - .75 if window > 1.5 else None
                        self.sequence += 1
                        barrier_id = self.sequence
                        barrier = False
                        await self.ws.send(json.dumps(dict(id=barrier_id, method="Page.getFrameTree")))
                    # Only a fresh in-progress reply from the exact job can
                    # renew the idle window. Ordinary page traffic cannot.
                    if progress != self.progress and deadline < limit and not self.failure:
                        progress = self.progress
                        window = max(timeout, progress_window or timeout)
                        deadline = min(limit, loop.time() + window)
                        timer.reschedule(deadline)
                        probe_at = deadline - .75 if window > 1.5 else None
                    if probe_at is not None and loop.time() >= probe_at:
                        probe_at = None
                        for key, job, size in self.buffered_candidates():
                            self.sequence += 1
                            buffers[self.sequence] = (key, job, size)
                            await self.ws.send(json.dumps(dict(id=self.sequence, method="Network.streamResourceContent",
                                                               params={"requestId": key})))
                    wake = loop.time() + (.1 if page is not None else .5)
                    if probe_at is not None and (self.polls or self.ack_candidates):
                        wake = min(wake, probe_at)
                    try:
                        async with asyncio.timeout_at(wake):
                            event = json.loads(await self.ws.recv())
                    except TimeoutError:
                        continue
                    command = event.get("id")
                    if command == barrier_id:
                        if "error" in event:
                            break
                        barrier = True
                    elif command in buffers:
                        self.read_buffer(*buffers.pop(command), event.get("result", {}))
                    elif command in checks:
                        job, tracked = checks.pop(command)
                        self.read_status(job, event.get("result", {}), tracked=tracked)
                    poll = self.observe(event)
                    if poll:
                        key, job = poll
                        self.sequence += 1
                        checks[self.sequence] = job, key in self.tracked_writes
                        await self.ws.send(json.dumps(dict(id=self.sequence, method="Network.getResponseBody",
                                                           params={"requestId": key})))
                    if self.failure == self.REPEATED:
                        return self.failure
                    if barrier and (self.failure or (page is None and not self.pending and not self.jobs and not checks)):
                        # A page may retry even if the initial request failed or
                        # already showed a receipt. Drain through a second barrier.
                        if (self.seen or confirmed) and not checked_retry and deadline - loop.time() > .55:
                            checked_retry = True
                            await asyncio.sleep(.4)
                            if not self.bound():
                                break
                            self.sequence += 1
                            barrier_id = self.sequence
                            barrier = False
                            await self.ws.send(json.dumps(dict(id=barrier_id, method="Page.getFrameTree")))
                            continue
                        return self.failure
        except Exception:
            pass
        return self.QUEUED if self.jobs else "an unconfirmed network result"


class LateSave:
    """Read a delayed confirmation without claiming or activating any tab."""

    def __init__(self, browser, stamp):
        import secrets
        import weakref
        self.browser = weakref.ref(browser)
        self.tab = browser.claimed_tab_id
        self.owner = browser.claim_owner
        self.port = browser.active_port()
        self.stamp = stamp
        self.address = WriteRequestWatch.status_key(self.tab,browser.current_url)
        self.instance = None
        self.key = "pending_" + secrets.token_hex(16)

    async def sample(self, *, start=False):
        import websockets
        sb = self.browser()
        def pinned():
            return (sb and self.tab and sb.active_port() == self.port
                    and (not start or sb.active_tab_id == sb.claimed_tab_id == self.tab)
                    and (sb.claimed_tab_id is None or
                         (sb.claimed_tab_id == self.tab and sb.claim_owner == self.owner))
                    and not sb._mission_steers)
        if not pinned() or not self.stamp:
            return
        try:
            async with asyncio.timeout(2):
                # Never select or inspect the foreground page to locate the old one.
                instance = await followup_instance(sb,self.port)
                if not instance or not pinned() or (not start and self.instance != instance):
                    return
                async with websockets.connect(f"ws://127.0.0.1:{self.port}/devtools/page/{self.tab}",
                                              open_timeout=1,close_timeout=.2) as ws:
                    frame = (await sb._send_cdp(ws,"Page.getFrameTree"))["frameTree"]["frame"]
                    url = frame["url"] + (frame.get("urlFragment") or "")
                    if (frame.get("loaderId") != self.stamp[0] or
                            WriteRequestWatch.status_key(self.tab,url) != self.address):
                        return
                    async def unchanged():
                        return (pinned() and await form_stamp(sb,self.port,self.tab,url,
                                bind_document=True,record=True)==self.stamp and pinned())
                    if not await unchanged():
                        return
                    world = await sb._send_cdp(ws,"Page.createIsolatedWorld",{
                        "frameId":frame["id"],"worldName":"xod-late-save"})
                    expr = (self._START if start else "(key=>globalThis[key]?.())") + "(" + json.dumps(self.key) + ")"
                    async def read():
                        result = await sb._send_cdp(ws,"Runtime.evaluate",{
                            "contextId":world["executionContextId"],"expression":expr,"returnByValue":True})
                        return result["result"].get("value")
                    first = await read()
                    if start:
                        if first is True and pinned():
                            self.instance = instance
                            return True
                        return
                    if first in ("saved","failed"):
                        await asyncio.sleep(.25)
                        if (await unchanged() and await read()==first and
                                await followup_instance(sb,self.port)==self.instance and pinned()):
                            return first
        except Exception:
            return

    _START = r"""(key => {
        const visible = () => Array.from(document.querySelectorAll('output,[role=status],[role=alert],[aria-live]'))
            .filter(el => el.getClientRects().length && !el.closest('[hidden],[aria-hidden=true]') &&
                el.checkVisibility({visibilityProperty:true,opacityProperty:true}) && el.innerText.trim());
        const regions = visible();
        if (regions.length !== 1) return false;
        const status = regions[0];
        const label = () => status.innerText.trim().toLowerCase().replace(/[.!]$/, '');
        if (!/^(processing|saving|pending|queued)(?:\.{2}|…)?$/.test(label())) return false;
        const abort = new AbortController();
        const clear = () => { abort.abort(); observer.disconnect(); delete globalThis[key]; };
        // Even a transient switch away and back breaks attribution.
        const observer = new MutationObserver(changes => {
            if (changes.some(change => !status.contains(change.target))) clear();
        });
        observer.observe(document.body,{childList:true,subtree:true,characterData:true,
            attributes:true,attributeFilter:['aria-selected','aria-current','data-record-id','data-row-key']});
        for (const type of ['pointerdown','keydown','input','change','submit','pagehide','popstate','hashchange'])
            window.addEventListener(type,clear,{capture:true,signal:abort.signal});
        setTimeout(clear,900000);
        globalThis[key] = () => {
            const current = visible();
            if (current.length !== 1 || current[0] !== status) return;
            if (/^(changes saved|saved|draft saved|saved successfully)$/.test(label())) return 'saved';
            if (/^(save failed|failed to save|changes not saved)$/.test(label())) return 'failed';
        };
        return true;
    })"""


class SaveResultWatch(_ClaimedPage):
    """Catch receipt replacements while Chrome is still settling after the click."""

    async def check(self, *, start=False):
        import secrets
        import websockets
        if not self.bound():
            return False
        try:
            async with asyncio.timeout(2):
                async with websockets.connect(
                        f"ws://127.0.0.1:{self.port}/devtools/page/{self.tab}",
                        open_timeout=1, close_timeout=.2) as self.ws:
                    frame = (await self.call("Page.getFrameTree"))["frameTree"]["frame"]
                    world = await self.call("Page.createIsolatedWorld", frameId=frame["id"],
                                            worldName="xod-save-status")
                    if start:
                        self.key = "save_" + secrets.token_hex(12)
                    expression = (self._START if start else "(key => globalThis[key]?.())") + "(" + json.dumps(self.key) + ")"
                    result = await self.call("Runtime.evaluate", contextId=world["executionContextId"],
                                             expression=expression, returnByValue=True)
                    return self.bound() and result["result"].get("value") is True
        except Exception:
            return False

    _START = r"""(key => {
        const selector = 'output,[role=status],[role=alert],[aria-live]';
        const prior = new Set();
        let first, changed = false;
        function sample(initial=false) {
            if (changed) return;
            const regions = document.querySelectorAll(selector);
            if (regions.length > 128) { changed = true; return; }
            for (const el of regions) {
                if (!el.checkVisibility({visibilityProperty:true,opacityProperty:true})) continue;
                const text = el.innerText;
                if (!text || text.length > 1024) continue;
                for (const match of text.matchAll(/\b(?:receipt|confirmation|reference)(?:\s+(?:number|code|id))?\s*(?:is\b\s*)?[:#-]?\s*([\w-]{3,64})\b/ig)) {
                    const code = match[1];
                    if (!/\d/.test(code) || prior.has(code)) continue;
                    if (initial) { prior.add(code); continue; }
                    if (first && first !== code) changed = true;
                    first = code;
                }
            }
        }
        sample(true);
        const observer = new MutationObserver(() => sample());
        observer.observe(document.body,{childList:true,characterData:true,subtree:true});
        function dispose() {
            observer.disconnect();
            delete globalThis[key];
        }
        const timer = setTimeout(dispose, 30000);
        globalThis[key] = () => {
            clearTimeout(timer);
            dispose();
            sample();
            return !changed;
        };
        return true;
    })"""


class FramedLookup(_ClaimedPage):
    """Read a new, query-specific receipt from one visible result panel only."""

    def __init__(self, browser, query):
        super().__init__(browser)
        self.url = browser.current_url
        self.query = query
        self.baseline = None
        self.timed_out = False

    @staticmethod
    def query_from(elements, goal):
        queries = {e["value"] for e in elements if e.get("tag") == "input"
                   and e.get("type") in (None, "", "text", "search", "tel", "number")
                   and re.fullmatch(r"[A-Za-z0-9_-]{4,60}", e.get("value") or "")
                   and re.search(r"\d", e["value"]) and e["value"].casefold() in re.findall(r"[a-z0-9_-]+", goal.casefold())}
        return queries.pop() if len(queries) == 1 else None

    @classmethod
    async def prepare(cls, browser, elements, goal):
        query = cls.query_from(elements, goal)
        if not query:
            return None
        obj = cls(browser, query)
        obj.baseline = await obj.read()
        return obj if obj.baseline else None

    async def read(self):
        import websockets
        if not self.bound() or self.browser.current_url != self.url:
            return None
        try:
            async with asyncio.timeout(2):
                self.children.clear()
                async with websockets.connect(
                        f"ws://127.0.0.1:{self.port}/devtools/page/{self.tab}",
                        open_timeout=1, close_timeout=.2) as self.ws:
                    result = await self.snapshot()
                    if self.bound() and self.browser.current_url == self.url:
                        return result
        except Exception:
            logging.getLogger(__name__).debug("Embedded lookup unavailable", exc_info=True)
        return None

    async def snapshot(self):
        tree = (await self.call("Page.getFrameTree"))["frameTree"]
        top = tree["frame"]
        if top["url"] != self.url:
            return None
        world = await self.call("Page.createIsolatedWorld", frameId=top["id"], worldName="xod-result")
        panel = await self.call("Runtime.evaluate", contextId=world["executionContextId"], expression=r"""
            (() => {
                const query = """ + json.dumps(self.query) + r""";
                if (![...document.querySelectorAll('input')].some(el =>
                    ['text','search','tel','number'].includes(el.type) && el.value.trim()===query &&
                    el.checkVisibility({opacityProperty:true,visibilityProperty:true}))) return null;
                const matches = [...document.querySelectorAll("iframe[title]")].filter(f =>
                    /^(?:(?:tracking|order|shipment|search|lookup|package)\s+)?(?:results?|status|receipt)$/i.test(f.title.trim())
                    && f.checkVisibility({opacityProperty:true,visibilityProperty:true})
                    && !f.closest('[inert],[aria-hidden=true]'));
                return matches.length===1 ? matches[0] : null;
            })()
        """)
        ref = panel["result"].get("objectId")
        if not ref:
            return None
        node = (await self.call("DOM.describeNode",objectId=ref))["node"]
        frame_id = node.get("frameId")
        if not frame_id:
            return None
        session = None
        frame = next((n["frame"] for n in tree.get("childFrames",[]) if n["frame"]["id"]==frame_id),None)
        if not frame:
            if not self.children:
                await self.call("Target.setAutoAttach", autoAttach=True, waitForDebuggerOnStart=False,
                                flatten=True, filter=[{"type":"iframe"}])
            for child in self.children:
                candidate = (await self.call("Page.getFrameTree",session=child))["frameTree"]["frame"]
                if candidate["id"] == frame_id:
                    session, frame = child, candidate
                    break
        if not frame or not frame.get("loaderId") or not top.get("loaderId"):
            return None
        from app.services.surface_policy import check_browser_allowed
        if check_browser_allowed(frame["url"], self.browser.browser_mode):
            return None
        url = urlsplit(frame["url"])
        if url.scheme != "https" and not (url.scheme=="http" and url.hostname in ("127.0.0.1","localhost","::1")):
            return None
        child_world = await self.call("Page.createIsolatedWorld", session=session, frameId=frame_id, worldName="xod-result")
        status = await self.call("Runtime.evaluate", session=session, contextId=child_world["executionContextId"],
            returnByValue=True, expression=r"""
            (query => {
                const hits=[];
                for(const el of document.querySelectorAll('output,[role=status],[aria-live=polite]')){
                    if(el.closest('[inert],[aria-hidden=true]') || !el.checkVisibility({opacityProperty:true,visibilityProperty:true})) continue;
                    const text=el.innerText.trim();
                    if(!text || text.length>280) continue;
                    const r=el.getBoundingClientRect(), x=r.x+r.width/2, y=r.y+r.height/2;
                    if(r.left<0 || r.top<0 || r.right>innerWidth || r.bottom>innerHeight ||
                       !el.contains(document.elementFromPoint(x,y))) continue;
                    const codes=[...text.matchAll(/\b(?:receipt|confirmation|reference)(?:\s+(?:number|code|id))?\s*[:#-]?\s*([a-z0-9][a-z0-9_-]{2,63})\b/ig)]
                        .map(m=>m[1]).filter(c=>/\d/.test(c));
                    if(codes.length) hits.push({codes,x,y,matched:!/\b(?:failed|invalid|expired|rejected|previous|old|example)\b/i.test(text)
                        && (text.match(/[a-z0-9_-]+/ig)||[]).includes(query)});
                }
                return hits;
            })
        """ + "(" + json.dumps(self.query) + ")")
        hits = status["result"]["value"]
        if len(hits)>1:
            return None
        hit = hits[0] if hits else {}
        visible = await self.call("Runtime.callFunctionOn", objectId=ref, returnByValue=True,
            arguments=[{"value":frame["url"]},{"value":hit.get("x")},{"value":hit.get("y")}],
            functionDeclaration="""function(url,x,y){
                if(!this.isConnected || new URL(this.src).origin!==new URL(url).origin ||
                   !this.checkVisibility({opacityProperty:true,visibilityProperty:true})) return false;
                const r=this.getBoundingClientRect();
                return r.width>0 && r.height>0 && document.elementFromPoint(
                    r.x+(this.clientLeft+(x??this.clientWidth/2))*r.width/this.offsetWidth,
                    r.y+(this.clientTop+(y??this.clientHeight/2))*r.height/this.offsetHeight)===this;
            }""")
        if visible["result"].get("value") is not True:
            return None
        identity = (top["loaderId"],frame_id,frame["loaderId"],node["backendNodeId"])
        codes = hit.get("codes",[])
        matched = hit.get("matched") is True
        return identity, codes, matched

    async def fresh(self, timeout=12):
        """Wait on one tab connection. A lookup never needs to be dispatched again."""
        import websockets
        self.timed_out = False
        if timeout <= 0 or not self.bound() or self.browser.current_url != self.url:
            return None
        excluded = {code.casefold() for code in [self.query, *self.baseline[1]]}
        candidate = None
        first_seen = None
        delay = .15
        try:
            async with asyncio.timeout(timeout) as deadline:
                self.children.clear()
                async with websockets.connect(
                        f"ws://127.0.0.1:{self.port}/devtools/page/{self.tab}",
                        open_timeout=1, close_timeout=.2) as self.ws:
                    while self.bound() and self.browser.current_url == self.url:
                        if self.browser._mission_steers:
                            return None
                        async with asyncio.timeout(2):
                            now = await self.snapshot()
                        if (not now or now[0] != self.baseline[0] or not self.bound()
                                or self.browser.current_url != self.url or self.browser._mission_steers):
                            return None
                        codes = now[1]
                        if now[2] and len(codes) == 1 and codes[0].casefold() not in excluded:
                            if candidate is None:
                                candidate = codes[0]
                                first_seen = asyncio.get_running_loop().time()
                            elif candidate != codes[0]:
                                return None
                            elif asyncio.get_running_loop().time() - first_seen >= 1.1:
                                return candidate
                        elif candidate is not None:
                            return None
                        # Background Chrome can batch a short update into the next second.
                        pause = .25 if candidate else delay
                        delay = min(1.0, delay * 2)
                        event = self.browser._steer_event
                        if event is None:
                            await asyncio.sleep(pause)
                        else:
                            try:
                                await asyncio.wait_for(event.wait(), pause)
                                return None
                            except TimeoutError:
                                pass
        except TimeoutError:
            # Only a clean deadline may be resumed, never a failed CDP read.
            self.timed_out = deadline.expired() and self.bound() and self.browser.current_url == self.url
        except Exception:
            logging.getLogger(__name__).debug("Embedded lookup wait ended", exc_info=True)
        return None


class InlineLookup(FramedLookup):
    """Bind a delayed result to the original document, query field and live region."""

    async def snapshot(self):
        top = (await self.call("Page.getFrameTree"))["frameTree"]["frame"]
        if top["url"] != self.url or not top.get("loaderId"):
            return None
        world = await self.call("Page.createIsolatedWorld", frameId=top["id"], worldName="xod-inline-result")
        context = world["executionContextId"]
        result = await self.call("Runtime.evaluate", contextId=context, expression=r"""
            (query => {
                const visible = el => !el.closest('[inert],[aria-hidden=true]') &&
                    el.checkVisibility({opacityProperty:true,visibilityProperty:true});
                const fields = [...document.querySelectorAll('input')].filter(el =>
                    ['text','search','tel','number'].includes(el.type) && el.value.trim()===query && visible(el));
                const regions = [...document.querySelectorAll('output,[role=status],[aria-live=polite],[aria-live=assertive]')]
                    .filter(visible);
                if(!regions.length){
                    for(const el of document.querySelectorAll('[aria-label]')){
                        if(/^(?:(?:tracking|order|shipment|search|lookup|package)\s+)?(?:results?|status|receipt)$/i.test(el.getAttribute('aria-label').trim())
                           && !el.matches('input,button,select,textarea,a') && !el.contains(fields[0]??null)
                           && visible(el)) regions.push(el);
                    }
                }
                return fields.length===1 && regions.length===1 ? [fields[0],regions[0]] : null;
            })
        """ + "(" + json.dumps(self.query) + ")")
        ref = result["result"].get("objectId")
        if not ref:
            return None
        props = await self.call("Runtime.getProperties", objectId=ref, ownProperties=True)
        ids = {p["name"]:p["value"]["objectId"] for p in props["result"] if p["name"] in ("0","1")}
        nodes = [(await self.call("DOM.describeNode", objectId=ids[key]))["node"]["backendNodeId"]
                 for key in ("0","1")]
        proof = await self.call("Runtime.callFunctionOn", objectId=ref, returnByValue=True,
            arguments=[{"value":self.query}], functionDeclaration=r"""function(query){
                const [field,el]=this;
                if(!field.isConnected || field.value.trim()!==query || !el.isConnected) return null;
                const text=el.innerText.trim();
                if(!text || text.length>280) return {codes:[],matched:false};
                const r=el.getBoundingClientRect();
                if(r.top<0 || r.left<0 || r.bottom>innerHeight || r.right>innerWidth ||
                   !el.contains(document.elementFromPoint(r.x+r.width/2,r.y+r.height/2))) return null;
                const codes=[...text.matchAll(/\b(?:receipt|confirmation|reference)(?:\s+(?:number|code|id|no\.?))?\s*(?:is\b\s*)?[:#-]?\s*([a-z0-9][a-z0-9_-]{2,63})\b/ig)]
                    .map(m=>m[1]).filter(c=>/\d/.test(c));
                const tokens=(text.match(/[a-z0-9_-]+/ig)||[]).filter(v=>/\d/.test(v));
                // A single native output can be the form's entire answer.
                // Allow a bare receipt only when it cannot belong to a second field.
                const bare=el.localName==='output' && el.form===field.form &&
                    (el.htmlFor.length===0 || (el.htmlFor.length===1 && el.htmlFor.contains(field.id))) &&
                    document.querySelectorAll('input:not([type=hidden]),textarea,select').length===1 &&
                    /^(?:success[.!:]?\s+)?receipt[\s:#-]+[a-z0-9][a-z0-9_-]{2,63}[.!]?$/i.test(text);
                const matched=(bare || tokens.includes(query)) && tokens.every(v=>v===query || codes.includes(v)) &&
                    !/\b(?:failed|invalid|expired|rejected|previous|old|example|pending|cancelled|canceled|not|error)\b/i.test(text);
                return {codes,matched};
            }""")
        value = proof["result"].get("value")
        if not value:
            return None
        return (top["loaderId"], "inline", *nodes), value["codes"], value["matched"]


class FormEditWatch(_ClaimedPage):
    """Listen only on the working tab while inference is in flight. Never read field values."""

    async def __aenter__(self):
        if not await self.start():
            raise FormChanged

    async def __aexit__(self, kind, error, tb):
        unchanged = await self.unchanged()
        if not unchanged and (kind is None or isinstance(error, Exception)):
            raise FormChanged from None

    async def start(self):
        import secrets
        import websockets
        if not self.bound():
            return False
        started = False
        try:
            async with asyncio.timeout(3):
                self.ws = await websockets.connect(
                    f"ws://127.0.0.1:{self.port}/devtools/page/{self.tab}",open_timeout=2,close_timeout=.2)
                self.handle = "__xodWatch_" + secrets.token_hex(16)
                self.children.append(None)
                expected = 1
                # Auto-attach only descendants of the claimed page. Chrome
                # omits out-of-process frames from the parent's frame tree.
                for session in self.children:
                    tree = (await self.call("Page.getFrameTree", session=session))["frameTree"]
                    frames = [tree]
                    for node in frames:
                        frames.extend(node.get("childFrames", []))
                        expected += await self.install(node["frame"]["id"], session)
                    if expected > len(self.worlds):
                        await self.call("Target.setAutoAttach", session=session,
                                        autoAttach=True, waitForDebuggerOnStart=False, flatten=True,
                                        filter=[{"type": "iframe"}])
                started = expected == len(self.worlds) and self.bound()
                return started
        except Exception:
            return False
        finally:
            if self.ws is not None and not started:
                await self.unchanged()

    async def install(self, frame_id, session):
        result = await self.call("Page.createIsolatedWorld", frameId=frame_id,
                                 session=session, worldName="xod-edit-watch")
        world = result["executionContextId"]
        self.worlds.append((session, world))
        result = await self.call("Runtime.evaluate", session=session, contextId=world, expression=r"""
            (key => {
                const controller = new AbortController(), url = location.href;
                let changed = false;
                function input(event) {
                    if (event.isTrusted) changed=true;
                }
                function roots() {
                    const found = new Set([document]);
                    for (const root of found) {
                        for (const el of root.querySelectorAll('*')) {
                            if (el.shadowRoot) found.add(el.shadowRoot);
                            if (el.localName==='iframe' || el.localName==='frame')
                                found.add(el);
                        }
                    }
                    return found;
                }
                const initial = roots();
                function dispose() {
                    clearTimeout(timeout);
                    controller.abort();
                    delete globalThis[key];
                }
                const timeout = setTimeout(dispose, 300000);
                globalThis[key] = () => {
                    dispose();
                    if (changed || url!==location.href) return false;
                    const current = roots();
                    // A replaced frame can have the same URL but its new
                    // document wasn't covered by the old input listeners.
                    return current.size===initial.size && [...initial].every(root=>current.has(root));
                };
                try {
                    for (const root of initial)
                        for (const type of ['input','change'])
                            root.addEventListener(type,input,{capture:true,passive:true,signal:controller.signal});
                    return window.frames.length;
                } catch {
                    dispose();
                    return false;
                }
            })
        """ + "(" + json.dumps(self.handle) + ")", returnByValue=True, silent=True)
        count = result["result"]["value"]
        if type(count) is not int:
            raise FormChanged
        return count

    async def unchanged(self):
        try:
            valid = bool(self.worlds)
            async with asyncio.timeout(2):
                for session, world in reversed(self.worlds):
                    try:
                        result = await self.call("Runtime.evaluate", session=session, contextId=world,
                            expression=f"globalThis[{json.dumps(self.handle)}]?.()",returnByValue=True,silent=True)
                        if result["result"].get("value") is not True:
                            valid = False
                    except Exception:
                        # A navigated frame must not prevent sibling cleanup.
                        valid = False
                return valid and self.bound()
        except Exception:
            return False
        finally:
            await self.ws.close()
