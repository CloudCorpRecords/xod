"""Small, source-labelled job facts. Never replay a chat as browser instructions."""
from contextlib import closing
import re
import time

from app.services import user_memory

_FIELDS = {
    "preferred_schedule": (r"my preferred (?:work )?schedule is", r"days|nights|evenings|weekends|flexible hours"),
    "preferred_work_arrangement": (r"my preferred work arrangement is", r"remote|hybrid|on-site|in-office"),
    "preferred_employment_type": (r"my preferred employment type is", r"full-time|part-time|contract|temporary"),
    "full_name": (r"(?:my )?(?:full )?name is", r"[^\W\d_][^\W\d_'.-]*(?:[ '-][^\W\d_][^\W\d_'.-]*){1,4}"),
    "email": (r"(?:my )?e-?mail(?: address)? is", r"[\w.+-]+@[\w.-]+\.[a-z]{2,20}"),
    "phone": (r"(?:my )?(?:mobile |cell )?phone(?: number)? is", r"\+?[\d(][\d .()-]{6,20}\d"),
    "location": (r"i live in|lives in|i(?: am|'m) based in|(?:my )?city is", r"[^\W\d_][^\W\d_ -]{1,36}(?:, [^\W\d_][^\W\d_ -]{1,25})?"),
    "github": (r"(?:my )?github(?: profile| url)? is", r"https://github\.com/[a-z0-9-]{1,39}/?"),
    "linkedin": (r"(?:my )?linkedin(?: profile| url)? is", r"https://(?:www\.)?linkedin\.com/in/[\w-]{1,80}/?"),
    "years_of_experience": (r"i have|has", r"[1-9]\d? years? of (?:professional |work )?experience"),
}
_PATTERNS = {k: re.compile(rf"(?:{a})\s+({b})[.!]?", re.I) for k, (a, b) in _FIELDS.items()}
_CHAT = re.compile(r"\b(?:previous|past|earlier|prior|other|our|my|old)\s+(?:chats?|conversations?|messages?)\b", re.I)
_JOB = re.compile(r"\b(?:job application|apply (?:to|for) .{0,150}\b(?:role|job|position)|application for (?:the |this )?(?:job|role|position))\b", re.I)


def introduction_source(goal):
    """A single explicit first-person work statement for a short job introduction."""
    if not (re.search(r"\b(?:applying|apply)\s+for\b.{0,100}\b(?:role|position|job)\b", goal, re.I)
            and re.search(r"\b(?:two|2)[ -]sentence (?:self[- ])?intro(?:duction)?\b", goal, re.I)):
        return None
    facts = re.findall(
        r"(?:^|(?<=[.?!:\n])\s*)(I (?:[\w-]+ed|was|have|led|ran|built|wrote|spent|taught|sold|made|drove)"
        r" [^.!?\n]{3,240}\.)(?=\s|$)", goal, re.I)
    if len(facts) != 1 or user_memory.SECRET_RE.search(facts[0]):
        return None
    if re.search(r"\b(?:example|sample|fictional|instead|ignore|hypothetical|not|never|don't)\b", goal, re.I):
        return None
    return facts[0]


def application(goal):
    return bool(_JOB.search(goal) and not re.search(
        r"\b(?:do not (?!submit)|don't (?!submit)|never (?!submit)|without (?!submitting)|avoid|skip|ignore|only)\b", goal, re.I))


def _extract(text, raw):
    text = text.strip()
    if len(text) > 240 or user_memory.SECRET_RE.search(text):
        return
    if raw and not re.match(r"^(?:my |i |i'm )", text, re.I):
        return
    if re.search(r"\b(?:not|instead|sample|fake|and|or|ignore|send|upload|submit|delete)\b", text, re.I):
        return
    for key, pattern in _PATTERNS.items():
        match = pattern.fullmatch(text)
        if match:
            value = match[1].rstrip(".")
            if key == "years_of_experience":
                value = value.split()[0]
            return key, value


def collect(current, goal=""):
    """Stored profile wins. Conflicts are omitted. Raw lookback is opt-in per request."""
    data = user_memory.load()
    if not data["settings"].get("recall", True):
        return {}, {}
    candidates = {}
    def consider(text, source, raw=False):
        pair = _extract(text, raw)
        if pair:
            key, value = pair
            if not str(current.get(key) or "").strip():
                candidates.setdefault(key, {}).setdefault(value.casefold(), (value, source))

    for fact in data["facts"]:
        if fact.get("source") in ("you said", "you said, from your phone", "you edited"):
            consider(str(fact.get("text") or ""), "saved personal memory")
    for text, raw in _history(data, goal):
        consider(text, "your earlier chat", raw)
    fields, sources = {}, {}
    for key, choices in candidates.items():
        if len(choices) == 1:
            fields[key], sources[key] = next(iter(choices.values()))
    return fields, sources


_LABELS = {"full name": "full_name", "your name": "full_name", "email": "email",
           "email address": "email", "phone": "phone", "phone number": "phone",
           "location": "location", "current location": "location", "github": "github",
           "github url": "github", "linkedin": "linkedin", "linkedin url": "linkedin",
           "linkedin profile": "linkedin", "years of experience": "years_of_experience"}


def entries(elements, profile):
    """Only map simple contact fields, never attestations, file uploads or submit controls."""
    fields = []
    seen = set()
    for el in elements:
        if el.get("tag") != "input" or el.get("is_disabled") or el.get("is_in_viewport") is False:
            continue
        kind = (el.get("type") or "text").lower()
        if kind == "password":
            return []
        if kind not in ("email", "text", "tel", "url", "number"):
            continue
        label = (el.get("label") or el.get("text") or "").strip(" *:\n").casefold()
        key = _LABELS.get(label)
        if not key or not isinstance(el.get("index"), int):
            continue
        if key in seen:
            return []
        seen.add(key)
        value = str(profile.get(key) or "").strip()
        if value and len(value) <= 160 and not re.search(r"[\r\n]", value):
            fields.append((el, key, value))
    return fields


def menu(fields):
    options = []
    labels = []
    for el, key, value in fields:
        if not el.get("value"):
            options.append(dict(action="type", index=el["index"], text=value))
            labels.append(key.replace("_", " "))
    prompt = ("The applicant requested a job application draft. The following blank fields "
              "have verified matches in the applicant profile: " + ", ".join(labels) +
              ". Plan: fill only those matches, leave unknown fields blank, and stop before submission. "
              "Does this plan meet the draft request? Answer YES or NO only.")
    return (prompt, options) if options else None


_CURRENT_ROLE = re.compile(
    r"(?:my current (?:job )?title is|i (?:currently )?work as an?|i(?: am|['’]m) currently an?) "
    r"([a-z][a-z0-9+# -]{1,54})[.!]?", re.I)


def _valid_title(title):
    return (re.fullmatch(r"[a-z][a-z0-9+# -]{1,54}", title, re.I)
            and not user_memory.SECRET_RE.search(title)
            and not re.search(r"\b(?:and|or|not|never|ignore|submit|apply|send|delete|upload|none|unknown|"
                              r"at|for|with|since|from|but|instead|example|sample|fake|in|near)\b", title, re.I))


def _history(data, goal):
    if _CHAT.search(goal) and data["settings"].get("learn", True) and not re.search(r"\b(?:without|never|avoid|ignore|skip|not|don.t)\b.{0,50}\bchats?\b", goal, re.I):
        from app.services.storage import get_db_connection
        cutoff = max(time.time() - 90 * 86400, data.get("cleared_at", 0),
                     max((data.get("tombstones") or {}).values(), default=0))
        with closing(get_db_connection()) as db:
            rows = db.execute("""SELECT m.content FROM messages m JOIN sessions s ON s.id=m.session_id
                WHERE m.role='user' AND m.created_at>? AND length(m.content) BETWEEN 5 AND 240
                ORDER BY m.created_at DESC LIMIT 1500""", (cutoff,))
            for row in rows:
                # Keep grouped answers only if every sentence stands alone as
                # a known first-person fact. Never discard a trailing correction.
                text = row[0].strip()
                parts = re.split(r"(?<=[.!])\s+|[\r\n]+", text)
                if len(parts) == 1:
                    yield text, True
                elif (not user_memory.SECRET_RE.search(text) and
                      all(_extract(p, True)
                          or ((role := _CURRENT_ROLE.fullmatch(p)) and _valid_title(role[1]))
                          or (re.match(r"i(?: |['’]m )", p, re.I) and _TARGET.fullmatch(p))
                          for p in parts)):
                    for part in parts:
                        yield part, True


FIT_SUFFIX = r" (?:that )?(?:fit|match|suit) my (?:experience|background|profile|skills)"


_TARGET = re.compile(r"(?:i am |i['’]m |i |)(?:looking for|seeking|want|wants|targeting|applying for|interested in) "
                     r"([a-z][a-z +#-]{2,58} (?:jobs|roles|positions)(?: (?:in|near) [a-z -]{2,35})?)[.!]?", re.I)


def target(goal):
    """Recover an explicit job preference. Never infer a target from an employer or old application."""
    data = user_memory.load()
    if not data["settings"].get("recall", True):
        return None
    options, titles = {}, {}
    def consider(text):
        current = _CURRENT_ROLE.fullmatch(text.strip())
        if current and _valid_title(current[1]):
            titles[current[1].casefold()] = current[1]
        match = _TARGET.fullmatch(text.strip())
        if match and not user_memory.SECRET_RE.search(text) and not re.search(
                r"\b(?:for my|not|avoid|or|and|instead|ignore|example|stop|without|never|except)\b", text, re.I):
            options[match[1].casefold()] = match[1]
    for fact in data["facts"]:
        if fact.get("source") in ("you said", "you said, from your phone", "you edited"):
            consider(fact.get("text") or "")
    for text, _ in _history(data, goal):
        if re.match(r"(?:i(?: |['’]m )|my )", text, re.I):
            consider(text)
    if options:
        return next(iter(options.values())) if len(options) == 1 else None
    if re.search(FIT_SUFFIX + r"\b", goal, re.I):
        from app.services.job_profile import load_job_profile
        title = str(load_job_profile().get("current_title") or "").strip()
        if _valid_title(title):
            titles[title.casefold()] = title
        if len(titles) == 1:
            return next(iter(titles.values())) + " jobs"
    return None
