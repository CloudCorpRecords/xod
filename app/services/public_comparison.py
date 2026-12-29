"""Bounded first pass for explicit public comparisons, before general research."""
import asyncio
import re
from urllib.parse import urlsplit
from app.services import web_research as research, web_watch


async def source(task):
    match = re.fullmatch(r"Research public (.+?) for (.+)\.", task)
    if not match:
        return
    topic, name = match.groups()
    topic = topic.lower()
    slug = re.sub(r"[^a-z0-9]", "", name.lower())
    if len(slug) < 3:
        return
    query = "license" if topic.lower() == "licenses" else topic
    keywords = {
        "license": r"licen[cs]|copyright|public domain|redistribut",
        "pricing": r"pricing|price|\$\d|per month",
        "prices": r"pricing|price|\$\d|per month",
        "system requirements": r"requirements|minimum|recommended",
    }.get(query.lower(), re.escape(query))
    relevant = re.compile(keywords, re.I)
    seeds = await research.discover(name+" "+query)
    # Only follow discovered links within the same named project host.
    # A name match is a routing hint and never establishes ownership.
    def matches(url):
        host = (urlsplit(url).hostname or "").lower().split(".")
        return len(host) >= 2 and host[-2] == slug and not urlsplit(url).query and research.safe(url)

    candidates = [u for u in seeds if matches(u)]
    seen = set()
    while candidates and len(seen)<3:
        url = candidates.pop(0)
        if url in seen:
            continue
        seen.add(url)
        try:
            page = await web_watch.observe(url,research=True)
        except (ValueError, ConnectionError, TimeoutError):
            continue
        landed = page["url"]
        if not matches(landed) or not research.allowed({"urls":[url]},landed):
            continue
        seen.add(landed)
        if relevant.search(page["title"]+" "+urlsplit(landed).path):
            facts = list(dict.fromkeys(p for p in page.get("bodyText",[]) if relevant.search(p)))
            if facts:
                return {"url":landed,"title":page["title"],"passages":facts[:4]}
        links = [u for u,t in page["links"] if u not in seen and matches(u)
                 and urlsplit(u).netloc == urlsplit(landed).netloc and not urlsplit(u).query
                 and relevant.search(t+" "+urlsplit(u).path)]
        candidates = list(dict.fromkeys(links+candidates))


async def lookup(task):
    try:
        return await asyncio.wait_for(source(task),45)
    except Exception:
        return None
