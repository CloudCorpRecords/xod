"""Compare a single verified browser export against a user-named ledger."""
import asyncio
from contextlib import closing
import csv
import hashlib
import json
from pathlib import Path
import re
import sqlite3
import time

from app.agent import browser_export, write_recovery
from app.agent.reconciliation import ComparisonQuestion, _FILE, _AMOUNTS, _table, _totals, _format, is_id
from app.services import activity, storage

_REQUEST = re.compile(
    r"(?:does (?:that|it|the draft|the export) (?:match|agree with|line up with)|"
    r"(?:(?:can|could) you |please )?(?:check|compare|reconcile) (?:that|it|the draft|the export) (?:against|with))"
    rf" ({_FILE})(?:(?:[.?,] | and )(?P<math>(?:please )?(?:show (?:me )?the (?:math|calculation|breakdown)|"
    r"break (?:it|that) down)))?[.?]?", re.I)


def _receipt(query, workspace, retry_turn=None):
    owner = activity.origin.get()
    if not workspace or not owner.startswith("chat:") or not activity.chat_turn.get():
        return
    with closing(storage.get_db_connection()) as db:
        rows = db.execute(
            "SELECT id, role, CASE WHEN role='user' THEN substr(content,1,701) END AS content, "
            "CASE WHEN role='assistant' THEN tool_events END AS events, created_at "
            "FROM messages WHERE session_id=? ORDER BY rowid DESC LIMIT ?",
            (owner[5:], 5 if retry_turn else 3)).fetchall()
    if retry_turn:
        # The caller has checked the clarification against this chat and folder.
        # Revalidate the export directly preceding the original ledger question.
        if (len(rows) != 5 or rows[0]["id"] != activity.chat_turn.get()
                or rows[1]["role"] != "assistant" or rows[2]["id"] != retry_turn):
            return
        rows = rows[2:]
    if len(rows) != 3:
        return
    current, previous, source = rows
    if ([r["role"] for r in rows] != ["user", "assistant", "user"]
            or current["id"] != (retry_turn or activity.chat_turn.get()) or current["content"].strip() != query.strip()
            or not 0 <= time.time() - previous["created_at"] <= 1800):
        return
    op = write_recovery.latest(owner)
    if not op or op["turn"] != source["id"] or not op.get("exclusive"):
        return
    path = Path(op["verified_path"])
    digest = op["verified_sha256"]
    if (path.suffix.lower() != ".csv" or browser_export.destination(workspace, path.name) != path
            or path.parent != Path(op["workspace"]) or path != Path(op["path"])
            or path.is_symlink() or path.resolve(strict=True) != path or not path.is_file()
            or not re.fullmatch("[a-f0-9]{64}", digest)):
        return
    evidence = [e for e in json.loads(previous["events"]) if e.get("type") == "tool_result"
                and re.fullmatch(r"draft_(?:write|read(?:_[12])?)", e.get("id") or "")
                and e["data"]["success"] is True]
    if (len(evidence) == 2 and evidence[0]["id"] == "draft_write"
            and evidence[1]["id"].startswith("draft_read")
            and all(e["name"] == f"computer_{action}_file" and e["data"]["sha256"] == digest
                    and Path(e["data"]["filepath"]) == path for e, action in zip(evidence, ("write", "read")))):
        return path.name, digest


async def resolve(query, workspace):
    if not isinstance(query, str) or len(query) > 700:
        return None, None
    match = _REQUEST.fullmatch(" ".join(query.split()))
    if not match:
        return None, None
    try:
        receipt = await asyncio.to_thread(_receipt, query, workspace)
    except (AttributeError, KeyError, TypeError, ValueError, RuntimeError, OSError, sqlite3.Error):
        receipt = None
    if not receipt:
        return None, "I couldn't verify a recent browser CSV export in this chat and folder. Please name both files."
    return _job(query, match, receipt)


def repair_job(request, workspace, marker, replacement):
    invalid = (None, "Please repeat the comparison with both filenames.")
    query = " ".join(request["content"].split())
    match = _REQUEST.fullmatch(query)
    if not match or len(query) > 700:
        return invalid
    receipt = _receipt(request["content"], workspace, retry_turn=request["id"])
    if not receipt or marker != {"draft_ledger": receipt[1]}:
        return invalid
    if replacement:
        query = query[:match.start(1)] + replacement + query[match.end(1):]
        match = _REQUEST.fullmatch(query)
        if len(query) > 700 or not match or match[1] != replacement:
            return invalid
    job, notice = _job(query, match, receipt)
    if job:
        job["comparison_reply"].retried = True
    return job, notice


def _job(query, match, receipt):
    first, digest = receipt
    second = match[1]
    if second.casefold() == first.casefold() or second.startswith("-") or Path(second).is_reserved():
        return None, "Choose a distinct ledger in this folder."
    task = DraftComparison([first, second], "", [], "", [])
    task.digest = digest
    task.breakdown = bool(match["math"])
    return {"goal": query, "kind": "computer", "comparison_reply": task}, None


def _columns(name, text):
    headers = _table(name, text, [])[1]
    mapping = {re.sub("[ -]+", "_", h): h for h in headers}
    if len(mapping) != len(headers):
        raise ValueError(f"Ambiguous headers in {name}.")
    return mapping


def _breakdown(entries, total):
    """Keep the arithmetic exact and bounded even with thousands of split payments."""
    if len(entries) > 12:
        positive = sum(value for _, value in entries if value > 0)
        negative = sum(value for _, value in entries if value < 0)
        return (f"Across {len(entries)} matching entries, positive amounts total {_format(positive)} "
                f"and negative amounts total {_format(negative)}. "
                f"{_format(positive)} - {_format(-negative)} = {_format(total)}.")
    terms = [_format(entries[0][1])]
    for _, value in entries[1:]:
        terms.append(("- " if value < 0 else "+ ") + _format(abs(value)))
    return "In line order, " + " ".join(terms) + " = " + _format(total) + "."


class DraftComparison(ComparisonQuestion):
    breakdown = False
    retried = False

    def offer_repair(self):
        first, ledger = self.inputs
        if (self.retried or not self.error or self.body or self.unavailable != ledger
                or ledger in self.sources or ledger in self.reads):
            return
        text = self.sources.get(first, self.reads.get(first, {}).get("content"))
        if not isinstance(text, str):
            return
        if hashlib.sha256(text.encode()).hexdigest() != self.digest:
            self.error = "The browser export changed. Please check it before comparing."
            return
        self.repair = {"draft_ledger": self.digest}
        self.error = (f"I couldn't read {ledger}. I kept {first} unchanged. "
                      'Say "Retry the comparison" when the ledger is ready, or "Use another.csv instead".')

    def summary(self, body):
        return body

    async def prepare(self, goal, complete):
        first, second = self.inputs
        if self.fingerprints()[0] != self.digest:
            self.error = "The browser export changed. Please check it before comparing."
            return
        try:
            a, b = [_columns(p, self.sources[p]) for p in self.inputs]
            shared = a.keys() & b.keys()
            ids = {c for c in shared if is_id(c) or c in {"reference_code", "reference", "invoice_number"}}
            amounts = shared & (_AMOUNTS | {"net_total", "gross_total"})
            units = (a.keys() | b.keys()) & {"currency", "currency_code", "ccy"}
            if len(ids) != 1 or len(amounts) != 1:
                raise ValueError("I need one shared identifier and one shared amount column.")
            if len(units) > 1 or not units <= shared:
                raise ValueError("Use the same currency column in both files.")
            self.fields = [*ids, *units, *amounts]
            rows = {}
            left = _totals(first, self.sources[first], *(a[c] for c in self.fields), trace=rows)
            if sum(map(len, rows.values())) != 1:
                raise ValueError("I need a single exported draft row.")
            key, = left
            trace = {}
            right = _totals(second, self.sources[second], *(b[c] for c in self.fields), trace=trace)
        except (KeyError, ValueError, csv.Error) as exc:
            self.error = f"Could not compare the draft. {exc}"
            return
        label = " / ".join(key)
        body = f"{label} — {first} shows {_format(left[key])}. "
        if key not in right:
            body += f"No matching entry in {second}."
        else:
            delta = left[key] - right[key]
            lines = trace[key]
            locations = ", ".join(str(i) for i, _ in lines[:12])
            if len(lines) > 12:
                locations += f" and {len(lines)-12} more"
            body += (f"{second} totals {_format(right[key])} (lines {locations}). "
                     + ("Match." if delta == 0 else f"Mismatch. Draft minus ledger is {_format(delta)}."))
            if self.breakdown:
                body += "\n\n" + _breakdown(lines, right[key])
        detail = " Show the signed calculation for matching entries." if self.breakdown else ""
        prompt = ("Does this plan match the user request? Reply YES or NO only.\nRequest: " + goal +
                  f"\nContext: The last draft was exported to {first}."
                  f"\nPlan: Compare its {self.fields[-1]} with the sum for the same "
                  f"{', '.join(self.fields[:-1])} in {second}.{detail} Recheck both files and report in chat.")
        await self._review(prompt, body, complete)
