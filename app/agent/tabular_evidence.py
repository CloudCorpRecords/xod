"""Compact small related source tables without asking a model to copy join keys."""
import contextvars
import csv
import io
import re
from pathlib import Path


# Internal to the explicit, bounded read-only lookup. No model-supplied
# argument can enable this mode for a general read.
joint_read = contextvars.ContextVar("joint_read", default=None)


def linked_table(sources, *, allow_unused_lookup_keys=False, _large=False, projected=False):
    """Keep all base rows. Callers must explicitly opt into ignoring unused lookup rows."""
    if not 2 <= len(sources) <= 6:
        return None
    limit = 60000 if _large else 6000
    tables = []
    for name, text in sources.items():
        if not name.lower().endswith((".csv", ".tsv")) or not isinstance(text, str) or len(text) > limit:
            return None
        try:
            rows = list(csv.reader(io.StringIO(text.lstrip("\ufeff")), strict=True,
                                   delimiter="\t" if name.lower().endswith(".tsv") else ","))
        except csv.Error:
            return None
        if len(rows) < 2 or len(rows) > (5001 if _large else 201):
            return None
        if _large and (len(rows[0]) > 100 or "\x00" in text or "\ufffd" in text):
            return None
        fields = rows[0]
        # A verified projection may need only a single source identifier.
        minimum = 1 if projected and not tables and len(rows) == 2 else 2
        if (len(fields) < minimum or len(set(fields)) != len(fields)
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
        if _large and output.tell() > 600000:
            return None
    content = output.getvalue()
    if not _large and len(content) > min(6000, sum(map(len, sources.values())) + 256):
        return None
    return {"base": tables[0][0], "base_fields": tables[0][1], "lookups": links, "rows": len(records), "csv": content}


def _requested_fields(text):
    parts = re.split(r"\s*(?:,\s*(?:and\s+)?|\band\b)\s*", text, flags=re.I)
    if (not 1 <= len(parts) <= 5 or len({p.casefold() for p in parts}) != len(parts)
            or not all(re.fullmatch(r"[\w-]+(?: [\w-]+){0,3}", p) for p in parts)
            or re.search(r"\b(?:or|not|except|excluding|unless|if|without|instead|then|also|plus|only|for)\b", text, re.I)):
        return None
    return parts


def lookup_question(text):
    """Recognize a literal single-record question about an explicit list of local files."""
    if len(text) > 700 or not re.search(r"\.(?:csv|tsv)\b", text, re.I):
        return None
    match = re.fullmatch(
        r"(?:(?:what|who)(?: is| are|['’]s)|(?:can you |could you |please )?(?:look up|get|check|tell me)) "
        r"(?:the )?([\w, -]+?) for ([\w-]+(?: [\w-]+){0,2}) #?([\w-]+)"
        r"(?: in | from | using |[.?] (?:use|check) )(.+?)[.?!]?", text.strip(), re.I)
    if not match:
        return None
    field, entity, value, listing = match.groups()
    fields = _requested_fields(field)
    if not fields:
        return None
    files = re.split(r"\s*(?:,\s*(?:and\s+)?|\band\b)\s*", listing, flags=re.I)
    if (not 2 <= len(files) <= 6 or len(set(n.casefold() for n in files)) != len(files)
            or not all(re.fullmatch(r"[\w-][\w.-]*\.(?:csv|tsv)", n, re.I) for n in files)
            or re.search(r"\b(?:not|or|and|without|except|unless|instead|write|send|post|delete|upload|"
                         r"skip|ignore|run|change|move|edit|first|last|all|total|count|average|each)\b",
                         f"{' '.join(fields)} {entity} {value}", re.I)):
        return None
    listing = ", ".join(files[:-1]) + " and " + files[-1]
    question = f"Return only the {field} for {entity} {value}. Read only."
    plan = {"files": files, "solo": f"Read {listing}. {question}",
            "parallel": f"Have {len(files)} workers read {listing} in parallel. {question}"}
    subject = f"{entity} {value}"
    if subject.lower().startswith("this "):
        plan["clarify"] = (field, subject[5:])
    return plan


class JointReads:
    """Keep bounded file contents inside the current batch, out of model transcripts."""

    def __init__(self, goal, names, execute):
        self.goal = goal
        self.names = sorted(names, key=goal.index)
        self.execute = execute
        self.sources = {}
        self.failure = ""
        self.needs_key = False

    @classmethod
    def plan(cls, goal, names, execute):
        clause = _CLAUSE.search(goal)
        if (clause and 2 <= len(names) <= 6 and all(n in goal and n.lower().endswith((".csv", ".tsv")) for n in names)
                and _lookup_request(names, goal, clause)):
            return cls(goal, names, execute)
        return None

    async def read(self, tool, args):
        name = args.get("filepath")
        if tool != "computer_read_file" or name not in self.names or set(args) != {"filepath"}:
            return {"success": False, "error": "This lookup requires a complete read of a named table."}
        token = joint_read.set(name)
        try:
            result = await self.execute(tool, args)
        finally:
            joint_read.reset(token)
        if not isinstance(result, dict) or not result.get("success") or result.get("needs_approval"):
            if isinstance(result, dict) and result.get("error") == "File exceeds the recovery read limit.":
                self.failure = f"{name} exceeds the 60,000-byte limit for a complete table lookup."
                return {"success": False, "error": self.failure}
            return result
        if result.get("embedded_instructions"):
            self.failure = f"I found instructions addressed to an AI inside {name}. I did not follow them."
            return {"success": False, "error": self.failure}
        text = result.get("content")
        if (result.get("is_truncated") or result.get("sliced_range") or not isinstance(text, str)
                or Path(result.get("filepath") or "").name != name or name in self.sources
                or len(text.encode("utf8")) > 60000):
            return {"success": False, "error": "No complete, bounded source for " + name}
        self.sources[name] = text
        return {"success": True, "filepath": name, "joint_table": True,
                "summary": f"Collected {name} for local matching."}

    def project(self):
        try:
            return self._project()
        finally:
            self.sources.clear()

    def _project(self):
        if set(self.sources) != set(self.names):
            return None
        sources = {n: self.sources[n] for n in self.names}
        clause = _CLAUSE.search(self.goal)
        request = _lookup_request(self.names, self.goal, clause)
        if request and request[2] is None:
            # Ask before matching, even when only one of the rows has a link.
            base = self.names[0]
            sep = "\t" if base.lower().endswith(".tsv") else ","
            try:
                rows = csv.reader(io.StringIO(sources[base]), delimiter=sep, strict=True)
                if sum(1 for _ in rows) > 2:
                    self.needs_key = True
                    self.failure = f"{base} has multiple records. Which {request[1]} should I look up?"
                    return None
            except csv.Error:
                return None
        table = linked_table(sources, _large=True)
        directory = table is None
        if directory:
            # Extra directory entries are safe only for a key in the base file.
            table = linked_table(sources, allow_unused_lookup_keys=True, _large=True)
        lookup = table and _named_lookup(table, self.goal, clause)
        if not lookup or (directory and lookup[0] not in table["base_fields"]):
            return None
        key, _, outputs, _, row = lookup
        keep = {key, *outputs, *(link for _, link in table["lookups"])}
        selected = {}
        for name in self.names:
            sep = "\t" if name.lower().endswith(".tsv") else ","
            header = next(csv.reader(io.StringIO(self.sources[name].lstrip("\ufeff")), delimiter=sep))
            fields = [k for k in header if k in keep]
            minimum = 1 if name == table["base"] and fields == [key] else 2
            if len(fields) < minimum or any("\r" in row[k] or "\n" in row[k] for k in fields):
                return None
            buf = io.StringIO()
            csv.writer(buf, delimiter=sep, lineterminator="\n").writerows([fields, [row[k] for k in fields]])
            if buf.tell() >= 600:
                return None
            selected[name] = buf.getvalue()
        # All required relations must still resolve from the reduced evidence.
        reduced = linked_table(selected, projected=True)
        confirmed = reduced and _named_lookup(reduced, self.goal, _CLAUSE.search(self.goal))
        if not confirmed or confirmed[:4] != lookup[:4]:
            return None
        return selected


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


_CLAUSE = re.compile(r"\b(?:give|return|show|provide|output)(?: me)? (?:just|only) (?:the )?([^.!?\n]+)", re.I)


def _lookup_request(names, goal, clause):
    """Resolve an explicit field for one named key. Leave other questions to synthesis."""
    single = re.fullmatch(r"([\w, -]+?)\s+for\s+this\s+([\w -]+)", clause[1], re.I)
    match = re.fullmatch(r"([\w, -]+?)\s+for\s+([\w -]+?)\s+#?([\w-]+)", clause[1], re.I)
    if not (single or match) or not _requested_fields((single or match)[1]):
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
        if sorted(files) != sorted(names):
            return None
    if not re.fullmatch(r"[.!?]?(?:\s*read[- ]only[.!]?)?", suffix, re.I):
        return None

    return (*single.groups(), None) if single else match.groups()


def _named_lookup(table, goal, clause):
    names = [table.get("base", "")] + [name for name, _ in table.get("lookups", [])]
    match = _lookup_request(names, goal, clause)
    if not match:
        return None

    def label(value):
        return " ".join(re.split(r"[_ -]+", value.casefold()))

    field, entity, value = match
    rows = list(csv.DictReader(io.StringIO(table["csv"])))
    if not rows:
        return None
    outputs = []
    for requested in _requested_fields(field):
        names = {label(requested)}
        if label(requested) == "extension":
            names.add("ext")
        choices = [key for key in rows[0] if label(key) in names]
        if len(choices) != 1 or choices[0] in outputs:
            return None
        outputs.append(choices[0])
    entity = label(entity)
    keys = [key for key in rows[0] if label(key) in {entity, entity + " id"}]
    base = label(table.get("base", "").rsplit(".", 1)[0])
    if base in {entity, entity + "s"}:
        keys.extend(key for key in table.get("base_fields", []) if label(key) == "id" and key not in keys)
    if len(keys) != 1 or keys[0] in outputs:
        return None
    key = keys[0]
    if value is None:
        # "This reference code" must resolve inside the named source alone.
        if len(rows) != 1 or key not in table["base_fields"]:
            return None
        value = rows[0][key]
        if not re.fullmatch(r"[\w-]{1,100}", value):
            return None
    matches = [row for row in rows if row[key].casefold() == value.casefold()]
    if len(matches) != 1 or matches[0][key] != value:
        return None
    results = [matches[0][output] for output in outputs]
    if not all(re.fullmatch(r"[\w-]{1,100}", result) for result in results):
        return None
    return key, value, outputs, results, matches[0]


def projection_gap(table, goal, answer, *, receipts=None, columns=None, candidate=None, check=None):
    """Veto inconsistent single-record lookups. Never certify the entire task here."""
    clause = _CLAUSE.search(goal)
    if not clause:
        return ""
    lookup = _named_lookup(table, goal, clause)
    if lookup:
        key, value, fields, results, row = lookup
        if candidate is not None:
            candidate.extend(results)
        if columns is not None:
            columns.extend(fields)
        if answer.strip() != ", ".join(results):
            return f"Return only {', '.join(fields)} for the unique source row with {key}={value}."
        if check is not None and len(fields) == 1:
            check.update(key=key, value=value, field=fields[0], row=row)
        if receipts is not None:
            evidence = ", ".join(f"{k}={v}" for k, v in zip(fields, results))
            receipts.append(f"Unique joined row matching {key}={value} yielded {evidence}")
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
