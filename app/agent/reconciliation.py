"""Bounded two-table reconciliation for explicitly requested total comparisons."""
import csv
import hashlib
import io
from pathlib import Path
import re

from app.agent.record_export import Export
from app.agent.tabular_evidence import joint_read

_FILE = r"[\w-][\w.-]*\.(?:csv|tsv)"
_COLUMN = r"[a-z][\w-]{0,47}"
_REQUEST = re.compile(
    rf"(?:(?:can|could) you |please )?(?:compare|reconcile) (?P<a>{_FILE}) (?:and|with|vs\.?) (?P<b>{_FILE})"
    r"(?: in (?:this|the selected|the current) (?:folder|project|workspace))?"
    rf" (?:by|on|using) (?P<key>{_COLUMN})(?:[.,] |,? and )"
    rf"(?:sum (?:the )?(?P<value>{_COLUMN}) (?:by|per|for each) (?:id|key|(?P=key))|"
    rf"compare (?:the )?(?P<total>{_COLUMN}) totals)(?:[.,] |,? (?:and|then) )"
    r"(?:save|write|export) (?:the |any |only the )?(?:differences|mismatches|discrepancies) "
    r"(?:to|as|in) (?P<out>[\w-][\w.-]*\.csv)"
    r"(?:[.,]? (?:and |then )?(?:tell me how many(?: (?:there are|you found))?|verify (?:it|the file)))?[.?]?", re.I)
_TOTALS_FIRST = re.compile(
    rf"(?:(?:can|could) you |please )?(?:compare|reconcile) (?:the )?(?P<value>{_COLUMN}) totals "
    rf"(?:by|per|for each) (?P<key>{_COLUMN}) (?:in|between|across) (?P<a>{_FILE}) (?:and|with|vs\.?) (?P<b>{_FILE})"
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
    task = Reconciliation(files[:2], files[2], [key, value], "", [])
    if len({s.casefold() for s in files}) != 3 or key.casefold() == value.casefold():
        task.error = "Choose two distinct input files, a new report file and separate ID and amount columns."
    if any(path.startswith("-") or Path(path).is_reserved() for path in files):
        task.error = "Please choose ordinary file names beginning with a letter, digit or underscore."
    return task


def _totals(name, text, key, amount):
    if "\ufffd" in text or "\x00" in text or len(text.encode()) > 60000:
        raise ValueError(f"{name} must be a complete UTF-8 table up to 60,000 bytes.")
    reader = csv.reader(io.StringIO(text.removeprefix("\ufeff"), newline=""),
                        delimiter="\t" if name.lower().endswith(".tsv") else ",", strict=True)
    headers = [s.strip().casefold() for s in next(reader, [])]
    if (not headers or "" in headers or len(set(headers)) != len(headers)
            or not {key.casefold(), amount.casefold()} <= set(headers)):
        raise ValueError(f"Check the headers in {name}. I need unique {key} and {amount} columns.")
    ki, vi = headers.index(key.casefold()), headers.index(amount.casefold())
    totals = {}
    for row in reader:
        if not row:
            continue
        if len(row) != len(headers) or not _ID.fullmatch(row[ki]) or not _NUMBER.fullmatch(row[vi]):
            raise ValueError(f"Check line {reader.line_num} of {name}. I need a plain ID and a number with up to two decimal places.")
        number = row[vi]
        whole, _, fraction = number.lstrip("-").partition(".")
        cents = int(whole) * 100 + int(fraction.ljust(2, "0"))
        totals[row[ki]] = totals.get(row[ki], 0) + (-cents if number.startswith("-") else cents)
    return totals


def _format(value):
    if value is None:
        return ""
    return f"{'-' if value < 0 else ''}{abs(value)//100}.{abs(value)%100:02d}"


class Reconciliation(Export):
    def bind(self, execute, workspace):
        if not workspace or not Path(workspace).is_absolute() or not Path(workspace).is_dir():
            self.error = "Choose the folder containing both input files."
            return execute
        root = Path(workspace).resolve()
        self.confirmed = set()
        self.reads = {}

        async def scoped(name, args):
            path = args["filepath"]
            if path not in [*self.inputs, self.output] or (root / path).resolve().parent != root or (root / path).is_symlink():
                return {"success": False, "error": "Expected a file directly inside the selected folder."}
            if name != "computer_read_file":
                if name != "computer_write_file" or path != self.output or not args.get("create_only"):
                    return {"success": False, "error": "Unexpected reconciliation operation."}
                return await execute(name, args)
            token = joint_read.set(path)
            try:
                result = await execute(name, args)
            finally:
                joint_read.reset(token)
            if not isinstance(result, dict) or not result.get("success") or result.get("needs_approval"):
                return result
            text = result.get("content")
            if (not isinstance(text, str) or result.get("embedded_instructions") or result.get("error")
                    or result.get("is_truncated") or result.get("sliced_range")
                    or Path(result.get("filepath") or "") != root / path
                    or hashlib.sha256(text.encode()).hexdigest() != result.get("sha256")):
                return {"success": False, "error": "I couldn't verify the complete file."}
            self.reads[path] = result
            return {"success": True, "filepath": result["filepath"], "summary": f"Read and hashed {path} locally."}
        return scoped

    def observe(self, name, path, res):
        if name == "computer_read_file":
            res = self.reads.pop(path, res)
            if path in self.sources:
                if not isinstance(res, dict) or not res.get("success") or res.get("content") != self.sources[path]:
                    self.error = f"I couldn't confirm {path} stayed unchanged. No report written."
                else:
                    self.confirmed.add(path)
                return
        super().observe(name, path, res)

    def calls(self, step):
        if self.body and not self.error and not self.written and self.confirmed != set(self.inputs):
            # Recheck both sources after inference, before creating a report.
            return self.read_calls(step)
        return super().calls(step)

    def header(self):
        return ["id", self.inputs[0], self.inputs[1], "difference", "status"]

    def summary(self, body):
        reader = csv.reader(io.StringIO(body), strict=True)
        if next(reader, []) != self.header():
            raise ValueError
        counts = dict(changed=0, left_only=0, right_only=0)
        for row in reader:
            if len(row) != 5 or row[4] not in counts or not _ID.fullmatch(row[0]):
                raise ValueError
            counts[row[4]] += 1
        n = sum(counts.values())
        noun = "discrepancy" if n == 1 else "discrepancies"
        return (f"Saved and verified {self.output}. Found {n} {noun} by {self.fields[0]}. "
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
                writer.writerow([key, _format(a), _format(b), _format((a or 0) - (b or 0)), status])
            body = out.getvalue()
            if len(body.encode()) > 60000:
                raise ValueError("The differences exceed the 60,000-byte verification limit.")
        except (KeyError, csv.Error, ValueError) as exc:
            self.error = f"Could not reconcile the files. {exc} No report written."
            return
        prompt = ("Does this plan match the user request? Reply YES or NO only.\nRequest: " + goal +
                  f"\nPlan: Sum {self.fields[1]} by {self.fields[0]} separately in {self.inputs[0]} and {self.inputs[1]}. "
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
