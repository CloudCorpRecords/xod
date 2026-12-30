"""Single-use browser approvals. Only an opaque handle leaves this process."""
import asyncio
import json
import secrets
import time

import websockets


STOP = ("I couldn't verify the original page, button and form. Check the destination "
        "before trying again. I won't repeat the action.")
_tickets = {}
_TTL = 3600

# Run in an isolated world. Never return the raw page or field values. Repeat
# the snapshot synchronously after the asynchronous hash, just before click.
_CHECK = r"""
async function(index, expected, field) {
  /* shared submission checks */
  const button = this;
  const selector = '[data-xod-idx="' + index + '"]';
  const dropdown = field && button.type === 'select-one';
  const options = () => Array.from(button.options, o => [
    o.index, o.label.trim(), o.value, o.matches(':disabled') || !!o.closest('[hidden]') ||
    getComputedStyle(o).display === 'none' || getComputedStyle(o).visibility !== 'visible'
  ]);
  const label = e => {
    if (!e.labels || e.labels.length > 1) return null;
    const names = [];
    const clean = value => (value||'').trim().replace(/\s+/g,' ');
    if (e.labels.length) {
      const source = e.labels[0];
      if (source.contains(e) && e.matches('select')) {
        const copy = source.cloneNode(true);
        copy.querySelectorAll('select').forEach(s => s.remove());
        names.push(clean(copy.textContent));
      } else names.push(clean(source.innerText));
    }
    if (e.hasAttribute('aria-labelledby')) {
      const ids = clean(e.getAttribute('aria-labelledby')).split(' ');
      if (!ids[0] || ids.length>6 || new Set(ids).size!==ids.length) return null;
      const parts = [];
      for (const id of ids) {
        const refs = document.querySelectorAll('#'+CSS.escape(id));
        if (refs.length!==1 || !refs[0].getClientRects().length ||
            refs[0].contains(e) || refs[0].closest('[hidden],[aria-hidden=true]') ||
            getComputedStyle(refs[0]).visibility !== 'visible') return null;
        parts.push(refs[0].innerText);
      }
      names.push(clean(parts.join(' ')));
    }
    if (e.hasAttribute('aria-label')) names.push(clean(e.getAttribute('aria-label')));
    return names[0] && new Set(names).size===1 ? names[0] : null;
  };
  // Include external submitters, the effective base target and hidden record
  // identity. A dependent question may change without changing the destination.
  const destination = form => {
    const routes = [];
    for (const el of document.querySelectorAll('button,input')) {
      if (el.form !== form) continue;
      if (el.type === 'hidden') routes.push(['hidden',el.id,el.name,el.value,el.disabled]);
      if (el.type === 'submit' || el.type === 'image')
        routes.push(['submit',el.id,submissionRoute(el)]);
    }
    return JSON.stringify([location.href, form?.id, submissionRoute(button), routes]);
  };
  const snapshot = () => {
    if (!button.isConnected || !button.matches(selector) ||
        document.querySelectorAll(selector).length !== 1 ||
        button.matches(':disabled,[aria-disabled="true"]') ||
        button.closest('[hidden],[inert]') || !button.getClientRects().length ||
        getComputedStyle(button).visibility !== 'visible') return null;
    const controls = Array.from(document.querySelectorAll('input,select,textarea,[contenteditable]'));
    if (field) {
      if (field.followup) {
        const next = globalThis.xodNextField;
        if (!next || next.id !== index || next.element !== button || next.form !== button.form ||
            destination(button.form) !== next.route) return null;
      }
      if (dropdown && (button.options.length > 300 || button.size > 1 ||
          button.querySelector('optgroup') || button.multiple)) return null;
      if (!button.matches('input,textarea,select') || !['text','textarea','select-one','number','date'].includes(button.type) ||
          button.readOnly || button.value || label(button) !== field.label ||
          controls.filter(e => label(e) === field.label).length !== 1 ||
          /password|one.time|credit.card|signature|ssn|social.security|secret|token|verification.code/i.test(
            [field.label,button.name,button.placeholder,button.autocomplete,button.id].join(' '))) return null;
    }
    if (controls.length > 300 || controls.some(e => e.type === 'file' && e.files.length)) return null;
    const values = controls.map(e => [e.tagName,e.type,e.id,e.name,e.value,e.checked,e.disabled,
      e.isContentEditable ? e.innerText : null, e.form?.id, e.getAttribute('form'),
      e.selectedOptions ? Array.from(e.selectedOptions, o => [o.index,o.value,o.text]) : null]);
    const form = button.form || button.closest('form');
    const text = document.body.innerText;
    if (text.length > 250000) return null;
    return JSON.stringify([location.href, document.title, text, values, dropdown ? options() : null,
      button.tagName, button.id, button.name, button.type, button.value, button.innerText,
      button.getAttribute('aria-label'), button.getAttribute('role'), button.href,
      button.min, button.max, button.step, button.placeholder, button.autocomplete, button.formAction, button.formMethod, button.formTarget,
      destination(form)]);
  };
  const before = snapshot();
  if (!before || before.length > 500000 || !crypto.subtle) return null;
  const bytes = await crypto.subtle.digest('SHA-256', new TextEncoder().encode(before));
  const hash = Array.from(new Uint8Array(bytes), n => n.toString(16).padStart(2,'0')).join('');
  if (snapshot() !== before) return null;
  if (!expected) {
    if (field && button.type==='date') return {hash, choices:null, kind:'date'};
    if (!dropdown) return hash;
    const usable = options().filter(([,name,value,disabled]) => name && value && !disabled);
    if (!usable.length || usable.some(([,name]) => name.length > 100) ||
        new Set(usable.map(([,name]) => name.toLowerCase())).size !== usable.length ||
        new Set(usable.map(([,name,value]) => value)).size !== usable.length) return null;
    return {hash, choices: usable.map(([,name]) => name)};
  }
  if (expected !== hash) return null;
  if (field) {
    if (!field.value || (button.maxLength >= 0 && field.value.length > button.maxLength)) return null;
    // Keep the filled controls and the destination bound while the site
    // reacts. Blank dependent fields may be removed, inserted or reordered.
    const form = button.form;
    const route = destination(form);
    const retained = form ? Array.from(form.elements).filter(e => e !== button &&
      e.matches('input,textarea,select') && (e.value || e.checked))
      .map(e => [e,e.name,e.type,e.value,e.checked]) : [];
    if (button.type === 'date') {
      const probe = button.cloneNode();
      const iso = /^\d{4}-\d{2}-\d{2}$/;
      probe.value = field.value;
      if (!iso.test(field.value) || probe.value!==field.value || !probe.validity.valid) {
        return {invalidDate:true, min:iso.test(button.min)?button.min:'',
                max:iso.test(button.max)?button.max:'', questions:[]};
      }
    }
    if (button.type === 'number') {
      const probe = button.cloneNode();
      probe.value = field.value;
      if (probe.value !== field.value || !probe.validity.valid) {
        const limit = value => /^-?\d{1,10}(\.\d{1,6})?$/.test(value) ? value : '';
        return {invalidNumber:true, min:limit(button.min), max:limit(button.max), questions:[]};
      }
    }
    let selected, optionValue;
    if (dropdown) {
      const matches = options().filter(([,name,value,disabled]) => !disabled && value && name === field.value);
      if (matches.length !== 1) return null;
      selected = button.options[matches[0][0]];
      optionValue = selected.value;
      button.selectedIndex = selected.index;
    } else {
      button.value = field.value;
    }
    button.dispatchEvent(new Event('input', {bubbles:true}));
    button.dispatchEvent(new Event('change', {bubbles:true}));
    // Allow asynchronous dependent questions to settle, with a bounded wait.
    let last = performance.now();
    const observer = new MutationObserver(() => { last = performance.now(); });
    if (form) observer.observe(form, {subtree:true, attributes:true, childList:true, characterData:true});
    try {
      const started = performance.now();
      do {
        await new Promise(resolve => setTimeout(resolve, 100));
        if (performance.now() - started > 2400) return null;
      } while (performance.now() - started < 500 || performance.now() - last < 200);
    } finally {
      observer.disconnect();
    }
    if (button.form !== form || destination(form) !== route ||
        retained.some(([e,name,type,value,checked]) => !e.isConnected || e.form !== form ||
          e.name !== name || e.type !== type || e.value !== value || e.checked !== checked)) return null;
    const verified = button.isConnected && button.validity.valid && (dropdown ?
      selected.isConnected && button.selectedOptions[0] === selected && selected.label.trim() === field.value &&
      !selected.matches(':disabled') && selected.value === optionValue :
      button.value === field.value);
    if (!verified) return null;
    if (!form) return {questions: []};
    if (form.elements.length > 300) return null;
    for (const e of form.elements) {
      if (!e.matches('input,textarea,select') || e.value || e.readOnly ||
          !['text','number','textarea','select-one','date'].includes(e.type) ||
          e.matches(':disabled,[aria-disabled="true"]') || e.closest('[hidden],[inert]') ||
          !e.getClientRects().length || getComputedStyle(e).visibility !== 'visible') continue;
      const name = label(e);
      if (!name || !/^[\p{L}\p{N}_ ,?*()-]{2,80}$/u.test(name)) continue;
      // A freshly rendered control may have no observation index. Assign
      // a fresh one and bind the next check to the same node and form.
      const id = crypto.getRandomValues(new Uint32Array(1))[0] + 100000;
      e.setAttribute('data-xod-idx', String(id));
      globalThis.xodNextField = {id, element:e, form, route};
      return {questions: [[name,id]]};
    }
    return {questions: []};
  }
  button.click();
  return true;
}
"""


async def _check(sb, index, expected=None, *, field=None):
    from app.services.browser_sandbox import _JS_BROWSING_TARGET
    check = _CHECK.replace("/* shared submission checks */", _JS_BROWSING_TARGET)
    async with sb._lock:
        ws_url = await sb._get_active_tab_ws_url()
        tab = sb.active_tab_id
        if not tab or (expected and expected["tab"] != tab):
            return None
        async with websockets.connect(ws_url, ping_interval=None) as ws:
            async def send(method, **args):
                return await sb._send_cdp(ws, method, args)
            frame = (await send("Page.getFrameTree"))["frameTree"]["frame"]
            if not frame.get("loaderId") or frame["url"] != sb.current_url:
                return None
            world = await send("Page.createIsolatedWorld", frameId=frame["id"], worldName="xod-approval")
            selector = f'[data-xod-idx="{index}"]'
            target = await send("Runtime.evaluate", contextId=world["executionContextId"],
                                expression=f"document.querySelector({json.dumps(selector)})")
            obj = target["result"]["objectId"]
            node = (await send("DOM.describeNode", objectId=obj))["node"]
            identity = dict(tab=tab, loader=frame["loaderId"], node=node["backendNodeId"],
                            url=frame["url"], index=index)
            if expected and any(expected[k] != v for k, v in identity.items()):
                return None
            result = await send("Runtime.callFunctionOn", objectId=obj, functionDeclaration=check,
                                arguments=[{"value": index}, {"value": expected["hash"] if expected else None},
                                           {"value": field}],
                                awaitPromise=True, returnByValue=True)
            value = result["result"].get("value")
            if expected:
                if field:
                    return value if isinstance(value, dict) and isinstance(value.get("questions"), list) else None
                return value is True
            if field and isinstance(value, dict):
                if value.get("kind")=="date":
                    identity["kind"]="date"
                identity["choices"] = value["choices"]
                value = value["hash"]
            return dict(identity, hash=value) if isinstance(value, str) and len(value) == 64 else None


async def stage(sb, index, label, owner):
    now = time.monotonic()
    for token in list(_tickets):
        if _tickets[token]["expires"] <= now or _tickets[token]["tab"] == sb.active_tab_id:
            del _tickets[token]
    if len(_tickets) >= 64 or not str(index).isascii() or not str(index).isdigit():
        return None
    try:
        ticket = await asyncio.wait_for(_check(sb, int(index)), 8)
    except Exception:
        return None
    if not ticket:
        return None
    token = secrets.token_urlsafe(24)
    _tickets[token] = dict(ticket, label=label, owner=owner, expires=now + _TTL)
    return token


async def consume(sb, pending, owner):
    ticket = _tickets.pop(pending.get("approval_token"), None)
    if (not ticket or ticket["expires"] <= time.monotonic() or ticket["owner"] != owner
            or any(pending.get(k) != ticket[k] for k in ("label", "url", "index"))):
        return False
    try:
        return bool(await asyncio.wait_for(_check(sb, ticket["index"], ticket), 10))
    except Exception:
        return False
