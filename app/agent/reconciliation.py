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


def _table(name, text, fields):
    if "\ufffd" in text or "\x00" in text or len(text.encode()) > 60000:
        raise ValueError(f"{name} must be a complete UTF-8 table up to 60,000 bytes.")
    reader = csv.reader(io.StringIO(text.removeprefix("\ufeff"), newline=""),
                        delimiter="\t" if name.lower().endswith(".tsv") else ",", strict=True)
    headers = [s.strip().casefold() for s in next(reader, [])]
    if (not headers or "" in headers or len(set(headers)) != len(headers)
            or not set(map(str.casefold, fields)) <= set(headers)):
        raise ValueError(f"Check the headers in {name}. I need unique columns for {', '.join(fields)}.")
    return reader, headers


def _totals(name, text, *fields, trace=None):
    reader, headers = _table(name, text, fields)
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
    review_label = "comparison plan"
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

        async with aclosing(team.delegate_many(self._jobs(), read, joint_reads=True)) as batch:
            async for event in batch:
                yield event

    def collect(self, results):
        if (len(results) != len(self.inputs) or set(self.reads) != set(self.inputs)
                or any(not r.get("success") or r.get("needs_approval") or r.get("verification") != "complete_read"
                       or [e.get("args") for e in r.get("evidence", []) if e.get("ok")
                           and e.get("tool") == "computer_read_file"] != [{"filepath": path}]
                       for r, path in zip(results, self.inputs))):
            self.error = "Could not verify all workers' input files. No report written."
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

    def _input_fields(self, path):
        return self.fields

    async def prepare(self, goal, complete):
        try:
            left, right = [_totals(path, self.sources[path], *self._input_fields(path)) for path in self.inputs]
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
                  + (f"Write unequal totals and missing IDs to {self.output}, reopen and count discrepancies."
                     if self.output else "Recheck both files and show unequal totals and missing IDs in chat."))
        await self._review(prompt, body, complete)

    async def _review(self, prompt, body, complete):
        try:
            review = await complete(messages=[{"role":"user", "content":prompt}], temperature=0,
                                    max_tokens=8, think=False, task="work_check")
            if re.fullmatch(r"\s*yes[.!]?\s*", review.get("content") or "", re.I):
                self.body = body
                return
        except Exception as exc:
            from app.services.long_execution import Pause, ContextFull
            if isinstance(exc, (Pause, ContextFull)):
                raise
            self.error = "Model review was unavailable. No report written."
            return
        self.error = f"The model could not confirm the {self.review_label}. No report written."


_AMOUNTS = {"amount", "total", "amount_paid", "net_amount", "gross_amount"}


def is_id(column):
    return column in {"id", "sku"} or (column.endswith("_id") and bool(re.fullmatch(_COLUMN, column)))


def is_comparison_column(column):
    return column in _AMOUNTS or is_id(column)


_PAIR = rf"(?P<a>{_FILE}) (?:and|with|against|vs\.?) (?P<b>{_FILE})"
_QUESTIONS = [
    re.compile(rf"(?:do|does) (?:the )?totals (?:in|from|for) {_PAIR} (?:match|agree|line up)[.?]?", re.I),
    re.compile(rf"(?:(?:can|could) you |please )?(?:compare|reconcile|check) {_PAIR}"
               r"(?:[.?] |,? and |, )(?:(?:show|tell) me (?:the )?(?:differences|mismatches|discrepancies)|"
               r"(?:show me )?which (?P<entity>orders|invoices|payments|totals|ids) (?:don't match|don’t match|differ|are off)|"
               r"(?:do the totals match|where do the totals differ|what doesn't match))[.?]?", re.I),
]


def question(query):
    if not isinstance(query, str) or len(query) > 700:
        return None
    for pattern in _QUESTIONS:
        match = pattern.fullmatch(" ".join(query.split()))
        if match:
            files = [match["a"], match["b"]]
            task = ComparisonQuestion(files, "", [], "", [])
            task.entity = (match.groupdict().get("entity") or "").casefold()
            if files[0].casefold() == files[1].casefold() or any(
                    path.startswith("-") or Path(path).is_reserved() for path in files):
                task.error = "Please choose two distinct files in the selected folder."
            return task


class ReadOnlyQuestion(Reconciliation):
    """Verified local reads and post-review checks with no write capability."""
    needs_columns = False
    repair = None
    proof = "Verified totals against two complete, unchanged input files."
    review_label = "comparison plan"

    def offer_repair(self):
        pass

    def bind(self, execute, workspace):
        scoped = super().bind(execute, workspace)

        async def read(name, args):
            if (self.error or name != "computer_read_file" or set(args) != {"filepath"}
                    or args["filepath"] not in self.inputs):
                return {"success": False, "error": "Only the named input files may be read."}
            result = await scoped(name, args)
            if isinstance(result, dict) and result.get("success") is False and not any(
                    result.get(k) for k in ("refused", "needs_approval", "embedded_instructions")):
                from app.agent.record_export import transient_read
                if result.get("file_missing") is True or transient_read(result):
                    self.unavailable = args["filepath"]
            return result
        return read

    def calls(self, step):
        return [] if self.error or self.verified else self.read_calls(step)

    def observe(self, name, path, res):
        super().observe(name, path, res)
        self.verified = bool(self.body and not self.error and self.confirmed == set(self.inputs))


def _schema(headers):
    """Map display labels to logical fields without changing source bytes or values."""
    names = {}
    for raw in headers:
        name = re.sub(r"[ -]+", "_", raw)
        name = {"ccy": "currency", "currency_code": "currency", "currencycode": "currency",
                "amountpaid": "amount_paid", "paid_amount": "amount_paid",
                "orderid": "order_id", "invoiceid": "invoice_id",
                "paymentid": "payment_id"}.get(name, name)
        if name in names and (is_comparison_column(name) or name == "currency"):
            raise ValueError(f"Multiple columns could mean {name}. Use one unambiguous column.")
        names[name] = raw
    return names


def _outstanding(rows, fields):
    """Positive, uncovered groups only. Never offset across IDs or currencies."""
    groups = {}
    for row in rows:
        left, right, delta, _ = row[-4:]
        if not left or left.startswith("-") or left == "0.00" or delta.startswith("-") or delta == "0.00":
            continue
        unit = row[1] if len(fields) == 3 else ""
        bucket = groups.setdefault(unit, [0, 0, 0, 0])
        if right.startswith("-") and right != "-0.00":
            bucket[3] += 1
            continue
        bucket[0 if not right or right == "0.00" else 1] += 1
        bucket[2] += int(delta.replace(".", ""))
    lines = []
    for unit, (unpaid, partial, cents, reversed_count) in sorted(groups.items())[:12]:
        prefix = f"{unit} — " if unit else ""
        if unpaid or partial:
            lines.append(f"{prefix}{unpaid} with no net payment, {partial} partially paid. "
                         f"Open balance in these files **{_format(cents)}**.")
        if reversed_count:
            lines.append(f"{prefix}{reversed_count} with negative net payments need separate review.")
    if len(groups) > 12:
        lines.append(f"Showing 12 of {len(groups)} currencies.")
    return lines


class ComparisonQuestion(ReadOnlyQuestion):
    """Use the verified table pipeline without granting a write operation."""
    entity = ""
    expected_sources = None
    selection = ()
    retained = None
    payment_pair = False
    mapping_note = ""

    def _input_fields(self, path):
        return [self.schemas[path][field] for field in self.fields]

    def offer_repair(self):
        """Remember only a digest of the good side after one missing or locked input."""
        if (type(self) is not ComparisonQuestion or self.body or not self.error
                or self.expected_sources is not None or self.retained or not self.unavailable):
            return
        missing = self.unavailable
        good = self.inputs[1 - self.inputs.index(missing)]
        text = self.sources.get(good, self.reads.get(good, {}).get("content"))
        if not isinstance(text, str) or missing in self.sources or missing in self.reads:
            return
        self.repair = {"index": self.inputs.index(missing), "sha256": hashlib.sha256(text.encode()).hexdigest()}
        self.error = (f"I read {good} but couldn't read {missing}. No report written. "
                      'Fix the file and say "Retry the comparison", or name a replacement, '
                      'for example "Use another.csv instead". I will recheck both files.')

    unavailable = None

    def fingerprints(self):
        return [hashlib.sha256(self.sources[path].encode()).hexdigest() for path in self.inputs]

    async def prepare(self, goal, complete):
        try:
            self.schemas = {path: _schema(_table(path, self.sources[path], [])[1]) for path in self.inputs}
            a, b = [set(self.schemas[path]) for path in self.inputs]
        except (KeyError, csv.Error, ValueError) as exc:
            self.error = f"Could not check the headers. {exc}"
            return
        if self.retained:
            index, digest = self.retained
            if self.fingerprints()[index] != digest:
                self.error = f"{self.inputs[index]} changed while I waited. Please repeat the comparison with both filenames."
                return
        if self.expected_sources is not None and self.fingerprints() != self.expected_sources:
            self.error = "An input changed while I waited for your answer. Please repeat the comparison."
            return
        ids = {c for c in a & b if is_id(c)}
        if self.entity in {"orders", "invoices", "payments"}:
            ids &= {self.entity[:-1] + "_id"}
        self.payment_pair = bool(self.entity in {"orders", "invoices"} and
                                 re.search(r"(?:^|[_.-])" + self.entity[:-1] + r"s?(?=[_.-])", self.inputs[0], re.I)
                                 and re.search(r"(?:^|[_.-])payments?(?=[_.-])", self.inputs[1], re.I))
        if self.payment_pair and not self.selection and (a & _AMOUNTS) != (b & _AMOUNTS) and (
                len(a & _AMOUNTS) > 1 or len(b & _AMOUNTS) > 1):
            self.error = "Several amount columns could apply. Please identify the billed and paid amounts in each file."
            return
        if (self.payment_pair and (a & _AMOUNTS) in ({"amount"}, {"total"})
                and (b & _AMOUNTS) in ({"amount_paid"}, {"amount"}) and not a & b & _AMOUNTS):
            for path, columns in zip(self.inputs, (a, b)):
                original = next(iter(columns & _AMOUNTS))
                self.schemas[path]["amount"] = self.schemas[path][original]
                columns.add("amount")
        amounts = a & b & _AMOUNTS
        units = (a | b) & {"currency", "currency_code", "ccy"}
        if len(units) > 1 or not units <= (a & b):
            self.error = "Use the same single currency column in both tables so I can keep currencies separate."
            return
        if self.selection:
            if not set(self.selection) <= ids | amounts:
                self.error = "That selection doesn't match the shared ID and amount columns. Please repeat the comparison."
                return
            if ids.intersection(self.selection):
                ids.intersection_update(self.selection)
            if amounts.intersection(self.selection):
                amounts.intersection_update(self.selection)
        if not ids or not amounts:
            self.error = "I couldn't identify a shared ID and amount column. Check the headers in both files."
            return
        if len(ids) != 1 or len(amounts) != 1:
            if self.selection:
                self.error = "I still need one ID and one amount. Repeat the comparison and choose both columns."
                return
            self.needs_columns = True
            self.error = (f"Which columns should I use? Shared IDs — {', '.join(sorted(ids)[:8])}. "
                          f"Amounts — {', '.join(sorted(amounts))}. "
                          f'For example, reply "Use {min(ids)} and {min(amounts)}".')
            return
        self.fields = [*ids, *units, *amounts]
        mappings = []
        for path in self.inputs:
            for logical, raw in zip(self.fields, self._input_fields(path)):
                if raw != logical:
                    mappings.append(f"{path} ({raw} as {logical})")
        if mappings:
            self.mapping_note = "Column mapping — " + ", ".join(mappings) + "."
            goal += "\n" + self.mapping_note
        if self.selection:
            goal += f"\nUser clarification: Sum {self.fields[-1]} by {self.fields[0]}."
        await super().prepare(goal, complete)

    def summary(self, body):
        rows = list(csv.reader(io.StringIO(body), strict=True))[1:]
        n = len(rows)
        noun = "discrepancy" if n == 1 else "discrepancies"
        lines = [f"Found {n} {noun} by {', '.join(self.fields[:-1])}. "
                 f"I summed {self.fields[-1]} for each group in {self.inputs[0]} and {self.inputs[1]}."]
        if self.mapping_note:
            lines.append(self.mapping_note)
        if self.payment_pair and self.fields[-1] in {"amount", "total"}:
            balances = _outstanding(rows, self.fields)
            lines.extend(balances or ["No positive shortfalls found in the matched billing and payment data."])
        if rows:
            lines.append("Differences are first minus second. Missing entries count as zero for subtraction.")
        for row in rows[:20]:
            key = " · ".join(row[:-4])
            left, right, delta, _ = row[-4:]
            lines.append(f"- \x60{key}\x60 — {left or 'missing'} vs {right or 'missing'} (difference {delta})")
        if n > 20:
            lines.append(f"Showing 20 of {n}. Request a CSV export for the full list.")
        return "\n".join(lines)
