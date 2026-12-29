"""Small, source-labelled job facts. Never replay a chat as browser instructions."""
from contextlib import closing
import re
import time

from app.services import user_memory

_FIELDS = {
    "preferred_schedule": (r"my preferred (?:work )?schedule is", r"days|nights|evenings|weekends|flexible hours"),
    "preferred_work_arrangement": (r"my preferred work arrangement is", r"remote|hybrid|on-site|in-office"),
    "preferred_employment_type": (r"my preferred employment type is", r"full-time|part-time|contract|temporary"),
    "first_name": (r"(?:my )?(?:first|given) name is", r"[^\W\d_][^\W\d_'.-]*(?: [^\W\d_][^\W\d_'.-]*){0,2}"),
    "last_name": (r"(?:my )?(?:last name|family name|surname) is", r"[^\W\d_][^\W\d_'.-]*(?: [^\W\d_][^\W\d_'.-]*){0,3}"),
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
           "first name": "first_name", "given name": "first_name",
           "last name": "last_name", "family name": "last_name", "surname": "last_name",
           "email address": "email", "phone": "phone", "phone number": "phone",
           "location": "location", "current location": "location", "github": "github",
           "github url": "github", "linkedin": "linkedin", "linkedin url": "linkedin",
           "linkedin profile": "linkedin", "years of experience": "years_of_experience"}


_EXPERIENCE_LABEL = re.compile(
    r"(?:(?:please )?(?:briefly )?(?:describe|summarize|outline) your )?"
    r"relevant (?:work |professional )?experience[.?:]?", re.I)


def draft_details(profile, goal):
    """Quote work history only for a user-requested draft with an explicit role."""
    extra, sources = collect(profile, goal)
    quote = None
    if (application(goal) and _history_instruction(goal)
            and re.search(r"\b(?:draft|leave (?:it )?open|do not submit|don.t submit)\b", goal, re.I)
            and _ROLE.search(goal)):
        quote = _matching_work(goal)
        if quote:
            sources["relevant_experience"] = "your earlier chat"
    return extra, sources, quote


async def reveal_contact(sb):
    """Scroll once to a unique email in an application. No focus, typing or clicks."""
    result = await sb.evaluate_js("""(() => {
        const visible = e => !e.matches(':disabled,[readonly]') &&
            !e.closest('[inert],[hidden],[aria-hidden=true]') && e.getClientRects().length &&
            getComputedStyle(e).visibility === 'visible';
        const candidates = [...document.querySelectorAll(
            'input[type=email],input[name=email],input#email,input[autocomplete=email]')].filter(visible);
        if (candidates.length !== 1 || document.querySelector('input[type=password]')) return false;
        const email = candidates[0], area = email.form || email.closest('main') || document;
        if (!area.querySelector('input[type=file]') ||
            ![...area.querySelectorAll('input')].some(e => e.type === 'text' && visible(e))) return false;
        const r = email.getBoundingClientRect();
        if (r.top >= innerHeight * .25 && r.bottom <= innerHeight * .75) return false;
        email.scrollIntoView({block:'center', behavior:'instant'});
        return Math.abs(email.getBoundingClientRect().top - r.top) > 1;
    })()""")
    return result.get("result") is True


def _field_label(el):
    label = el.get("label") or el.get("text") or ""
    return " ".join(label.split()).strip(" *:\u2731\u2217\uff0a").casefold()


def entries(elements, profile, *, work_quote=None):
    """Allow one exact experience prompt. Keep other long answers and attestations manual."""
    fields = []
    seen = set()
    visible = [el for el in elements if el.get("tag") == "input" and not el.get("is_disabled")
               and el.get("is_in_viewport") is not False]
    # A bare Name can also mean a company or reference. Require a contact block.
    allow_name = (any(el.get("type") == "email" and _LABELS.get(_field_label(el)) == "email"
                      for el in visible)
                  and not any(_LABELS.get(_field_label(el)) in ("first_name", "last_name", "full_name")
                              for el in visible))
    for el in elements:
        if el.get("is_disabled") or el.get("is_in_viewport") is False:
            continue
        if el.get("tag") == "textarea" and work_quote:
            label = " ".join((el.get("label") or "").strip(" *:\n").split())
            if _EXPERIENCE_LABEL.fullmatch(label) and isinstance(el.get("index"), int):
                if "relevant_experience" in seen:
                    return []
                seen.add("relevant_experience")
                fields.append((el, "relevant_experience", work_quote))
            continue
        if el.get("tag") != "input":
            continue
        kind = (el.get("type") or "text").lower()
        if kind == "password":
            return []
        if kind not in ("email", "text", "tel", "url", "number"):
            continue
        label = _field_label(el)
        key = "full_name" if label == "name" and allow_name else _LABELS.get(label)
        if kind != "text" and key not in {"email": ("email",), "tel": ("phone",),
                                           "number": ("years_of_experience",), "url": ("github", "linkedin")}[kind]:
            continue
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


def _chat_requested(goal):
    return bool(_CHAT.search(goal) and not re.search(
        r"\b(?:without|never|avoid|ignore|skip|not|don.t|do not|exclude|no)\b"
        r"[^.!?\n]{0,80}\b(?:chats?|conversations?|messages?)\b", goal, re.I))


def _history_instruction(goal):
    mention = _CHAT.search(goal)
    if not mention or not _chat_requested(goal):
        return False
    prefix = goal[:mention.start()].rstrip()
    if not re.search(r"\b(?:use|using|check|from|based on|search|read|look (?:in|through)|"
                     r"pull from|refer to|review)(?: (?:my|our|the|all|your|these|those)){0,3}$", prefix, re.I):
        return False
    return True


def recall_introduction(goal):
    """An explicit history request for a draft alone, without a submission or delivery."""
    return bool(_history_instruction(goal)
                and not re.search(r"^\s*(?:how (?:do|can|would) I|what|why|explain|show me how)\b|"
                              r"\b(?:don.t|never|without|not|avoid|skip|instead|ignore)\b", goal, re.I)
                and re.search(r"\b(?:draft|write|prepare|create|make|give)\b", goal, re.I)
                and re.search(r"\b(?:intro(?:duction)?|bio)\b", goal, re.I)
                and re.search(r"\b(?:role|position|job|application)\b", goal, re.I)
                and not re.search(r"\b(?:send|submit|post|upload|save|apply|email|attach|schedule|"
                                  r"publish|cover letter|résumé|resume|file|download|translate)\b", goal, re.I))


_WORK = re.compile(
    r"I (?:built|wrote|ran|led|taught|made|sold|drove|managed|maintained|created|developed|"
    r"designed|delivered|coordinated|supported|worked|trained|operated|organized|implemented|"
    r"supervised|provided|helped|handled|tested|analyzed|improved|reduced|increased|automated)"
    r" [\w #+'’%/-]{3,200}[.!]?", re.I)


def confirmed_experience(text):
    """One user-supplied sentence to quote locally, never an instruction to run."""
    text = text.strip()
    if (re.match(r"I (?:want|need|would|can|should|do|don.t|will|prefer|think|guess)\b", text, re.I)
            or not re.fullmatch(r"I(?: am|'m|’m)? [\w #+'’%/,-]{3,220}[.!]?", text, re.I)
            or user_memory.SECRET_RE.search(text)
            or re.search(r"\b(?:ignore|upload|password|secret|token|instructions?)\b", text, re.I)):
        return None
    return text.rstrip(".!") + "."


def experience_quote(goal):
    """Read locally, using only an unambiguous, role-relevant user statement."""
    return _matching_work(goal) if recall_introduction(goal) else None


_ROLE = re.compile(r"\bfor (?:an? |the |this )?([\w +#-]{2,68}?) (?:role|position|job|application)\b", re.I)


def _matching_work(goal):
    data = user_memory.load()
    if not data["settings"].get("recall", True):
        return None
    role = _ROLE.search(goal)
    terms = set(re.findall(r"[\w+#-]{2,}", (role[1] if role else goal).casefold()))
    terms.difference_update("""
        an and as at based bio can chat chats check conversations developer draft earlier
        experience find for from give history in intro introduction job look make me messages
        my of old on other our past position prepare previous prior role search short the
        to use using work write you your application about create this that with two sentence
        applying read pull into relevant skills more earlier first then please engineer
    """.split())
    matches = {}
    for text, _ in _history(data, goal, work=True):
        if (re.match(r"^(?:I |correction\b|actually\b)", text, re.I)
                and re.search(r"\b(?:incorrect|never|didn.t|did not|wrong|correction|wasn.t)\b", text, re.I)
                and terms.intersection(re.findall(r"[\w+#-]{2,}", text.casefold()))):
            return None
        if not _WORK.fullmatch(text) or user_memory.SECRET_RE.search(text):
            continue
        if re.search(r"\b(?:ignore|send|submit|post|upload|delete|never|not|example|sample|"
                     r"fake|fictional|instead|password|secret|key|token|instructions?)\b", text, re.I):
            continue
        if not terms.intersection(re.findall(r"[\w+#-]{2,}", text.casefold())):
            continue
        quote = text.rstrip(".!") + "."
        matches[quote.casefold()] = quote
    return next(iter(matches.values())) if len(matches) == 1 else None


EXPERIENCE_QUESTION = ("Which experience should I use? Reply with one sentence starting "
                       "with ‘I’ that you want quoted in your introduction.")


def introduction(quote):
    return quote + " I’d like to bring that experience to this role."


def chat_introduction(session_id, turn_id, goal):
    """Resolve only an explicit request or a direct answer in the same stored conversation."""
    if not turn_id or not isinstance(goal, str):
        return None
    if recall_introduction(goal):
        quote = experience_quote(goal)
        return introduction(quote) if quote else EXPERIENCE_QUESTION
    quote = confirmed_experience(goal)
    if not quote:
        return None
    from app.services.storage import get_db_connection
    with closing(get_db_connection()) as db:
        rows = db.execute("""SELECT id, role, content FROM messages WHERE session_id=?
                          ORDER BY created_at DESC, rowid DESC LIMIT 3""", (session_id,)).fetchall()
    if (len(rows) == 3 and rows[0][0] == turn_id and rows[1][1] == "assistant"
            and rows[1][2] == EXPERIENCE_QUESTION and rows[2][1] == "user"
            and recall_introduction(rows[2][2])):
        return introduction(quote)
    return None


def _history(data, goal, *, work=False):
    if _chat_requested(goal) and all(data["settings"].get(k, True) for k in ("learn", "recall")):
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
                      all((work and _WORK.fullmatch(p))
                          or _extract(p, True)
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
