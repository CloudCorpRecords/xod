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
  const button = this;
  const selector = '[data-xod-idx="' + index + '"]';
  const snapshot = () => {
    if (!button.isConnected || !button.matches(selector) ||
        document.querySelectorAll(selector).length !== 1 ||
        button.matches(':disabled,[aria-disabled="true"]') ||
        button.closest('[hidden],[inert]') || !button.getClientRects().length ||
        getComputedStyle(button).visibility !== 'visible') return null;
    const controls = Array.from(document.querySelectorAll('input,select,textarea,[contenteditable]'));
    if (field) {
      const label = e => e.labels?.length === 1 ? e.labels[0].innerText.trim() : null;
      if (!button.matches('input,textarea') || !['text','textarea'].includes(button.type) ||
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
    return JSON.stringify([location.href, document.title, text, values,
      button.tagName, button.id, button.name, button.type, button.value, button.innerText,
      button.getAttribute('aria-label'), button.getAttribute('role'), button.href,
      button.placeholder, button.autocomplete, button.formAction, button.formMethod, button.formTarget,
      form?.id, form?.action, form?.method, form?.target, form?.enctype]);
  };
  const before = snapshot();
  if (!before || before.length > 500000 || !crypto.subtle) return null;
  const bytes = await crypto.subtle.digest('SHA-256', new TextEncoder().encode(before));
  const hash = Array.from(new Uint8Array(bytes), n => n.toString(16).padStart(2,'0')).join('');
  if (snapshot() !== before) return null;
  if (!expected) return hash;
  if (expected !== hash) return null;
  if (field) {
    if (!field.value || (button.maxLength >= 0 && field.value.length > button.maxLength)) return null;
    button.value = field.value;
    button.dispatchEvent(new Event('input', {bubbles:true}));
    button.dispatchEvent(new Event('change', {bubbles:true}));
    await new Promise(resolve => setTimeout(resolve, 150));
    return button.isConnected && button.value === field.value && button.validity.valid;
  }
  button.click();
  return true;
}
"""


async def _check(sb, index, expected=None, *, field=None):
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
            result = await send("Runtime.callFunctionOn", objectId=obj, functionDeclaration=_CHECK,
                                arguments=[{"value": index}, {"value": expected["hash"] if expected else None},
                                           {"value": field}],
                                awaitPromise=True, returnByValue=True)
            value = result["result"].get("value")
            if expected:
                return value is True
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
