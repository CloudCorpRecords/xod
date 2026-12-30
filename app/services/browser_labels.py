"""Read explicit page-label requests directly from a stable, claimed tab."""
import asyncio
import re

_REQUEST = re.compile(
    r"(?:please )?(?:go to|open|visit|navigate to) (https://\S+?)"
    r"(?: and |, (?:then )?|\. )"
    r"(?:tell me|read(?: me)?|show me|give me|what(?:'s| is)) (?:the |its )?"
    r"(main heading|first heading|page heading|page title|title|visible headings|section headings)"
    r"(?: (?:on|of) (?:this|the) page)?[.!?]?", re.I)
_SNAPSHOT = r"""(() => {
    const root = document.querySelector('main,[role=main],article') || document.body;
    const heads = [...root.querySelectorAll('h1,h2,h3,h4,h5,h6,[role=heading]')]
      .filter(h=>h.getClientRects().length && !h.closest('nav,footer,aside,[hidden],[aria-hidden=true]')
        && getComputedStyle(h).visibility==='visible')
      .map(h=>[+(h.getAttribute('aria-level')||h.tagName[1])||2,h.innerText.trim().replace(/\s+/g,' ')])
      .filter(([level,t])=>t).slice(0,31);
    return {url:location.href,title:document.title,heads,ready:document.readyState==="complete",
            hasText:!!root.innerText?.trim()};
})()"""


def requested_url(goal):
    match = _REQUEST.fullmatch(" ".join(goal.split()))
    return match[1] if match else None


async def read(browser, goal):
    match = _REQUEST.fullmatch(" ".join(goal.split()))
    if not match or match[1]!=browser.current_url:
        return
    tab = browser.claimed_tab_id
    if not tab or tab!=browser.active_tab_id:
        return
    async def snapshot():
        result = (await browser.evaluate_js(_SNAPSHOT)).get("result")
        if (isinstance(result,dict) and tab==browser.active_tab_id==browser.claimed_tab_id
                and result.get("url")==browser.current_url==match[1]):
            return result
    data = await snapshot()
    if not data:
        return
    await asyncio.sleep(.15)
    if await snapshot()!=data:
        return
    from app.services.web_watch import _plain
    kind=match[2].lower()
    heads=data.get("heads",[])
    if kind.endswith("title"):
        labels=[data.get("title")]
    elif not heads and data.get("ready") and data.get("hasText"):
        # A title does not establish that the requested page heading exists.
        return False
    elif not heads or len(heads)>30:
        return
    elif kind.endswith("headings"):
        labels=[title for level,title in heads if kind=="visible headings" or level>1]
    elif kind=="first heading":
        labels=[heads[0][1]]
    else:
        level=min(h[0] for h in heads)
        labels=[label for rank,label in heads if rank==level]
        if len(labels)!=1:
            return
    if labels and all(label and len(label)<=220 for label in labels):
        return "\n".join(("- " if len(labels)>1 else "")+_plain(t) for t in labels)


# Sphinx documents can have separate introduction versions for a module,
# its classes, and individual attributes. Only read the module's own note.
_MODULE_NOTE = r"""(() => {
    const shown = el => el.getClientRects().length && !el.closest('[hidden],[aria-hidden=true]')
        && getComputedStyle(el).visibility === 'visible';
    const headings = [...document.querySelectorAll('section[id^="module-"] > h1 code.py-mod')].filter(shown);
    if (headings.length !== 1) return null;
    const section = headings[0].closest('section');
    const name = headings[0].innerText.trim();
    if (section.id !== 'module-' + name) return null;
    const notes = [...section.querySelectorAll(':scope > .versionadded > p > .versionmodified.added')].filter(shown);
    const hints = [...section.querySelectorAll('.versionadded .versionmodified.added')].filter(shown);
    return {name, url:location.href, note:notes.length === 1 ? notes[0].innerText.trim() : null,
            hint:!notes.length && hints.length === 1 ? hints[0].innerText.trim() : null};
})()"""


async def _python_release(browser, url, name, version):
    """A member annotation suggests a release to check, but never proves it."""
    import json
    import websockets
    from app.services.surface_policy import check_browser_allowed
    module = re.fullmatch(r"(https://docs\.python\.org/(?:\d+(?:\.\d+)?)/)library/([\w.]+)\.html", url)
    if not module or name != module[2] or not re.fullmatch(r"\d{1,2}\.\d{1,2}", version):
        return
    release = module[1] + "whatsnew/" + version + ".html"
    if check_browser_allowed(release, browser.browser_mode):
        return
    script = r"""(async ([page, release, name]) => {
        if (location.href !== page) return false;
        const res = await fetch(release, {credentials:'omit',redirect:'error',signal:AbortSignal.timeout(6000)});
        if (!res.ok || res.url !== release) return false;
        const doc = new DOMParser().parseFromString(await res.text(), 'text/html');
        const added = doc.querySelector('section#new-modules');
        if (!added || location.href !== page) return false;
        return [...added.querySelectorAll('a[href]')].some(a =>
            a.textContent.trim() === name && new URL(a.getAttribute('href'),release).href === page+'#module-'+name);
    })(""" + json.dumps([url, release, name]) + ")"
    try:
        async with websockets.connect(await browser._get_active_tab_ws_url(), open_timeout=2) as ws:
            result = await browser._send_cdp(ws, "Runtime.evaluate", {
                "expression":script, "returnByValue":True, "awaitPromise":True}, timeout=8)
            if result.get("result", {}).get("value") is True:
                return release + "#new-modules"
    except (OSError, RuntimeError, TimeoutError, websockets.exceptions.WebSocketException):
        return


async def module_version(browser, goal):
    from app.services import browser_choice
    from urllib.parse import urlsplit
    lookup = browser_choice._LOOKUP.search(goal)
    if not lookup or browser_choice._NOT_LOOKUP.search(goal) or not re.fullmatch(r"(?:which|what) (?:Python )?version (?:added|introduced) it",
                                      lookup["question"], re.I):
        return
    tab, url = browser.claimed_tab_id, browser.current_url
    if (not tab or tab != browser.active_tab_id or not url.startswith("https://")
            or re.search(r"[?#\s<>]", url) or urlsplit(url).username is not None):
        return
    async def snapshot():
        result = (await browser.evaluate_js(_MODULE_NOTE)).get("result")
        if (isinstance(result, dict) and tab == browser.claimed_tab_id == browser.active_tab_id
                and browser.current_url == result.get("url") == url
                and str(result.get("name", "")).casefold() == lookup["topic"].casefold()):
            return result
    first = await snapshot()
    if not first:
        return
    await asyncio.sleep(.15)
    note = re.fullmatch(r"(?:Added|New) in version (\d+(?:\.\d+){1,3})\.?", first.get("note") or first.get("hint") or "")
    if not note:
        return False
    evidence = ""
    if not first.get("note"):
        release = await _python_release(browser, url, first["name"], note[1])
        if not release:
            return False
        evidence = f" and {release}"
    if first != await snapshot():
        return False
    return f'{first["name"]} was added in version {note[1]}. See {url}{evidence}'
