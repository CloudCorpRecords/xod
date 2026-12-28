"""Independent checks for small, explicitly named numeric records."""
from decimal import Decimal
import re

_FACT = re.compile(r"^([A-Z][A-Za-z'-]*(?: [A-Z][A-Za-z'-]*){0,3}) [^0-9\n.!?]{1,100}?"
                   r"(\d+(?:\.\d+)?) (days?|hours?|weeks?|months?|minutes?|years?|seconds?|"
                   r"kilometers?|miles?|kilograms?|grams?|pounds?|dollars?|units?)[.!]?$")


def ranked_facts(job, records):
    high = re.search(r"\b(?:longer|longest|more|most|greater|greatest|highest|larger|largest|heavier)\b", job, re.I)
    low = re.search(r"\b(?:shorter|shortest|less|least|lower|lowest|smaller|smallest|lighter)\b", job, re.I)
    if bool(high) == bool(low) or not re.search(r"\bwhich\b", job, re.I):
        return
    # Calculate a single ranking only when every record names the same
    # requested subject. Leave compound instructions to the coordinator.
    question = re.split(r"\bwhich\b", job, flags=re.I)
    if len(question) != 2 or re.search(r"\b(?:not|except|ignore|exclude|explain|why|then|also|recommend|total|average)\b", job, re.I):
        return
    target = re.sub(r"\band how (?:long|much) is each[?. ]*$", "", question[1], flags=re.I)
    if re.search(r"\b(?:and|or|but)\b|[,;]", target, re.I):
        return
    topics = set(re.findall(r"[a-z]{4,}", target.lower()))
    topics -= {"which", "what", "does", "have", "with", "more", "most", "less", "least", "record", "each", "store"}
    topics = {t.rstrip("s") for t in topics}
    facts = {}
    units = set()
    for record in records:
        text = record["text"].strip()
        m = _FACT.fullmatch(text)
        if (not m or m[1] in facts or m[1] in {"A", "An", "The", "This", "It"}
                or re.search(r"\b(?:not|never|except|about|under|over|up to|at least|around)\b|[-+]\d", text, re.I)):
            return
        predicate = text[m.end(1):m.start(2)].lower()
        topics.intersection_update(w.rstrip("s") for w in re.findall(r"[a-z]{4,}", predicate))
        if not topics:
            return
        units.add(m[3].rstrip("s"))
        facts[m[1]] = m[2] + " " + m[3]
    if len(units) != 1 or len(facts) < 2:
        return
    scores = {key: Decimal(value.split()[0]) for key, value in facts.items()}
    best = (max if high else min)(scores.values())
    winners = [key for key, score in scores.items() if score == best]
    return facts, winners, "Highest" if high else "Lowest"


def checked_answer(rank):
    facts, winners, direction = rank
    # Keep the calculation independent from the writer. A correct collection of
    # numbers alone is not proof that the model attached them to the right names.
    result = f"{direction}: {', '.join(winners)} ({facts[winners[0]]})."
    lines = [f"- {name}: {value}" for name, value in facts.items()]
    return result + "\n\n" + "\n".join(lines)
