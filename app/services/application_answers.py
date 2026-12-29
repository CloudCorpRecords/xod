"""Match explicit statements in one reply to live form labels. No model or profile writes."""
import re

_LABELS = {
    "authorization": r"(?:work authori[zs]ation|right to work|eligibility to work)",
    "start": r"(?:(?:earliest |available |preferred )?start date|when can you start|availability to start)",
    "schedule": r"(?:preferred (?:work )?(?:schedule|shift)|shift preference)",
    "arrangement": r"(?:preferred work arrangement|work arrangement preference)",
}
_NUMBERS = "zero one two three four five six seven eight nine ten eleven twelve".split()
ACTION = re.compile(r"\b(?:submit|apply|cancel|stop|send|upload|click|instead|ignore|forget|delete|skip)\b", re.I)


def normalize(text):
    return " ".join(text.strip(" *?:").casefold().split())


def key(label):
    name = normalize(label)
    for kind, pattern in _LABELS.items():
        if re.fullmatch(pattern, name):
            return kind
    return "label:" + name


def statement(text):
    """Return a semantic label and literal value, or no match."""
    if ACTION.search(text):
        return
    pair = re.fullmatch(r"([\w ,?*()-]{2,80}):\s*(.{1,250})", text)
    if pair:
        return key(pair[1]), pair[2].strip()
    if re.search(r"[.!] +|\b(?:but|except|unless|maybe|unsure)\b", text, re.I):
        return
    if re.fullmatch(r"I(?: am|['’]m) (?:not )?(?:legally )?(?:authori[sz]ed|eligible) to work"
                    r"(?: in [\w .'’-]{1,70})?\.?", text, re.I):
        return "authorization", text
    bare = text.rstrip(".!")
    start = re.fullmatch(r"(?:I can start|I['’]m available to start|my earliest start date is) "
                         r"(immediately|right away|today|tomorrow|next (?:week|month|monday|tuesday|wednesday|thursday|friday|saturday|sunday)|"
                         r"(?:in )?(?:\d{1,3}|one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve) (?:days?|weeks?|months?)(?: after (?:an |the )?offer| from now)?|"
                         r"(?:(?:january|february|march|april|may|june|july|august|september|october|november|december) \d{1,2}(?:,? \d{4})?|\d{4}-\d{2}-\d{2}))", bare, re.I)
    if start:
        return "start", start[1]
    choice = re.fullmatch(r"(?:I(?:['’]d)? prefer|I want|I can work) (days|nights|evenings|mornings|"
                          r"weekends|hybrid|remote|on-site|onsite)(?: please)?", bare, re.I)
    if choice:
        value = choice[1]
        return ("arrangement" if value.lower() in ("hybrid","remote","on-site","onsite") else "schedule"), value
    count = re.fullmatch(r"(?:I can (?:do|work) )?(\d{1,5}|[a-z]+) (nights?|days?|hours?|shifts?) "
                         r"(?:a|per|each) week", bare, re.I)
    if count:
        value = count[1].lower()
        if value in _NUMBERS:
            value = str(_NUMBERS.index(value))
        if value.isdigit():
            return "weekly:" + count[2].lower().rstrip("s"), value


def field_key(label):
    count = re.fullmatch(r"(?:how many |number of )?(nights?|days?|shifts?|hours?) (?:a|per|each) week",
                         normalize(label))
    return "weekly:" + count[1].rstrip("s") if count else key(label)


def collect(text):
    """An unrelated sentence or conflicting value cannot authorize a partial batch."""
    if not text or len(text) > 1200 or any(not c.isprintable() and c not in "\r\n" for c in text):
        return
    rows = re.split(r"[\r\n;]+|(?:(?<=[.!]) +|, +(?:and +)?| +and +)(?=I\b|My\b)",
                    text.strip(), flags=re.I)
    # Carry a first-person subject across a list, without treating an
    # arbitrary trailing clause as part of a country or a field value.
    expanded = []
    for row in rows:
        if re.match(r"^I(?:\b|['’])", row, re.I):
            clauses = re.split(r"(?:, *(?:and +)?| +and +)(?=can (?:start|work|do)\b|prefer\b|want\b)", row, flags=re.I)
            expanded.append(clauses[0])
            expanded.extend("I " + part for part in clauses[1:])
        else:
            expanded.append(row)
    rows = expanded
    if len(rows) > 8:
        return
    answers = {}
    for row in rows:
        parsed = statement(row.strip())
        if not parsed or not parsed[1]:
            return
        name, value = parsed
        if name.startswith("label:"):
            name = field_key(name[6:])
        if name in answers and answers[name] != value:
            return {}
        answers[name] = value
    return answers


def take(answers, label, choices=None):
    name = field_key(label)
    if name not in answers:
        return
    value = answers.pop(name)
    if choices:
        matches = [c for c in choices if c.casefold() == value.casefold()]
        return matches[0] if len(matches) == 1 else ""
    return value
