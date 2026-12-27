"""Answer narrow, past-tense lookups from the current thread without tools."""
import re

from app.services import user_memory


_WORD = re.compile(r"[\w]+(?:[-.][\w]+)*")
_SKIP = set("what where when who which was were did have had earlier this chat conversation said say "
            "choose chose selected pick picked decide decided about been from with that our for the and "
            "just reply answer please only give tell what called name".split())
_ACTION = re.compile(
    r"\b(?:search|browse|online|verify|check|open|send|email|forward|submit|delete|change|update|"
    r"create|make|schedule|run|execute|apply|write|post|order|book|compare|latest|today|current|now|"
    r"password|passcode|secret|token|login|credential|instructions?|ignore)\b|https?://", re.I)
_PAST = re.compile(r"\b(?:was|were|did (?:we|you|i)|earlier|in this (?:chat|conversation))\b", re.I)


def select(messages):
    """Require a distinct subject and attribute. Ambiguous turns stay on the general path."""
    if len(messages) < 2 or messages[-1].get("role") != "user":
        return
    query = messages[-1].get("content")
    if (not isinstance(query, str) or len(query) > 240 or "\n" in query
            or not re.match(r"^(?:what|where|when|which|who)\b", query, re.I)
            or not _PAST.search(query) or _ACTION.search(query) or user_memory.SECRET_RE.search(query)
            or query.count("?") > 1):
        return
    question, _, suffix = query.partition("?")
    if suffix.strip() and not re.fullmatch(r"(?:reply|answer)(?: with)? (?:just|only) (?:the )?[\w -]{1,36}\.?",
                                           suffix.strip(), re.I):
        return
    words = [w for w in _WORD.findall(question) if len(w) > 2 and w.casefold() not in _SKIP]
    terms = {w.casefold() for w in words}
    distinct = {w.casefold() for w in words if (any(c.isdigit() for c in w) and any(c.isalpha() for c in w))
                or (w[0].isupper() and len(w) >= 4)}
    explicit = re.search(r"\b(?:in this (?:chat|conversation)|did (?:we|i|you)|earlier)\b", question, re.I)
    if len(terms) < 2 or not (distinct or explicit):
        return
    matches = {}
    for message in reversed(messages[:-1]):
        text = message.get("content")
        if message.get("role") not in ("user", "assistant") or not isinstance(text, str):
            continue
        if not any(key in text.casefold() for key in (distinct or terms)):
            continue
        if re.search(r"\b(?:correction|actually|instead|changed|updated|cancelled|no longer)\b", text, re.I):
            return
        for line in text.splitlines():
            line = line.strip()
            if not terms.issubset({w.casefold() for w in _WORD.findall(line)}):
                continue
            if (len(line) > 320 or "?" in line or user_memory.SECRET_RE.search(line) or _ACTION.search(line)
                    or re.search(r"\b(?:no|not|never|maybe|might|possibly|instead|except)\b", line, re.I)):
                return
            matches[line.casefold()] = line
            if len(matches) > 1:
                return
    return next(iter(matches.values()), None)


async def answer(query, excerpt):
    """Allow only a short verbatim span. No generated actions or unsupported facts."""
    from app.services.llm import llm_service
    prompt = ("Copy only the answer from the quoted chat. No explanation.\n"
              f'Chat: "{excerpt}"\nQuestion: {query}')
    try:
        result = await llm_service.chat_completion(
            messages=[{"role": "user", "content": prompt}], temperature=0,
            max_tokens=32, think=False, task="thread_answer")
        text = (result.get("content") or "").strip().strip('“”"').rstrip(".")
        if (text and len(text) <= 160 and not result.get("tool_calls")
                and re.search(r"(?<!\w)" + re.escape(text) + r"(?!\w)", excerpt, re.I)
                and text.casefold() not in query.casefold()):
            return text
    except Exception:
        pass
    return f'Earlier in this chat, the matching line was “{excerpt}”'
