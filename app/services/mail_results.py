"""Evidence for choosing a message when a user remembers only part of its title."""
import hashlib
import json
import re
import time
from urllib.parse import urljoin, urlsplit

from app.services import surface_policy

_REPLY = re.compile(r"(?:please )?(?:open|use|pick) (?:mail )?result #?([1-9])(?: and save (?:it )?as ([\w.-]+\.(?:csv|json)))?[.!]?", re.I)
_KIND = re.compile(r"\b(survey|questionnaire|invoice|receipt|itinerary|invitation|statement|booking|reservation|confirmation)s?\b", re.I)
_UNCERTAIN = re.compile(r"\b(?:can['’]?t remember|don['’]?t remember|forgot|not sure|think it|might (?:be|have)|something (?:about|like)|only remember|roughly)\b", re.I)
_SKIP = {"the", "a", "an", "and", "for", "from", "my", "about", "was", "is", "it", "that", "invitation", "invite",
         "called", "mail", "email", "something", "like", "had", "in", "title", "subject", "line", "name", "word", "words",
         "i", "only", "remember", "maybe", "think", "might", "have", "been", "there", "some", "to", "today"}
_EXCLUDE = re.compile(r"\b(?:expired|cancelled|canceled|superseded|unsubscribe|delete|verify|password|sign in|spam|pay now|submit|approve|accept|reject|download|forward)\b", re.I)


def intent(goal):
    if (not re.search(r"\b(?:inbox|mail|email|gmail)\b", goal, re.I) or not _UNCERTAIN.search(goal)
            or re.search(r"\b(?:all|every|each|compare|list|delete|forward|pay|unsubscribe)\b", goal, re.I)):
        return None
    match = _KIND.search(goal)
    if not match:
        return None
    kind = match[1].casefold()
    hint = re.search(r"\b(?:about|something like|only remember|subject (?:had|included)|think it was from|might be from)\s+([^.,?!;\n]{1,80})", goal, re.I)
    terms = set()
    if hint:
        phrase = re.split(r"\s+(?:then|and (?:open|follow|fill|click)|but|please)\b", hint[1], flags=re.I)[0]
        terms = set(re.findall(r"\w+", phrase.casefold())) - _SKIP - {kind}
    return kind, terms, bool(re.search(r"\btoday\b", goal, re.I))


def search(elements, request):
    boxes = [el for el in elements if (el.get("type") == "search" or el.get("role") == "searchbox")
             and re.search(r"\b(?:mail|email|inbox|gmail)\b", el.get("label") or el.get("text") or "", re.I)
             and not el.get("value") and not el.get("is_disabled") and el.get("is_in_viewport") is not False]
    if len(boxes) == 1 and isinstance(boxes[0].get("index"), int):
        return dict(action="type", index=boxes[0]["index"], text=request[0], press_enter=True)


def candidates(url, elements, request):
    kind, terms, today = request
    found = []
    for el in elements:
        label = " ".join((el.get("text") or el.get("label") or "").split())
        words = set(re.findall(r"\w+", label.casefold()))
        if kind not in words or _EXCLUDE.search(label) or (today and "today" not in words):
            continue
        if (el.get("tag") != "a" or not el.get("href") or len(label) > 160 or not isinstance(el.get("index"), int)
                or el.get("is_disabled") or el.get("is_in_viewport") is False):
            continue
        try:
            dest = urlsplit(urljoin(url, el["href"]))
            origin = urlsplit(url)
            if (dest.scheme not in ("http", "https") or dest.scheme != origin.scheme
                    or dest.netloc != origin.netloc or dest.username is not None):
                continue
        except ValueError:
            continue
        # Do not let a partial overlap outrank an equally plausible subject.
        if terms <= words:
            found.append((el["index"], label, el["href"]))
    return found


def checkpoint(sb, goal, found, text, profile=None):
    expected = surface_policy.expected_account_for(sb.current_url, profile or {}, goal)
    actual = surface_policy.extract_signed_in_identity(text)
    if (not expected or not actual or expected.casefold() != actual.casefold() or not sb.active_tab_id
            or sb.active_tab_id != sb.claimed_tab_id):
        return None
    data = [sb.browser_mode, sb.active_tab_id, sb.current_url, actual, goal, found]
    return hashlib.sha256(json.dumps(data, ensure_ascii=False).encode()).hexdigest()


def question(found):
    if len(found) < 2 or len(found) > 9:
        return "I couldn't narrow the results to one message. Please include a sender, date or more of the title."
    titles = [re.sub(r"[^\w ,.'’&()-]", " ", label) for _, label, _ in found]
    if len({" ".join(t.casefold().split()) for t in titles}) != len(titles):
        return "Several matching subjects look identical. Please give me a sender or date to distinguish them."
    return ("Which message should I open? Reply with “Open result 2” for the second one.\n\n"
            + "\n".join(f"{i}. {title}" for i, title in enumerate(titles, 1)))


def reply(query, last):
    if last.get("mail_results") and re.fullmatch(r"(?:number |#)?[1-9][.!]?", query.strip(), re.I):
        query = "Open result " + re.search(r"[1-9]", query)[0]
    match = _REPLY.fullmatch(query.strip())
    if not match:
        return {} if re.match(r"(?:please )?(?:open|use|pick) (?:mail )?result #?\d", query.strip(), re.I) else None
    info = last.get("mail_results") or {}
    if (last.get("status") != "needs_input" or not info or not last.get("chat_owner")
            or not 0 <= time.time() - info["time"] <= 600 or int(match[1]) > info["count"]):
        return {}
    return dict(digest=info["digest"], number=int(match[1]), mission=last["mission_id"],
                destination=match[2], time=info["time"])
