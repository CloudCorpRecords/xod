"""Read-only local aggregates over a verified Chrome CSV. Rows never enter the planner."""
import csv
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


def _calculate(stream, text):
    reader = csv.reader(stream, strict=True)
    headers = [_label(h) for h in next(reader, [])]
    if not 1 <= len(headers) <= 128 or len(set(headers)) != len(headers) or any(
            not re.fullmatch(r"[\w ]{1,80}", h) for h in headers):
        raise ValueError("I couldn't confirm unique, readable CSV columns.")
    op, group, metric = _plan(headers, text)
    field = headers[metric] if metric is not None else "rows"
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


def answer(saved, text):
    try:
        if saved.stamp[2] > 32*1024*1024 or saved.path.is_symlink():
            raise ValueError("The file is too large or changed before I could check it.")
        with saved.path.open("r", encoding="utf-8-sig", newline="") as stream, localcontext() as ctx:
            ctx.prec = 48
            if saved.fingerprint(os.fstat(stream.fileno())) != saved.stamp:
                raise ValueError("The saved file changed before I could check it.")
            summary = _calculate(stream, text)
            if (saved.fingerprint(os.fstat(stream.fileno())) != saved.stamp
                    or saved.fingerprint(saved.path.lstat()) != saved.stamp):
                raise ValueError("The saved file changed during the calculation.")
            return True, summary
    except (OSError, UnicodeError, csv.Error, ArithmeticError):
        return False, "I couldn't read a complete UTF-8 CSV from the verified download."
    except ValueError as exc:
        return False, str(exc)
