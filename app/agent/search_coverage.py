"""Bounded second pass for explicit public comparisons in chat searches."""
import asyncio
import re

from app.services import user_memory

_NAME = r"[A-Z][\w-]*(?: [A-Z][\w-]*){0,3}"
_PAIR = re.compile(
    rf"^(?i:(?:please )?compare )({_NAME}|[a-z][\w-]*) (?i:and|with|vs\.?|versus) ({_NAME}|[a-z][\w-]*)"
    r"(?:[ :,-]+)(?P<topic>[a-z].{2,})$")
_VS = re.compile(r"^([\w-]+) (?i:vs\.?|versus) ([\w-]+)[ :,-]+(.{3,})$")
_FOR = re.compile(rf"^(?i:compare )(.{{3,70}}?) (?i:for|between|of) ({_NAME}) (?i:and|vs\.?|versus) ({_NAME})[?.!]*$")
_RESTRICTED = re.compile(
    r"\b(?:my|our|private|local|inbox|account|address|password|email|without|only|except|"
    r"never|not|no|avoid|don['’]t|ignore|instead|skip|offline|once|single|limit|stop|one search|"
    r"at most|just|solely|before|after|until|must|cannot|restrict|exactly|further)\b|[^\w ?!.,:’'-]|\d{5}", re.I)


def subjects(question):
    """Only reuse literal subjects and keywords from a public question."""
    if len(question) > 240 or _RESTRICTED.search(question) or user_memory.SECRET_RE.search(question):
        return {}
    match = _FOR.fullmatch(question)
    if match:
        topic, a, b = match.groups()
    else:
        match = _PAIR.fullmatch(question) or _VS.fullmatch(question)
        if not match:
            return {}
        a, b, topic = match.groups()
    topic = re.split(r"[.!?]", topic, 1)[0].strip()
    if (a.casefold() == b.casefold() or not topic or len(topic) > 80
            or re.search(r"\b(and|vs|versus|or|then)\b", topic, re.I)):
        return {}
    return {name: f"{name} {topic}" for name in (a,b)}


def covered(name, question, hit):
    """A relevance check, not a claim of truth. Previews never count as page text."""
    text = hit.get("content")
    if not isinstance(text, str) or not text.strip() or hit.get("error") or hit.get("ok") is False:
        return False
    label = str(hit.get("title") or "") + " " + str(hit.get("url") or "")
    named = re.compile(r"(?<!\w)" + re.escape(name).replace(r"\ ", r"[\s-]+") + r"(?!\w)", re.I)
    targets = subjects(question)
    # A comparison headline alone does not support both sides.
    label_match = named.search(label) and not any(
        other != name and other.casefold() in label.casefold() for other in targets)
    topic = targets.get(name, "")[len(name):]
    keywords = {w.rstrip("s") for w in re.findall(r"\w{3,}", topic.lower())} - {
        "for", "the", "and", "with", "their", "current", "how", "what", "which", "are",
        "policie", "policy", "time", "period", "deadline", "window", "rule"}
    units = re.search(r"\bhow many (days?|hours?|months?|years?|weeks?|minutes?)\b", question, re.I)
    for passage in re.split(r"[\n.!?]+", text[:16000]):
        if not (label_match or named.search(passage)):
            continue
        if units:
            if keywords and not any(k in passage.casefold() for k in keywords):
                continue
            unit = units[1].lower().rstrip("s")
            if not re.search(rf"\b\d+[\s-]+{unit}s?\b", passage, re.I):
                continue
        elif re.search(r"\b(?:prices?|pricing|how much|costs?)\b", question, re.I):
            if not re.search(r"[$€£]\s*\d|\d\s*(?:usd|eur|gbp|dollars?)\b|\bfree\b", passage, re.I):
                continue
        elif keywords and not any(k in passage.casefold() for k in keywords):
            continue
        return True
    return False


async def recover(find, focus, subject, question, hits, budget):
    """One targeted search and up to two reads. Keep successful initial reads."""
    from app.services import web_reader
    try:
        response = await asyncio.wait_for(find(focus), timeout=12)
    except asyncio.TimeoutError:
        response = {"error": "Follow-up search timed out."}
    rows = [dict(h) for h in response.get("results") or [] if isinstance(h, dict)
            and isinstance(h.get("url"), str) and h["url"].startswith(("http://", "https://"))
            and not h.get("error") and h.get("ok") is not False][:8]
    existing = {h.get("url") for h in hits if h.get("content") and any(
        covered(other, question, h) for other in subjects(question) if other != subject)}
    candidates = [h for h in rows if h["url"] not in existing]
    extra = web_reader.pick_pages(candidates, 2)
    urls = [h.get("open") or h["url"] for h in extra]
    read_count = 0
    if urls:
        async for i, page in web_reader.read_stream(urls, focus, budget):
            if page.get("ok") and str(page.get("content") or "").strip():
                extra[i]["content"] = page["content"]
                if str(page.get("url") or "").startswith(("http://", "https://")):
                    extra[i]["url"] = page["url"]
                read_count += 1
    for row in rows:
        row.pop("open", None)
    result = {"results": rows, "provider": response.get("provider") or "browser", "pages_read": read_count}
    if response.get("error"):
        result["error"] = response["error"]
        return result, None
    best = next((h for h in rows if covered(subject, question, h)), None)
    return result, best


def prioritized(targets, question, hits):
    """Put one supporting page per subject ahead of incidental matches."""
    chosen = []
    for name in targets:
        hit = next((h for h in hits if covered(name, question, h)), None)
        if hit and hit not in chosen:
            chosen.append(hit)
    return chosen + [h for h in hits if h not in chosen]


def missing(targets, question, hits):
    return {name: q for name, q in targets.items() if not any(covered(name, question, h) for h in hits)}
