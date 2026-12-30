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
    return {url:location.href,title:document.title,heads};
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
