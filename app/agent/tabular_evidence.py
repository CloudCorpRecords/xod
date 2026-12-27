"""Compact small related source tables without asking a model to copy join keys."""
import csv
import io
import re


def linked_table(sources, *, allow_unused_lookup_keys=False):
    """Keep all base rows. Only explicit exports may ignore unrelated lookup keys."""
    if not 2 <= len(sources) <= 6:
        return None
    tables = []
    for name, text in sources.items():
        if not name.lower().endswith((".csv", ".tsv")) or not isinstance(text, str) or len(text) > 6000:
            return None
        try:
            rows = list(csv.reader(io.StringIO(text.lstrip("\ufeff")), strict=True,
                                   delimiter="\t" if name.lower().endswith(".tsv") else ","))
        except csv.Error:
            return None
        if len(rows) < 2 or len(rows) > 201:
            return None
        fields = rows[0]
        if (len(fields) < 2 or len(set(fields)) != len(fields)
                or not all(re.fullmatch(r"[\w -]{1,48}", f) and f.strip() == f for f in fields)
                or any(len(row) != len(fields) for row in rows[1:])):
            return None
        tables.append((name, fields, [dict(zip(fields, row)) for row in rows[1:]]))
    # Preserve the caller's first table and its row order. Only append a
    # table when every base row has a unique, exact match.
    _, fields, records = tables[0]
    columns = list(fields)
    pending = tables[1:]
    links = []
    while pending:
        for i, (name, fields, rows) in enumerate(pending):
            shared = set(columns).intersection(fields)
            if len(shared) != 1:
                continue
            key = next(iter(shared))
            index = {r[key]: r for r in rows}
            if (len(index) != len(rows) or any(not k.strip() for k in index)
                    or not all(r[key] in index for r in records)
                    or (not allow_unused_lookup_keys and set(index) != {r[key] for r in records})):
                continue
            for record in records:
                record.update(index[record[key]])
            columns.extend(f for f in fields if f != key)
            links.append((name, key))
            pending.pop(i)
            break
        else:
            return None
    output = io.StringIO()
    writer = csv.writer(output, lineterminator="\n")
    writer.writerow(columns)
    for record in records:
        writer.writerow(record[c] for c in columns)
    content = output.getvalue()
    if len(content) > min(6000, sum(map(len, sources.values())) + 256):
        return None
    return {"base": tables[0][0], "base_fields": tables[0][1], "lookups": links, "rows": len(records), "csv": content}


def select_candidate(table, goal, answer):
    """Keep a single matching line only when every data line is an actual record.

    Prose, conflicting instructions and ambiguous selections stay untouched.
    The normal verifier still checks the result against all sources.
    """
    lines = [line.strip() for line in answer.splitlines() if line.strip()]
    if not 2 <= len(lines) <= table["rows"] + 2:
        return answer
    fields = []
    if not projection_gap(table, goal, answer, columns=fields) or len(fields) < 2:
        return answer
    # Some models render a CSV header and a neutral introductory caption,
    # even when asked for values only. Keep warnings and uncertainty intact.
    if re.fullmatch(r"(?:(?:based on (?:the |your )?(?:data|files|records),? )?"
                    r"(?:here (?:are|is) (?:the |your )?)?(?:results?|matches|matching records)):", lines[0], re.I):
        lines.pop(0)
    header = [p.strip().casefold() for p in lines[0].split(",")]
    if len(header) == len(fields) and all(
            label in (key.casefold(), key.casefold() + " id") for key, label in zip(fields, header)):
        lines.pop(0)
    if not 1 <= len(lines) <= table["rows"]:
        return answer
    selected = [line for line in lines if not projection_gap(table, goal, line)]
    if len(selected) != 1:
        return answer
    rows = list(csv.DictReader(io.StringIO(table["csv"])))
    for line in lines:
        parts = [part.strip() for part in line.split(",")]
        if not all(parts) or not any(parts == [row[k] for k in fields] for row in rows):
            return answer
    return selected[0].strip()


def _named_lookup(table, goal, clause):
    """Resolve an explicit field for one named key. Leave other questions to synthesis."""
    match = re.fullmatch(r"([\w -]+?)\s+for\s+([\w -]+?)\s+#?([\w-]+)", clause[1], re.I)
    if not match:
        return None
    # Only a file-read preamble and read-only suffix may accompany the lookup.
    prefix, suffix = goal[:clause.start()].strip(), goal[clause.end():].strip()
    if prefix:
        preamble = re.fullmatch(
            r"(?:(?:have|let|use) (?:\d+|two|three|four|five|six) (?:workers|agents) (?:to )?)?"
            r"read (.+?)(?: in parallel)?[.]", prefix, re.I)
        if not preamble:
            return None
        files = re.split(r"\s*(?:,\s*(?:and\s+)?|\band\b)\s*", preamble[1], flags=re.I)
        if not all(re.fullmatch(r"[\w.-]+\.(?:csv|tsv)", name, re.I) for name in files):
            return None
        sources = [table.get("base", "")] + [name for name, _ in table.get("lookups", [])]
        if sorted(files) != sorted(sources):
            return None
    if not re.fullmatch(r"[.!?]?(?:\s*read[- ]only[.!]?)?", suffix, re.I):
        return None

    def label(value):
        return " ".join(re.split(r"[_ -]+", value.casefold()))

    field, entity, value = match.groups()
    rows = list(csv.DictReader(io.StringIO(table["csv"])))
    if not rows:
        return None
    names = {label(field)}
    if label(field) == "extension":
        names.add("ext")
    outputs = [key for key in rows[0] if label(key) in names]
    entity = label(entity)
    keys = [key for key in rows[0] if label(key) in {entity, entity + " id"}]
    base = label(table.get("base", "").rsplit(".", 1)[0])
    if base in {entity, entity + "s"}:
        keys.extend(key for key in table.get("base_fields", []) if label(key) == "id" and key not in keys)
    if len(outputs) != 1 or len(keys) != 1 or keys == outputs:
        return None
    key, output = keys[0], outputs[0]
    matches = [row for row in rows if row[key].casefold() == value.casefold()]
    if len(matches) != 1 or matches[0][key] != value:
        return None
    result = matches[0][output]
    if not re.fullmatch(r"[\w-]{1,100}", result):
        return None
    return key, value, output, result, matches[0]


def projection_gap(table, goal, answer, *, receipts=None, columns=None, candidate=None, check=None):
    """Veto inconsistent single-record lookups. Never certify the entire task here."""
    clause = re.search(r"\b(?:give|return|show|provide|output)(?: me)? (?:just|only) (?:the )?([^.!?\n]+)", goal, re.I)
    if not clause:
        return ""
    lookup = _named_lookup(table, goal, clause)
    if lookup:
        key, value, field, result, row = lookup
        if candidate is not None:
            candidate.append(result)
        if columns is not None:
            columns.append(field)
        if answer.strip() != result:
            return f"Return only {field} for the unique source row with {key}={value}."
        if check is not None:
            check.update(key=key, value=value, field=field, row=row)
        if receipts is not None:
            receipts.append(f"Unique joined row matching {key}={value} yielded {field}={result}")
        return ""
    question = goal[:clause.start()].rsplit(".", 1)[-1]
    # Use only literal, positive, conjunctive selections. Aggregation, negation,
    # range matching and ambiguous field names belong to the general verifier.
    if re.search(r"\b(?:not|except|without|or|exclude|more|less|least|most|highest|lowest|"
                 r"greater|above|below|over|under|between|before|after|each|all|either|any)\b", question, re.I):
        return ""
    rows = list(csv.DictReader(io.StringIO(table["csv"])))
    def words(value):
        return re.findall(r"[^\W_]+", value.casefold())

    fields = []
    for part in re.split(r"\s*(?:,\s*(?:and\s+)?|\band\b)\s*", clause[1], flags=re.I):
        requested = words(part)
        choices = [k for k in rows[0] if words(k) == requested]
        if not choices and requested[-1:] == ["id"]:
            choices = [k for k in rows[0] if words(k) == requested[:-1]]
        if len(choices) != 1:
            return ""
        fields.append(choices[0])
    if len(set(fields)) != len(fields):
        return ""
    criteria = {}
    for key in rows[0]:
        if key in fields:
            continue
        values = {row[key] for row in rows if re.fullmatch(r"[\w-]{2,64}", row[key])}
        hits = [v for v in values if re.search(r"(?<![\w-])" + re.escape(v) + r"(?![\w-])", question, re.I)]
        if len(hits) > 1:
            return ""
        if hits:
            criteria[key] = hits[0]
    matches = [row for row in rows if all(row[k] == v for k, v in criteria.items())]
    if not criteria or len(matches) != 1:
        return ""
    expected = [matches[0][key] for key in fields]
    if not all(re.fullmatch(r"[\w -]{1,100}", val) and words(val) for val in expected):
        return ""
    if candidate is not None and len(criteria) >= 2 and len(fields) >= 2:
        candidate.extend(expected)
    if columns is not None:
        columns.extend(fields)
    # Retain signs, case and punctuation in identifiers and numeric strings.
    # Tokenizing with words() alone treats -003 and 003 as the same value.
    if [v.strip() for v in answer.split(",")] != expected:
        return ("The response does not match the single source row for " +
                ", ".join(f"{k}={v}" for k, v in criteria.items()) +
                ". Return only these columns in order: " + ", ".join(fields) + ".")
    if receipts is not None and len(criteria) >= 2 and len(fields) >= 2:
        # Only record the fields needed to substantiate the answer. The model
        # must still independently accept it and the file receipts must pass.
        receipts.append("Unique joined row matching " +
                        ", ".join(f"{k}={v}" for k, v in criteria.items()) +
                        " yielded " + ", ".join(f"{k}={matches[0][k]}" for k in fields))
    return ""
