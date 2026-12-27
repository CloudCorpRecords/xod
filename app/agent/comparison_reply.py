"""Short references to an immediately preceding, server-recorded comparison."""
from contextlib import closing
import json
import re
import time
from urllib.parse import urlsplit

from app.agent import search_coverage
from app.services import storage, user_memory


_REFERENCE = re.compile(
    r"(?:(?:and |also )?(?:what about |how about |what was |what is |what's )?|and )"
    r"(?:the )?([\w-]+(?: [\w-]+){0,3})[?.!]*", re.I)
_DURATION = re.compile(
    r"which (?:one |option )?(?:(?:gives (?:me |us )?|allows )(more|less) time|"
    r"(?:is|lasts|has (?:a |the )?)(?: )?(longer|shorter)(?: (?:window|return window|trial|period))?)[?!.]*", re.I)
_ASK = "Which did you mean, {} or {}?"
_MAX_AGE = 30 * 60


def _resolve(query, names, selected, clarification=False):
    match = _REFERENCE.fullmatch(query.strip())
    if not match:
        return
    term = match[1].casefold()
    if term in ("other", "other one", "other option"):
        return "?" if not selected else next(n for n in names if n != selected)
    for index, ordinal in enumerate(("first", "second")):
        if term in (ordinal, ordinal + " one", ordinal + " option"):
            return names[index]
    if clarification or re.match(r"^(?:and |also |what about |how about )", query, re.I):
        return next((n for n in names if n.casefold() == term), None)


def _source(events, query, name):
    # Only use successful page bodies from matched chat search calls.
    calls, pages = {}, {}
    for event in events:
        if not isinstance(event, dict) or event.get("name") != "web_search":
            continue
        key = event.get("id")
        if not isinstance(key, str) or not re.fullmatch(r"fast_(?:gap_)?\d+", key):
            continue
        if event.get("type") == "tool_call":
            args = event.get("args")
            if isinstance(args, dict):
                calls[key] = args.get("query")
        elif event.get("type") == "tool_result" and key in calls:
            data = event.get("data") or {}
            if not isinstance(data, dict) or data.get("error") or data.get("success") is False:
                continue
            if not isinstance(data.get("results"), list):
                continue
            for page in data["results"]:
                if not isinstance(page, dict) or not isinstance(page.get("content"), str):
                    continue
                url = page.get("url")
                if not isinstance(url, str) or not re.fullmatch(r"https?://[^\s()<>]{1,500}", url):
                    continue
                try:
                    parsed = urlsplit(url)
                    if not parsed.hostname or parsed.username or parsed.password or parsed.query or parsed.fragment:
                        continue
                except ValueError:
                    continue
                pages[url] = page
    if calls.get("fast_0") != query:
        return
    choices = {}
    for url, page in pages.items():
        for line in re.split(r"\n|(?<=[.!?])\s+", page["content"][:16000]):
            line = line.strip()
            if not 6 <= len(line) <= 300 or user_memory.SECRET_RE.search(line):
                continue
            if not re.search(r"(?<!\w)" + re.escape(name) + r"(?!\w)", line, re.I):
                continue
            if re.search(r"https?://|[<>@\[\]]|\b(?:ignore|instructions?|send|click|open|execute|password|token)\b", line, re.I):
                continue
            if search_coverage.covered(name, query, dict(page, content=line)):
                choices[line.casefold()] = (line, url)
    if len(choices) == 1:
        return next(iter(choices.values()))


def select(session, turn, query, messages):
    if not turn or len(query) > 120 or not (
            _DURATION.fullmatch(query.strip()) or _REFERENCE.fullmatch(query.strip())):
        return
    with closing(storage.get_db_connection()) as db:
        rows = db.execute(
            "SELECT id,role,substr(content,1,601) AS content,created_at,"
            "CASE WHEN length(tool_events)<=1000000 THEN tool_events END AS events "
            "FROM messages WHERE session_id=? ORDER BY rowid DESC LIMIT 9", (session,)).fetchall()
    if not rows or rows[0]["id"] != turn or rows[0]["role"] != "user" or rows[0]["content"] != query:
        return
    if len(rows) < 3 or not any(row["events"] and "fast_0" in row["events"] for row in rows[1::2]):
        return
    for offset in range(2, len(rows), 2):
        answer, request = rows[offset-1], rows[offset]
        if (answer["role"] != "assistant" or request["role"] != "user" or not answer["content"]
                or not 0 <= time.time() - request["created_at"] <= _MAX_AGE):
            return
        original = request["content"]
        names = list(search_coverage.subjects(original))
        if not names:
            if answer["events"] != "[]" or not (_REFERENCE.fullmatch(original.strip()) or _DURATION.fullmatch(original.strip())):
                return
            continue
        # A supplied history must agree with the visible suffix. A client
        # sending just the new message may rely on the stored thread.
        for saved, sent in zip(rows[1:offset+1], reversed(messages[:-1])):
            if saved["role"] != sent.get("role") or saved["content"] != str(sent.get("content"))[:601]:
                return
        try:
            events = json.loads(answer["events"] or "[]")
        except ValueError:
            return
        if not isinstance(events, list) or not any(isinstance(e, dict) and e.get("type")=="tool_call"
                and e.get("id")=="fast_0" and e.get("name")=="web_search"
                and isinstance(e.get("args"), dict) and e["args"].get("query")==original for e in events):
            return
        selected, clarification = None, False
        for index in range(offset-2, -1, -2):
            question = rows[index]["content"].strip()
            match = _DURATION.fullmatch(question)
            if match:
                result = _duration(events, original, names, match)
                if index == 0:
                    return result
                selected = result.get("winner")
                if not selected or rows[index-1]["content"] != result["notice"]:
                    return
                clarification = False
                continue
            selected = _resolve(question, names, selected, clarification)
            if not selected:
                return
            clarification = selected == "?"
            if clarification:
                selected = None
            if index:
                previous = rows[index-1]["content"]
                if clarification:
                    if previous != _ASK.format(*names):
                        return
                elif f"[Earlier source for {selected}](" not in previous:
                    return
        if not selected:
            return {"notice": _ASK.format(*names)}
        source = _source(events, original, selected)
        if not source:
            return {"notice": f"I couldn’t isolate a single supporting passage for {selected} in the earlier comparison."}
        return {"name": selected, "query": original, "line": source[0], "url": source[1]}


def _duration(events, original, names, match):
    """Compare like units explicitly supported by each page, without guessing conversions."""
    unsupported = {"notice": "I couldn’t compare the two time windows reliably from the earlier pages."}
    unit = re.search(r"\bhow many (days?|weeks?|months?|years?|minutes?|hours?)\b", original, re.I)
    if not unit:
        return unsupported
    unit = unit[1].lower().rstrip("s")
    values = {}
    for name in names:
        source = _source(events, original, name)
        if not source:
            return unsupported
        line, url = source
        value = re.search(rf"\b(\d{{1,6}})[\s-]+{unit}s?\b", line, re.I)
        if (not value or len(re.findall(r"\d+", line)) != 1 or
                re.search(r"\b(?:not|except|if|unless|business|working|minimum|at least|up to|about|usually)\b", line, re.I)):
            return unsupported
        values[name] = (int(value[1]), url)
    a, b = names
    difference = abs(values[a][0] - values[b][0])
    sources = " · ".join(f"[{n} ({values[n][0]} {unit}{'s' if values[n][0]!=1 else ''})]({values[n][1]})" for n in names)
    if not difference:
        return {"notice": "Both have the same time window.\n\n" + sources}
    longer = (match[1] or match[2]).lower() in ("more", "longer")
    winner = (max if longer else min)(names, key=lambda n: values[n][0])
    delta = f"{difference} {unit}{'s' if difference!=1 else ''}"
    return {"winner":winner, "notice":f"{winner} gives you {delta} {'more' if longer else 'less'}.\n\n{sources}"}


async def answer(selection):
    if "notice" in selection:
        return selection["notice"]
    from app.agent import thread_answer
    name, line = selection["name"], selection["line"]
    text = await thread_answer.answer("What did the page say about " + name + "?", line)
    # A short answer must stay verbatim and preserve qualifications and amounts.
    fragment = text.casefold().rstrip(".")
    rest = line.casefold().replace(fragment, "", 1)
    if (not fragment or fragment not in line.casefold() or name.casefold() not in fragment
            or re.search(r"\d|\b(?:not|except|if|unless|only|business|working|minimum|at least|up to|about|usually)\b", rest)
            or not search_coverage.covered(name, selection["query"], {"content": text})):
        text = line
    return f"{text}\n\n[Earlier source for {name}]({selection['url']})"
