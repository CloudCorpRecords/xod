"""Read-only local aggregates over a verified Chrome CSV. Rows never enter the planner."""
from contextlib import closing
import csv
import hashlib
import io
import json
import logging
from pathlib import Path
from decimal import Decimal, localcontext
import os
import re


def question(goal):
    tail = re.split(r"\bcsv\b", re.sub(r"https?://\S+", "", goal), maxsplit=1, flags=re.I)
    if len(tail) != 2:
        return ""
    text = tail[1].strip()
    if re.search(r"\b(?:total|sum|average|mean|count|most|fewest|highest|lowest|how many|add up)\b", text, re.I):
        return text
    return ""


def _label(value):
    return " ".join(re.sub(r"[_-]+", " ", value).casefold().split())


def _plan(headers, text):
    q = _label(text)
    if re.search(r"\b(?:only|excluding|without|except|where|above|below|over|under|between|since|before|after|"
                 r"filter|ignore|if|median|percentage|percent|distinct|unique|top|bottom|save|write|email|send|"
                 r"upload|open|chart|plot|create|compare|then go|per month|last|first|show me the file|"
                 r"for (?!each\b|every\b|the whole\b)|from|in (?!total\b|all\b)|during|with|"
                 r"positive|negative|largest row|smallest row|maximum|minimum|range|ratio|share|growth|change|"
                 r"sort|rank|download|print|attach|plus|minus|excluding|and why)\b|[<>=]|\d", q):
        raise ValueError("I couldn't verify all the requested conditions from this CSV.")
    ops = [op for op, pattern in (("average", r"\b(?:average|mean)\b"),
                                 ("count", r"\b(?:count|how many)\b"),
                                 ("total", r"\b(?:sum|total|add up)\b")) if re.search(pattern, q)]
    if len(ops) > 1:
        raise ValueError("I couldn't verify multiple calculations together.")
    operation = ops[0] if ops else "total"
    group, measures = [], []
    for i, key in enumerate(headers):
        term = r"\b" + re.escape(key) + r"s?\b"
        if re.search(r"\b(?:by|each|which|what|per|every|grouped by|for each)\s+" + term, q):
            group.append(i)
        elif re.search(term, q):
            measures.append(i)
    if len(group) > 1 or (not group and re.search(r"\b(?:by|per|each|which|most|highest|lowest|fewest)\b", q)):
        raise ValueError("I couldn't identify one grouping column in the CSV.")
    if operation == "count":
        if not re.search(r"\b(?:rows?|records?|entries)\b", q) or measures:
            raise ValueError("I can count rows, but couldn't confirm which values to count.")
    elif len(measures) != 1:
        raise ValueError("I couldn't identify one numeric column in the CSV.")
    return operation, group[0] if group else None, measures[0] if measures else None


def _calculate(stream, text, info=None):
    reader = csv.reader(stream, strict=True)
    headers = [_label(h) for h in next(reader, [])]
    if not 1 <= len(headers) <= 128 or len(set(headers)) != len(headers) or any(
            not re.fullmatch(r"[\w ]{1,80}", h) for h in headers):
        raise ValueError("I couldn't confirm unique, readable CSV columns.")
    if info is not None:
        info["headers"] = headers
    op, group, metric = _plan(headers, text)
    field = headers[metric] if metric is not None else "rows"
    if info is not None:
        info["metric"] = field if metric is not None else ""
    groups = {}
    total = Decimal(0)
    count = 0
    for row in reader:
        if not row:
            continue
        count += 1
        if len(row) != len(headers) or count > 500000:
            raise ValueError("The CSV has inconsistent columns or too many rows.")
        name = row[group].strip() if group is not None else "Overall"
        if not re.fullmatch(r"[\w][\w .,'&()/-]{0,79}", name):
            raise ValueError(f"I couldn't verify a group name at CSV line {reader.line_num}.")
        raw = row[metric].strip() if metric is not None else "1"
        if not re.fullmatch(r"[+-]?(?:\d{1,24}|\d{1,3}(?:,\d{3}){1,7})(?:\.\d{1,10})?", raw):
            raise ValueError(f"I couldn't calculate the {field} result. CSV line {reader.line_num} has a missing or nonnumeric value.")
        value = Decimal(raw.replace(",", ""))
        subtotal, n = groups.get(name, (Decimal(0), 0))
        groups[name] = subtotal + value, n+1
        if len(groups) > 50:
            raise ValueError("There are more than 50 groups. I couldn't verify a compact answer.")
        total += value
    if not count:
        raise ValueError("The downloaded CSV has no data rows.")
    def result(value, n):
        return value / n if op == "average" else value

    def display(value):
        if op == "average" and value != round(value, 6):
            return f"≈ {value:,.6f}"
        return f"{value:,f}"

    values = {name: result(value, n) for name, (value, n) in groups.items()}
    lines = [f"Overall {op} for {field} is **{display(result(total, count))}** across {count:,} rows."]
    if group is not None:
        lines.extend(["", f"| {headers[group]} | {op} {field} |", "|---|---:|"])
        for name, value in sorted(values.items(), key=lambda kv: -kv[1]):
            lines.append(f"| {name} | {display(value)} |")
        for label, fn in (("Highest",max),("Lowest",min)):
            extreme = fn(values.values())
            names = ", ".join(k for k,v in values.items() if v==extreme)
            lines.append(f"\n{label} {op} for {field} — **{names}** ({display(extreme)}).")
    return "\n".join(lines)


CHANGED = "The saved CSV changed or is unavailable. I didn't use the old results. Download it again to refresh the report."


def _read(saved):
    if saved.stamp[2] > 32*1024*1024 or saved.path.is_symlink():
        raise ValueError("The file is too large or changed before I could check it.")
    with saved.path.open("rb") as stream:
        if saved.fingerprint(os.fstat(stream.fileno())) != saved.stamp:
            raise ValueError(CHANGED)
        raw = stream.read(saved.stamp[2] + 1)
        if (len(raw) != saved.stamp[2] or saved.fingerprint(os.fstat(stream.fileno())) != saved.stamp
                or saved.fingerprint(saved.path.lstat()) != saved.stamp):
            raise ValueError(CHANGED)
    return raw, hashlib.sha256(raw).hexdigest()


def answer(saved, text, *, info=None, expected=None):
    try:
        raw, digest = _read(saved)
        if expected and expected != digest:
            return False, CHANGED
        if info is not None:
            info["digest"] = digest
        with io.TextIOWrapper(io.BytesIO(raw), encoding="utf-8-sig", newline="") as stream, localcontext() as ctx:
            ctx.prec = 48
            summary = _calculate(stream, text, info)
            if saved.fingerprint(saved.path.lstat()) != saved.stamp:
                return False, CHANGED
            return True, summary
    except OSError:
        return False, CHANGED
    except (UnicodeError, csv.Error, ArithmeticError):
        return False, "I couldn't read a complete UTF-8 CSV from the verified download."
    except ValueError as exc:
        return False, str(exc)


def remember(saved, text, workspace):
    """Bind a verified report to the originating chat turn without storing its rows."""
    from app.services import activity, browser_draft, storage
    session, turn = browser_draft.owner(), activity.chat_turn.get()
    info = {}
    if text:
        result = answer(saved, text, info=info)
        if not result[0]:
            return result
    else:
        result = None
    if not session or not turn:
        return result
    try:
        if not text:
            info["digest"] = _read(saved)[1]
        with closing(storage.get_db_connection()) as db, db:
            db.execute("""CREATE TABLE IF NOT EXISTS chat_csv_receipts(
                session_id TEXT PRIMARY KEY, turn TEXT, workspace TEXT, path TEXT,
                stamp TEXT, digest TEXT, metric TEXT)""")
            db.execute("""INSERT OR REPLACE INTO chat_csv_receipts
                SELECT session_id,id,?,?,?,?,? FROM messages
                WHERE id=? AND session_id=? AND role='user'""",
                (str(workspace or ""), str(saved.path), json.dumps(saved.stamp), info["digest"],
                 info.get("metric", ""), turn, session))
    except Exception:
        logging.getLogger(__name__).warning("Unable to retain the verified CSV reference")
    return result


_FOLLOW = re.compile(
    r"(?:(?:and|now|also|please|then) )*(?:(?:what(?: was| is| were| are|'s)|show me|give me|calculate|what about|how about) )?"
    r"(?:the )?(?P<op>average|mean|total|sum|count|how many)(?: of)?"
    r"(?: (?P<metric>(?!(?:by|per|for each) )[\w -]+?))?(?: (?:by|per|for each) (?P<group>[\w -]+))?[.?!]?", re.I)


def followup(sid, turn, text, workspace):
    """Only consider a contiguous report exchange in this session and workspace."""
    if not turn or not sid or len(text) > 180:
        return
    match = _FOLLOW.fullmatch(" ".join(text.split()))
    if not match:
        return
    from app.services import storage
    from app.services.browser_download import SavedFile
    with closing(storage.get_db_connection()) as db:
        if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='chat_csv_receipts'").fetchone():
            return
        entry = db.execute("""SELECT turn,workspace,path,stamp,digest,metric
                             FROM chat_csv_receipts WHERE session_id=?""", (sid,)).fetchone()
        if not entry:
            return
        previous, folder, path, stamp, digest, metric = entry
        recent = db.execute("""SELECT id,role FROM messages WHERE session_id=?
                              ORDER BY created_at DESC,rowid DESC LIMIT 3""", (sid,)).fetchall()
        if (len(recent) != 3 or recent[0][0] != turn or recent[0][1] != "user" or recent[1][1] != "assistant"
                or recent[2][0] != previous or recent[2][1] != "user" or folder != str(workspace or "")):
            return
    saved = SavedFile(Path(path), tuple(json.loads(stamp)))
    op = match["op"].casefold()
    column = match["metric"] or ("rows" if op in ("how many","count") else metric)
    if op in ("how many", "count") and column.lower() not in ("rows", "entries", "records"):
        return
    query = f"{op} {column}" + (" by " + match["group"] if match["group"] else "")
    info = {}
    ok, message = answer(saved, query, expected=digest, info=info)
    # A new topic such as "what is the average speed of light?" must
    # continue through regular chat, even immediately after a report.
    if "headers" in info:
        if match["metric"] and op not in ("how many","count") and _label(column) not in info["headers"]:
            return
        if match["group"] and _label(match["group"]) not in info["headers"]:
            return
    if not column and "headers" in info:
        message = "Which numeric column should I use from the downloaded CSV?"
    with closing(storage.get_db_connection()) as db, db:
        updated = db.execute("""UPDATE chat_csv_receipts SET turn=?,metric=?
                            WHERE session_id=? AND turn=? AND digest=?""",
                            (turn, (info.get("metric") if ok else None) or metric, sid, previous, digest))
        if updated.rowcount != 1:
            return "The active report changed. Please ask again about the current file."
    return message + (f"\n\nCalculated from {saved.path.name}." if ok else "")
