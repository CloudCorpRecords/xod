"""Bounded two-table reconciliation for explicitly requested total comparisons."""
import csv
import hashlib
import io
from pathlib import Path
import re

from app.agent.record_export import Export

_FILE = r"[\w-][\w.-]*\.(?:csv|tsv)"
_COLUMN = r"[a-z][\w-]{0,47}"
_SEPARATOR = r"(?:, (?:and )?| and )"
_KEYS = rf"{_COLUMN}(?:{_SEPARATOR}{_COLUMN}){{0,3}}"
_REQUEST = re.compile(
    rf"(?:(?:can|could) you |please )?(?:compare|reconcile) (?P<a>{_FILE}) (?:and|with|vs\.?) (?P<b>{_FILE})"
    r"(?: in (?:this|the selected|the current) (?:folder|project|workspace))?"
    rf" (?:by|on|using) (?P<key>{_KEYS})(?:[.,] |,? and )"
    rf"(?:sum (?:the )?(?P<value>{_COLUMN}) (?:by|per|for each) (?:id|key|group|combination|(?P=key))|"
    rf"compare (?:the )?(?P<total>{_COLUMN}) totals)(?:[.,] |,? (?:and|then) )"
    r"(?:save|write|export) (?:the |any |only the )?(?:differences|mismatches|discrepancies) "
    r"(?:to|as|in) (?P<out>[\w-][\w.-]*\.csv)"
    r"(?:[.,]? (?:and |then )?(?:tell me how many(?: (?:there are|you found))?|verify (?:it|the file)))?[.?]?", re.I)
_TOTALS_FIRST = re.compile(
    rf"(?:(?:can|could) you |please )?(?:compare|reconcile) (?:the )?(?P<value>{_COLUMN}) totals "
    rf"(?:by|per|for each) (?P<key>{_KEYS}) (?:in|between|across) (?P<a>{_FILE}) (?:and|with|vs\.?) (?P<b>{_FILE})"
    r"(?P<tail>[.,] .+|,? (?:and|then) .+)", re.I)
_NUMBER = re.compile(r"-?[0-9]{1,15}(?:\.[0-9]{1,2})?")
_ID = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.-]{0,95}")


def plan(query):
    if not isinstance(query, str) or len(query) > 700:
        return None
    text = " ".join(query.split())
    first = _TOTALS_FIRST.fullmatch(text)
    if first:
        text = (f"Compare {first['a']} and {first['b']} by {first['key']}. "
                f"Compare {first['value']} totals{first['tail']}")
    match = _REQUEST.fullmatch(text)
    if not match:
        return None
    files = [match["a"], match["b"], match["out"]]
    key, value = match["key"], match["value"] or match["total"]
    keys = re.split(_SEPARATOR, key, flags=re.I)
    task = Reconciliation(files[:2], files[2], [*keys, value], "", [])
    if (len({s.casefold() for s in files}) != 3
            or len(set(map(str.casefold, task.fields))) != len(task.fields)
            or len(set(map(str.casefold, task.header()))) != len(task.header())):
        task.error = "Use distinct files and columns. The report reserves difference and status."
    if any(path.startswith("-") or Path(path).is_reserved() for path in files):
        task.error = "Please choose ordinary file names beginning with a letter, digit or underscore."
    return task


def _totals(name, text, *fields, trace=None):
    if "\ufffd" in text or "\x00" in text or len(text.encode()) > 60000:
        raise ValueError(f"{name} must be a complete UTF-8 table up to 60,000 bytes.")
    reader = csv.reader(io.StringIO(text.removeprefix("\ufeff"), newline=""),
                        delimiter="\t" if name.lower().endswith(".tsv") else ",", strict=True)
    headers = [s.strip().casefold() for s in next(reader, [])]
    if (not headers or "" in headers or len(set(headers)) != len(headers)
            or not set(map(str.casefold, fields)) <= set(headers)):
        raise ValueError(f"Check the headers in {name}. I need unique columns for {', '.join(fields)}.")
    *indices, vi = [headers.index(field.casefold()) for field in fields]
    totals = {}
    previous_line = reader.line_num
    for row in reader:
        start_line, previous_line = previous_line + 1, reader.line_num
        if not row:
            continue
        if (len(row) != len(headers) or any(not _ID.fullmatch(row[i]) for i in indices)
                or not _NUMBER.fullmatch(row[vi])):
            raise ValueError(f"Check line {reader.line_num} of {name}. I need plain identifiers and a number with up to two decimal places.")
        key = tuple(row[i] for i in indices)
        number = row[vi]
        whole, _, fraction = number.lstrip("-").partition(".")
        cents = int(whole) * 100 + int(fraction.ljust(2, "0"))
        signed = -cents if number.startswith("-") else cents
        totals[key] = totals.get(key, 0) + signed
        if trace is not None:
            trace.setdefault(key, []).append((start_line, signed))
    return totals


def _format(value):
    if value is None:
        return ""
    return f"{'-' if value < 0 else ''}{abs(value)//100}.{abs(value)%100:02d}"


class Reconciliation(Export):
    refresh_on_change = False

    def bind(self, execute, workspace):
        from app.services.activity import report_sources

        async def with_sources(name, args):
            if name != "computer_write_file":
                return await execute(name, args)
            hashes = {n: hashlib.sha256(self.sources[n].encode()).hexdigest() for n in self.inputs}
            token = report_sources.set(hashes)
            try:
                return await execute(name, args)
            finally:
                report_sources.reset(token)

        return super().bind(with_sources, workspace)

    def explain(self, prefix, report):
        """Trace a key or key prefix to exact amounts and physical source lines."""
        traces = [{}, {}]
        totals = [_totals(path, self.sources[path], *self.fields, trace=trace)
                  for path, trace in zip(self.inputs, traces)]
        reader = csv.reader(io.StringIO(report), strict=True)
        if next(reader, []) != self.header():
            raise ValueError
        matches = []
        for row in reader:
            key = tuple(row[:-4])
            if key[:len(prefix)] != prefix:
                continue
            a, b = [side.get(key) for side in totals]
            difference = _format((a or 0) - (b or 0))
            status = "left_only" if b is None else "right_only" if a is None else "changed"
            if a == b or row[-4:] != [_format(a), _format(b), difference, status]:
                raise ValueError
            label = ", ".join(f"{field}={value}" for field, value in zip(self.fields, key))
            lines = [f"**{label}** — difference **{difference}** ({self.inputs[0]} minus {self.inputs[1]})"]
            for path, trace, total in zip(self.inputs, traces, (a, b)):
                entries = trace.get(key, [])
                if not entries:
                    lines.append(f"- {path} has no matching rows.")
                    continue
                values = ", ".join(f"line {line} ({_format(amount)})" for line, amount in entries[:12])
                if len(entries) > 12:
                    values += f" and {len(entries)-12} more rows"
                lines.append(f"- {path} totals {_format(total)} from {values}.")
            matches.append("\n".join(lines))
        if not matches:
            return f"No discrepancy in {self.output} matches that key. Check the spelling, case and leading zeros."
        if len(matches) > 8:
            return f"Found {len(matches)} discrepancies. Narrow the key using {', '.join(self.fields[:-1])} in order."
        return "\n\n".join(matches)

    def _jobs(self):
        return [dict(task=f"Read {name}. Return the file for joint analysis.", tier="standard")
                for name in self.inputs]

    def can_delegate(self, team):
        return all(team._file_lookup(job["task"]) and team._direct_read(job["task"]) == path
                   for job, path in zip(self._jobs(), self.inputs))

    async def read_team(self, team, execute):
        from contextlib import aclosing

        async def read(name, args):
            if (name != "computer_read_file" or set(args) != {"filepath"}
                    or args["filepath"] not in self.inputs):
                return {"success": False, "error": "Only the assigned input tables may be read."}
            result = await execute(name, args)
            if args["filepath"] in self.reads and result.get("success"):
                return dict(result, joint_table=True)
            return result

        async with aclosing(team.delegate_many(self._jobs(), read)) as batch:
            async for event in batch:
                yield event

    def collect(self, results):
        if (len(results) != len(self.inputs) or set(self.reads) != set(self.inputs)
                or any(not r.get("success") or r.get("needs_approval") or r.get("verification") != "complete_read"
                       or [e.get("args") for e in r.get("evidence", []) if e.get("ok")
                           and e.get("tool") == "computer_read_file"] != [{"filepath": path}]
                       for r, path in zip(results, self.inputs))):
            self.error = "Could not verify both workers' input files. No report written."
            return
        for path in self.inputs:
            self.observe("computer_read_file", path, self.reads[path])

    def header(self):
        keys = ["id"] if len(self.fields) == 2 else self.fields[:-1]
        return [*keys, *self.inputs, "difference", "status"]

    def summary(self, body):
        reader = csv.reader(io.StringIO(body), strict=True)
        if next(reader, []) != self.header():
            raise ValueError
        counts = dict(changed=0, left_only=0, right_only=0)
        for row in reader:
            if (len(row) != len(self.header()) or row[-1] not in counts
                    or not all(_ID.fullmatch(k) for k in row[:-4])):
                raise ValueError
            counts[row[-1]] += 1
        n = sum(counts.values())
        noun = "discrepancy" if n == 1 else "discrepancies"
        return (f"Saved and verified {self.output}. Found {n} {noun} by {', '.join(self.fields[:-1])}. "
                f"Different totals — {counts['changed']}. Only in {self.inputs[0]} — {counts['left_only']}. "
                f"Only in {self.inputs[1]} — {counts['right_only']}. Difference is the first total minus the second.")

    async def prepare(self, goal, complete):
        try:
            left, right = [_totals(path, self.sources[path], *self.fields) for path in self.inputs]
            out = io.StringIO()
            writer = csv.writer(out, lineterminator="\n")
            writer.writerow(self.header())
            for key in sorted(left.keys() | right.keys()):
                a, b = left.get(key), right.get(key)
                if a == b:
                    continue
                status = "left_only" if b is None else "right_only" if a is None else "changed"
                writer.writerow([*key, _format(a), _format(b), _format((a or 0) - (b or 0)), status])
            body = out.getvalue()
            if len(body.encode()) > 60000:
                raise ValueError("The differences exceed the 60,000-byte verification limit.")
        except (KeyError, csv.Error, ValueError) as exc:
            self.error = f"Could not reconcile the files. {exc} No report written."
            return
        prompt = ("Does this plan match the user request? Reply YES or NO only.\nRequest: " + goal +
                  f"\nPlan: Sum {self.fields[-1]} by {', '.join(self.fields[:-1])} separately in {self.inputs[0]} and {self.inputs[1]}. "
                  f"Write unequal totals and missing IDs to {self.output}, reopen and count discrepancies.")
        try:
            review = await complete(messages=[{"role":"user", "content":prompt}], temperature=0,
                                    max_tokens=8, think=False, task="work_check")
            if re.fullmatch(r"\s*yes[.!]?\s*", review.get("content") or "", re.I):
                self.body = body
                return
        except Exception:
            self.error = "Model review was unavailable. No report written."
            return
        self.error = "The model could not confirm the comparison plan. No report written."
