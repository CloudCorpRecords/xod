"""Verify mailbox search and selection for named subjects and partial clues."""
import asyncio
import hashlib
import json
import re
import time
from urllib.parse import urljoin, urlsplit

from app.services import surface_policy

_REPLY = re.compile(r"(?:please )?(?:open|use|pick) (?:mail )?result #?([1-9])(?: and save (?:it )?as ([\w.-]+\.(?:csv|json)))?[.!]?", re.I)
_ORDINALS = ("first","second","third","fourth","fifth","sixth","seventh","eighth","ninth")
_ORDINAL = re.compile(r"(?:please )?(?:(?:open|use|pick|choose|read) )?(?:the )?("
                      + "|".join(_ORDINALS) + r")(?: one| result| email| message)?(?: please)?[.!]?",re.I)
_KIND = re.compile(r"\b(survey|questionnaire|invoice|receipt|itinerary|invitation|statement|booking|reservation|confirmation)s?\b", re.I)
_UNCERTAIN = re.compile(r"\b(?:can['’]?t remember|don['’]?t remember|forgot|not sure|think it|might (?:be|have)|something (?:about|like)|only remember|roughly)\b", re.I)
_SKIP = {"the", "a", "an", "and", "for", "from", "my", "about", "was", "is", "it", "that", "invitation", "invite",
         "called", "mail", "email", "something", "like", "had", "in", "title", "subject", "line", "name", "word", "words",
         "i", "only", "remember", "maybe", "think", "might", "have", "been", "there", "some", "to", "today"}
_EXCLUDE = re.compile(r"\b(?:expired|cancelled|canceled|superseded|unsubscribe|delete|verify|password|sign in|spam|pay now|submit|approve|accept|reject|download|forward)\b", re.I)


_BOX = r"(?:my |the )?(?:inbox|mail|email|gmail)"
_TITLE = r"""(?:the )?(?P<date>today['’]s )?(?:(?:email|message) (?:titled|called|with (?:the )?subject) )?(?P<title>"[^"\n]{1,90}"|“[^”\n]{1,90}”|[\w-]+(?: [\w-]+){0,9}?)"""
_END = r"(?=$|[.,?!](?: |$)| (?:and |then )(?:follow|fill|click|open its|use|read|tell|summarize)\b)"
_ADDRESS = r"[\w.%+-]{1,64}@[\w.-]{1,120}\.[a-z]{2,24}"
_SENDER_REPLY = re.compile(
    rf"(?:(?:please )?(?:open |use |pick )?(?:the (?:one|message|email) )?from )?({_ADDRESS})"
    r"(?: and save (?:it )?as ([\w.-]+\.(?:csv|json)))?[.!]?", re.I)
_NAMED = [
    re.compile(rf"\bopen {_TITLE} from (?P<sender>{_ADDRESS}) in {_BOX}{_END}", re.I),
    re.compile(rf"\b(?:in {_BOX},? |(?:go to|check) {_BOX} and )open {_TITLE} from (?P<sender>{_ADDRESS}){_END}", re.I),
    re.compile(rf"\bsearch {_BOX} for (?P<kind>\w+)(?:\. |,? (?:then|and) )open {_TITLE}{_END}", re.I),
    re.compile(rf"\bopen {_TITLE} (?:in|from) {_BOX}{_END}", re.I),
    re.compile(rf"\b(?:in {_BOX},? |(?:go to|check) {_BOX} and )open {_TITLE}{_END}", re.I),
]


def _named(goal):
    """A named message requires an explicit open instruction and an ordered subject."""
    if re.search(r"\b(?:unless|if|except|only when)\b", goal, re.I):
        return None
    if re.search(r"\b(?:not|never|don['’]?t|avoid|skip) (?:\w+ ){0,4}(?:open|search)\b", goal, re.I):
        return None
    for pattern in _NAMED:
        match = pattern.search(goal)
        if not match:
            continue
        title = match["title"].strip('"“”')
        quoted = title != match["title"]
        kind = _KIND.search(title)
        if (not quoted and not kind) or _EXCLUDE.search(title) or not re.fullmatch(r"[\w-]+(?: [\w-]+){1,11}", title):
            return None
        words = set(title.casefold().split())
        if not quoted and (words & {"and", "or", "then", "from"} or not words - _SKIP - {kind[1].casefold()}):
            return None
        query = match.groupdict().get("kind")
        if query and (not kind or query.casefold() != kind[1].casefold()):
            return None
        request = (query or title).casefold(), title.casefold(), bool(match["date"])
        sender = match.groupdict().get("sender")
        return (*request, sender.casefold()) if sender else request


def intent(goal):
    if (not re.search(r"\b(?:inbox|mail|email|gmail)\b", goal, re.I)
            or re.search(r"\b(?:all|every|each|compare|list|delete|forward|pay|unsubscribe)\b", goal, re.I)):
        return None
    normalized = " ".join(goal.split())
    uncertain = _UNCERTAIN.search(normalized)
    if not uncertain:
        named = _named(normalized)
        if named:
            return named
    # Keep mailbox identity separate from a remembered sender. Neither previews
    # nor subject text constitute sender evidence.
    goal = re.sub(rf"\bsigned in as {_ADDRESS}", "", normalized, flags=re.I)
    sender = re.search(rf"\bfrom ({_ADDRESS})(?= |$|[.,?!;](?: |$))", goal, re.I)
    if sender:
        if (goal.count("@") != 1 or re.search(r"\b(?:unless|if|except|or|avoid|skip)\b", goal, re.I)
                or re.search(r"\b(?:not|never|don['’]?t) (?:\w+ ){0,5}(?:from|open|find|search|use)\b", goal, re.I)):
            return None
        prefix = goal[:sender.start()].rstrip()
        suffix = goal[sender.end():]
        goal = prefix + suffix
    elif "@" in goal:
        return None
    elif not uncertain:
        # A named topic plus an explicit open request is enough. Never
        # discard an unrecognized sender or a condition to make it fit.
        direct = re.fullmatch(
            rf"(?:in (?:my )?(?:chrome|browser)(?: browser)?,?\s+)?(?:please )?"
            rf"(?:search|check) {_BOX}\s+for (?:a |an |the )?{_KIND.pattern} about "
            r"([\w-]+(?: [\w-]+){0,7})(?:[.,] | and | then )(?:then )?open it\b.*",
            goal,re.I)
        if (not direct or re.search(r"\b(?:from|or|except|unless|only|if|not|never|don['’]t open)\b",goal,re.I)):
            return None
    match = _KIND.search(goal)
    if not match:
        return None
    if sender:
        # Do not broaden a specific subject, or treat an unrelated address
        # elsewhere in the request as a filter.
        direct = rf"\b(?:find|open|locate|look for|search {_BOX} for) (?:(?:that|the|a|an|my) )?{re.escape(match[0])}$"
        clue = r"\b(?:think it was|might be|it was|it came|only remember it was)$"
        if not (re.search(direct, prefix, re.I) or
                (uncertain and re.search(clue, prefix, re.I) and re.search(r"\b(?:find|open|search|look for|locate)\b", prefix, re.I))):
            return None
    kind = match[1].casefold()
    hint = re.search(r"\b(?:about|something like|only remember|subject (?:had|included)|think it was from|might be from)\s+([^.,?!;\n]{1,80})", goal, re.I)
    terms = set()
    if hint:
        phrase = re.split(r"\s+(?:then|and (?:open|follow|fill|click)|but|please)\b", hint[1], flags=re.I)[0]
        terms = set(re.findall(r"\w+", phrase.casefold())) - _SKIP - {kind}
    if not sender and not uncertain and not terms:
        return None
    request = kind, terms, bool(re.search(r"\btoday\b", goal, re.I))
    if sender:
        return (*request, sender[1].casefold())
    return request


def draft_values(goal, request):
    """Parse all literal edits from the original survey request."""
    if (not request or request[0] not in ("survey","questionnaire")
            or not re.search(r"\bdraft\b",goal,re.I)
            or re.search(r"https?://|(?<![@\w.-])[\w-]+\.[a-z]{2,}\b|"
                         r"\b(?:unless|except|avoid|instead|if|skip|never|password|passcode|otp|payment)\b",goal,re.I)):
        return None
    kind=request[0]
    follow = re.search(rf"(?:^|[.!?]\s+|\bthen\s+)(?:please\s+)?(?:open|follow|click)\s+"
                       rf"(?:the |its |that )?{kind} link(?:[.!?,]\s+| and )", goal, re.I)
    if not follow:
        return None
    # Consume the whole suffix. Searching for individual matches would silently
    # skip malformed instructions between two otherwise valid fields.
    tail = " ".join(goal[follow.end():].split()).rstrip(".!")
    # Keep punctuation and conjunctions inside quoted answers literal.
    quoted = {}
    def protect(match):
        token = f"@{len(quoted)}"
        quoted[token] = match[1]
        return token
    if "@" in tail:
        return None
    tail = re.sub(r'''["“]([\w.,!? '’-]{1,150})["”]''', protect, tail)
    # Protect only explicit option lists before splitting the separate field
    # instructions. Keep the list typed so it cannot become a text entry.
    def choices(match):
        names = re.split(r", (?:and )?| and ",match["items"],flags=re.I)
        values = tuple(quoted.get(name, name) for name in names)
        if (not 2 <= len(values) <= 8 or len(", ".join(values)) > 60
                or len({v.casefold() for v in values}) != len(values)
                or any(not v.strip() or v != v.strip() or "," in v for v in values)):
            return match[0]
        token = f"@{len(quoted)}"
        quoted[token] = values
        return match["verb"] + token
    word = r"(?!(?:and|or|then|not|but|for|in|into|enter|put|type|fill|select|choose|pick|submit|both)\b)[\w-]+"
    option = rf"(?:@\d+|{word}(?: {word}){{0,4}})"
    tail = re.sub(rf"(?P<verb>\b(?:choose|select|pick) )(?:both )?"
                  rf"(?P<items>{option}(?:(?:, (?:and )?| and ){option}){{1,7}})(?= (?:for|in|into) )",
                  choices,tail,flags=re.I)
    clauses = re.split(r"(?:[.!?,] +(?:and )?| and | then )", tail, flags=re.I)
    if re.fullmatch(r"(?:please )?(?:do not|don['’]t) submit(?: it)?", clauses[-1], re.I):
        clauses.pop()
    if not clauses or not re.fullmatch(
            r"(?:please )?(?:leave|keep|stop)(?: it| the form| the survey)?(?: as| at| in)?(?: a| the)? draft(?: mode)?",
            clauses.pop(), re.I):
        return None
    edits = {}
    for clause in clauses:
        verb = re.match(r"(?:then )?(?:please )?(?:fill in|enter|put|type|select|choose|pick) ", clause, re.I)
        if not verb and not edits:
            return None
        pair = re.fullmatch(r"(@\d+|[\w.-]+(?: [\w.-]+){0,4}?) (?:for|in|into) (?:the )?([\w-]+(?: [\w-]+){0,4})",
                            clause[verb.end():] if verb else clause, re.I)
        if not pair or re.search(r"\b(?:and|or|then|not|but|for|in|into|enter|put|type|fill|select|choose|pick|submit)\b",
                                 " ".join(pair.groups()), re.I):
            return None
        label = pair[2].casefold()
        if label in edits or len(pair[1]) > 60 or not 2 <= len(pair[2]) <= 50:
            return None
        value = quoted.get(pair[1], pair[1])
        if not value or (isinstance(value,str) and value != value.strip()):
            return None
        edits[label] = value
    return edits or None


def linked_draft(goal, request, elements, index):
    """Authorize the destination only from a unique matching link in the selected message."""
    edits = draft_values(goal, request)
    if not edits:
        return None
    kind = request[0]
    links=[el for el in elements if el.get("tag")=="a" and el.get("href")
           and re.search(rf"\b{kind}\b",el.get("text") or "",re.I)]
    if len(links)!=1 or links[0].get("index")!=index or not re.fullmatch(
            rf"(?:open |start |take |view |go to )?(?:the )?{kind}",links[0]["text"].strip(),re.I):
        return None
    return links[0]["href"], edits


def draft_link_plan(goal, request, elements):
    """Only plan an explicitly requested, unique survey link on a verified thread."""
    if not request or request[0] not in ("survey", "questionnaire"):
        return None
    for el in elements:
        index = el.get("index")
        if (el.get("tag") != "a" or el.get("is_disabled") or el.get("is_in_viewport") is not True
                or type(index) is not int or index < 1 or not el.get("href")):
            continue
        if not linked_draft(goal, request, elements, index):
            continue
        try:
            url = urlsplit(el["href"])
            if (url.scheme == "https" or (url.scheme == "http" and url.hostname in ("localhost", "127.0.0.1"))) and (
                    url.hostname and url.username is None and url.password is None):
                return dict(action="click", index=index)
        except ValueError:
            return None


def search(elements, request):
    boxes = [el for el in elements if el.get("type") in ("text", "search", None, "")
             and (el.get("type") == "search" or el.get("role") == "searchbox"
             or (el.get("tag") == "input" and el.get("type") in ("text", None, "")
                 and "search" in (el.get("label") or "").casefold().split()))
             and re.search(r"\b(?:mail|email|inbox|gmail)\b", el.get("label") or el.get("text") or "", re.I)
             and not el.get("value") and not el.get("is_disabled") and el.get("is_in_viewport") is not False]
    if len(boxes) == 1 and isinstance(boxes[0].get("index"), int):
        return dict(action="type", index=boxes[0]["index"], text=request[0], press_enter=True)


def candidates(url, elements, request):
    kind, terms, today = request[:3]
    required = request[3] if len(request) > 3 else None
    found = []
    for el in elements:
        label = " ".join((el.get("text") or el.get("label") or "").split())
        if _EXCLUDE.search(label):
            continue
        if isinstance(terms, str):
            # A displayed date is separate from a word inside the subject.
            dated = re.fullmatch(rf"(?:today (?:[-–—] )?{re.escape(terms)}|{re.escape(terms)} (?:[-–—] )?today)",
                                 label.casefold())
            if not dated and (today or label.casefold() != terms):
                continue
        else:
            words = set(re.findall(r"\w+", label.casefold()))
            if kind not in words or not terms <= words or (today and "today" not in words):
                continue
        if (len(label) > 160 or not isinstance(el.get("index"), int)
                or el.get("is_disabled") or el.get("is_in_viewport") is False):
            continue
        if el.get("role") == "row" and el.get("message_id") and not el.get("href"):
            sender = el.get("sender") or ""
            sender = sender.casefold() if isinstance(sender, str) and re.fullmatch(_ADDRESS, sender, re.I) else ""
            if required and required != sender:
                continue
            identity = ("row", el["message_id"])
            found.append((el["index"], label, (*identity, sender) if sender else identity))
            continue
        if required:
            continue
        if el.get("tag") != "a" or not el.get("href"):
            continue
        try:
            dest = urlsplit(urljoin(url, el["href"]))
            origin = urlsplit(url)
            if (dest.scheme not in ("http", "https") or dest.scheme != origin.scheme
                    or dest.netloc != origin.netloc or dest.username is not None):
                continue
        except ValueError:
            continue
        found.append((el["index"], label, el["href"]))
    return found


def checkpoint(sb, goal, found, text, profile=None, state=None):
    expected = surface_policy.expected_account_for(sb.current_url, profile or {}, goal)
    actual = surface_policy.extract_signed_in_identity(text)
    if state is not None:
        if state.get("url") != sb.current_url or state.get("busy"):
            return None
        accounts = state.get("accounts", [])
        if accounts:
            if len(accounts) != 1 or (actual and accounts[0].casefold() != actual.casefold()):
                return None
            actual = accounts[0]
    if (not expected or not actual or expected.casefold() != actual.casefold() or not sb.active_tab_id
            or sb.active_tab_id != sb.claimed_tab_id):
        return None
    data = [sb.browser_mode, sb.active_tab_id, sb.current_url, actual, goal, found]
    return hashlib.sha256(json.dumps(data, ensure_ascii=False).encode()).hexdigest()


def _senders(found):
    return [target[2] if isinstance(target, tuple) and len(target) == 3 else ""
            for _, _, target in found]


def _sender_key(address):
    return hashlib.sha256(address.casefold().encode()).hexdigest() if address else None


def pending(found, digest):
    # Bind the sender to the verified ordinal without keeping raw addresses.
    return dict(time=time.time(), count=len(found), digest=digest,
                sender_keys=[_sender_key(address) for address in _senders(found)])


def question(found):
    if len(found) < 2 or len(found) > 9:
        return "I couldn't narrow the results to one message. Please include a sender, date or more of the title."
    titles = [re.sub(r"[^\w ,.'’&()-]", " ", label) for _, label, _ in found]
    senders = _senders(found)
    if all(senders):
        titles = [f"{title} — {address}" for title, address in zip(titles, senders)]
    if len({" ".join(t.casefold().split()) for t in titles}) != len(titles):
        return "Several matching subjects look identical. Please give me a sender or date to distinguish them."
    hint = " You can also reply with the sender’s address." if all(senders) and len(set(senders)) == len(senders) else ""
    return ("Which message should I open? Reply with “Open result 2” for the second one." + hint + "\n\n"
            + "\n".join(f"{i}. {title}" for i, title in enumerate(titles, 1)))


_TOPIC_REPLY = re.compile(
    r"(?:please )?(?:(?:open|use|pick|choose|read) )?the "
    r"(?:(?:one|message|email) (?:about|mentioning) ([\w-]+(?: [\w-]+){0,5})"
    r"|([\w-]+(?: [\w-]+){0,5}) (?:one|message|email))(?: please)?[.!]?", re.I)


def choice_prompt(query):
    from app.services import desktop_resume
    text=query.strip()
    return bool(desktop_resume.command(text) or _ORDINAL.fullmatch(text) or _TOPIC_REPLY.fullmatch(text) or _SENDER_REPLY.fullmatch(text)
                or re.fullmatch(r"(?:number |#)?[1-9][.!]?",text,re.I)
                or re.match(r"(?:please )?(?:open|use|pick) (?:mail )?result #?\d",text,re.I))


def topic_number(found, topic):
    matches=[i for i,(_,label,_) in enumerate(found,1)
             if re.search(r"(?<!\w)"+re.escape(topic)+r"(?!\w)",label,re.I)]
    return matches[0] if len(matches)==1 else None


def reminder(count):
    return f"Which message should I open? Pick a number from 1 to {count} in the previous list."


def needs_reminder(query, prior):
    from app.services import browser_signin, desktop_resume
    if browser_signin.confirmation(query) or desktop_resume.command(query):
        return True
    topic = _TOPIC_REPLY.fullmatch(query.strip())
    if not topic or _ORDINAL.fullmatch(query.strip()):
        return False
    # This is only a preflight. Never click based on text in a chat reply.
    # Recompute the unique match against the live, verified result list.
    titles = re.findall(r"^[1-9]\. (.+)$",prior.get("mail_question",""),re.M)
    found = [(i, title.partition(" — ")[0], None) for i,title in enumerate(titles)]
    return len(found)!=prior["mail_results"]["count"] or not topic_number(found,topic[1] or topic[2])


def reply(query, last):
    remaining = re.fullmatch(r"(?:please )?(?:continue with|use) the remaining tab(?: and save (?:it )?as ([\w.-]+\.(?:csv|json)))?[.!]?", query.strip(), re.I)
    if remaining:
        if not last.get("chat_owner") or last.get("status") != "needs_input" or not last.get("pending_tab"):
            return {}
        return dict(popup=True, mission=last["mission_id"], destination=remaining[1])
    if last.get("mail_results") and re.fullmatch(r"(?:number |#)?[1-9][.!]?", query.strip(), re.I):
        query = "Open result " + re.search(r"[1-9]", query)[0]
    if last.get("mail_results"):
        ordinal = _ORDINAL.fullmatch(query.strip())
        if ordinal:
            query = f"Open result {_ORDINALS.index(ordinal[1].lower()) + 1}"
        topic = _TOPIC_REPLY.fullmatch(query.strip())
        if topic:
            clue = topic[1] or topic[2]
            info = last["mail_results"]
            if (last.get("status")!="needs_input" or not last.get("chat_owner")
                    or not 0 <= time.time()-info["time"] <= 600 or _EXCLUDE.search(clue)
                    or re.search(r"\b(?:not|except|instead|other|either|both|all|or|and)\b",clue,re.I)):
                return {}
            return dict(digest=info["digest"], topic=clue, mission=last["mission_id"],
                        destination=None, time=info["time"])
        sender = _SENDER_REPLY.fullmatch(query.strip())
        if sender:
            keys = last["mail_results"].get("sender_keys") or []
            key = _sender_key(sender[1])
            if keys.count(key) != 1 or not all(keys):
                return {}
            query = f"Open result {keys.index(key) + 1}" + (f" and save as {sender[2]}" if sender[2] else "")
        elif re.match(r"(?:(?:open|use|pick) )?(?:the (?:one|message|email) )?from \S+@", query.strip(), re.I):
            return {}
    match = _REPLY.fullmatch(query.strip())
    if not match:
        return {} if re.match(r"(?:please )?(?:open|use|pick) (?:mail )?result #?\d", query.strip(), re.I) else None
    info = last.get("mail_results") or {}
    if (last.get("status") != "needs_input" or not info or not last.get("chat_owner")
            or not 0 <= time.time() - info["time"] <= 600 or int(match[1]) > info["count"]):
        return {}
    return dict(digest=info["digest"], number=int(match[1]), mission=last["mission_id"],
                destination=match[2], time=info["time"])


# The normal model-facing observation truncates links and may include row
# controls instead of subjects. Keep full destinations in this local check.
_SCAN = r"""(expected, index) => {
    const visible = el => {
        const r = el.getBoundingClientRect();
        return r.width > 2 && r.height > 2 && r.top >= 0 && r.bottom <= innerHeight &&
            r.left < innerWidth && r.right > 0 && el.checkVisibility({opacityProperty:true, visibilityProperty:true}) &&
            !el.closest('[hidden],[aria-hidden=true],[inert]');
    };
    const busy = [...document.querySelectorAll('[aria-busy=true],[role=progressbar]')].some(visible);
    const rowSelector = 'tr,[role=row],[role=option][data-message-id]';
    const idSelector = '[data-thread-id],[data-legacy-thread-id],[data-message-id]';
    const elements = [], targets = [];
    for (const el of document.querySelectorAll('a[href],' + rowSelector)) {
        if (!visible(el) || el.closest('[aria-disabled=true],[disabled],nav,[role=navigation]')) continue;
        const anchor = el.matches('a[href]');
        let subject = el, message_id = null;
        if (!anchor) {
            const id = el.matches(idSelector) ? el : el.querySelector(idSelector);
            if (!id) continue;
            subject = el.querySelector('[data-subject],.bog,[data-thread-id],[data-legacy-thread-id]') || id;
            if (subject === el || !visible(subject) || subject.closest('a,button,input,[role=button],[role=checkbox]') ||
                subject.querySelector('a,button,input,[role=button],[role=checkbox]')) continue;
            message_id = id.dataset.threadId || id.dataset.legacyThreadId || id.dataset.messageId;
            if (!message_id || message_id.length > 512) continue;
        } else if (el.hasAttribute('download') || el.hasAttribute('ping') || el.getAttribute('role') === 'button') continue;
        const text = (subject.innerText || subject.getAttribute('aria-label') || '').replace(/\s+/g,' ').trim();
        if (!text || text.length > 160) continue;
        // A subject or preview can mention any address. Use only a visible
        // sender control on this very row, never arbitrary text or tooltips.
        let sender = null;
        if (!anchor) {
            const selector = location.hostname === 'mail.google.com'
                ? '.yW [email]' : '[data-sender-email]';
            const controls = [...el.querySelectorAll(selector)].filter(c =>
                c.closest(rowSelector) === el && !subject.contains(c) && !c.contains(subject) && visible(c));
            const addresses = new Set(controls.map(c =>
                (c.getAttribute(location.hostname === 'mail.google.com' ? 'email' : 'data-sender-email') || '').trim().toLowerCase()));
            if (addresses.size === 1) sender = [...addresses][0];
        }
        targets.push(subject);
        elements.push({index:targets.length, tag:el.localName, role:anchor?'link':'row',
            text, href:anchor?el.href:null, message_id, sender, is_in_viewport:true});
    }
    const accounts = new Set();
    // Only trust explicit account controls in the header, never an address in a subject.
    const controls = document.querySelectorAll('header [aria-label], [role=banner] [aria-label]');
    for (const el of controls) {
        if (!visible(el)) continue;
        const label = el.getAttribute('aria-label');
        if (!/^(?:signed in as|logged in as|account)[:\s]/i.test(label) &&
            !(location.hostname === 'mail.google.com' && /^Google Account:/i.test(label))) continue;
        for (const email of label.match(/[\w.%+-]+@[\w.-]+\.[a-z]{2,}/ig) || []) accounts.add(email.toLowerCase());
    }
    const state = {url:location.href, busy, elements, accounts:[...accounts].sort()};
    if (!expected) return state;
    const target = targets[index-1];
    if (!target || busy || JSON.stringify(state) !== JSON.stringify(expected)) return {found:false};
    const rect = target.getClientRects()[0];
    const top = rect && document.elementFromPoint(rect.x + rect.width/2, rect.y + rect.height/2);
    if (!top || !target.contains(top)) return {found:false};
    target.click();
    return {found:true, index, action:'click'};
}"""


def click_script(state, index):
    # Re-resolve and click in a single JS task. Never fall back to a stale
    # numbered node or a click at the center of a row full of toolbar buttons.
    return f"({_SCAN})({json.dumps(state)}, {int(index)})"


async def snapshot(sb):
    state = (await sb.evaluate_js(f"({_SCAN})()")).get("result")
    return state if isinstance(state, dict) and isinstance(state.get("elements"), list) else None


async def settled(sb, before, request, timeout=7):
    """Wait for asynchronous search without replaying Enter on a slow inbox."""
    deadline = time.monotonic() + timeout
    previous = None
    while True:
        state = await snapshot(sb)
        if not state or sb.active_tab_id != sb.claimed_tab_id:
            return None
        matches = candidates(state["url"], state["elements"], request)
        if (state == previous and not state["busy"] and matches
                and (not before or [m[1:] for m in matches] !=
                     [m[1:] for m in candidates(before["url"], before["elements"], request)])):
            return state
        if time.monotonic() >= deadline:
            return None
        previous = state
        await asyncio.sleep(.35)
