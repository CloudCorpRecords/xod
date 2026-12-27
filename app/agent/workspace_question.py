"""Resolve short read-only questions from an explicitly selected folder's filenames."""
import os
from pathlib import Path
import re


def _intent(query):
    q = " ".join(query.strip().rstrip(".?!").split()).replace("’", "'")
    q = re.sub(r"^(?:(?:can|could|would) you |please |hey xod,? )", "", q, flags=re.I)
    lookup = q
    q = re.sub(r"^(?:help me |(?:figure|find) out |tell me |show me ){1,2}", "", q, flags=re.I)
    q = re.sub(r"^(why) (it|this|(?:my|the) (?:app|script|program|project|build)) "
               r"(crashed|failed|broke)$", lambda m: f"why did {m[2]} " + {
                   "crashed": "crash", "failed": "fail", "broke": "break"}[m[3].lower()], q, flags=re.I)
    if re.fullmatch(r"(?:why (?:did|does) (?:it|this|(?:my|the) (?:app|script|program|project|build)) "
                    r"(?:keep )?(?:crash(?:ing)?|fail(?:ing)?|break)|what (?:went wrong|broke|"
                    r"caused (?:this|the) (?:crash|failure|error))|(?:debug|diagnose|explain|investigate) "
                    r"(?:this|the) (?:crash|failure|error|traceback))", q, re.I):
        return "crash", ""
    if re.fullmatch(r"(?:how much (?:money )?(?:are (?:we|you) |am I )(?:still )?owed|"
                    r"how much (?:is|remains) (?:still )?(?:outstanding|unpaid)|"
                    r"(?:are we|am I) (?:still )?missing (?:any )?payments|"
                    r"(?:what(?:'s| is)|show me) (?:our |my |the )?(?:outstanding|unpaid) balance)", q, re.I):
        return "balance", ""
    if re.fullmatch(r"(?:(?:did|have) (?:we|I) (?:get|got|been) paid for (?:all (?:the |our )?orders|every order)|"
                    r"(?:which|what) (?:of (?:our|my|the) )?(?:orders|invoices|payments) (?:don't match|are off|are unpaid|are missing payments|haven't been paid|didn't get paid)|"
                    r"(?:do|does) (?:the |my |our )?(?:payments|orders|invoices|totals|numbers) "
                    r"(?:and (?:the )?(?:payments|orders|invoices) )?(?:match|add up|line up)|"
                    r"(?:check|reconcile|compare) (?:my |our |the )?(?:orders|invoices) (?:with|against|and) (?:the )?payments)", q, re.I):
        return "money", ""
    if re.fullmatch(r"(?:what(?: is|'s)|look up|get|check|tell me|find) (?:the )?"
                    r"(?:[\w-]+ ){0,4}(?:id|identifier|code|number|reference|sku) (?:for|where) .+", lookup, re.I):
        return "lookup", lookup
    return None, ""


def resolve(query, workspace):
    """Return (specific query, clarification). No file contents or model calls here."""
    if not workspace or len(query) > 300 or re.search(r"[/\\\n]|\.(?:csv|tsv|log|txt|json|py)\b", query, re.I):
        return None, None
    kind, short = _intent(query)
    if not kind:
        return None, None
    root = Path(workspace)
    if not root.is_absolute():
        return None, None
    names = []
    try:
        with os.scandir(root) as entries:
            for i, item in enumerate(entries):
                if i >= 500:
                    return None, "This folder is large. Which files should I check?"
                if not item.name.startswith(".") and item.is_file(follow_symlinks=False):
                    names.append(item.name)
    except OSError:
        return None, "I couldn't inspect the selected folder. Please check its location."
    if kind == "crash":
        logs = [n for n in names if n.lower().endswith(".log") or
                re.search(r"(?:crash|traceback|error|failure).*\.txt$", n, re.I)]
        if len(logs) == 1 and re.fullmatch(r"\w[\w.-]*\.(?:txt|log)", logs[0], re.I):
            return f"Why did this crash? Check {logs[0]}.", None
        if logs:
            return None, "Which crash log should I check? Include its filename in your question."
        if re.search(r"what (?:went wrong|broke)", query, re.I):
            return None, None
        return None, "I couldn't find a crash log in this folder. Where is the log or traceback?"
    tables = [n for n in names if n.lower().endswith((".csv", ".tsv", ".json"))]
    if kind in {"money", "balance"}:
        tables = [n for n in tables if not n.lower().endswith(".json")]
        orders = [n for n in tables if re.search(r"(?:^|[_. -])(?:orders?|invoices?)(?=[_. -])", n, re.I)]
        payments = [n for n in tables if re.search(r"(?:^|[_. -])(?:payments?|payouts?|receipts?)(?=[_. -])", n, re.I)]
        entity = re.search(r"\b(orders?|invoices?)\b", query, re.I)
        if entity:
            kind_name = entity[1].casefold().rstrip("s")
            orders = [n for n in orders if re.search(rf"(?:^|[_. -]){kind_name}s?(?=[_. -])", n, re.I)]
        if len(orders) == len(payments) == 1 and orders != payments:
            a, b = orders[0], payments[0]
        elif len(tables) == 2 and not orders and not payments and "total" in query.lower():
            a, b = sorted(tables)
        else:
            return None, "Which two files should I compare? Name the orders and payments files."
        from app.agent import reconciliation
        question = f"Do the totals in {a} and {b} match?"
        if kind == "balance":
            roles = re.findall(r"(?:^|[_. -])(orders?|invoices?)(?=[_. -])", a, re.I)
            if len(roles) != 1 or not re.search(r"(?:^|[_. -])payments?(?=[_. -])", b, re.I):
                return None, "Which files show what was billed and what was paid?"
            kind_name = roles[0].casefold().rstrip("s")
        if entity or kind == "balance":
            question = f"Check {a} against {b}. Which {kind_name}s don't match?"
        task = reconciliation.question(question)
        if task and not task.error and task.inputs == [a, b]:
            return question, None
        return None, "Which two files should I compare? Please use simple filenames without spaces."
    if kind == "lookup" and tables:
        from app.agent import record_lookup
        if len(tables) > 1:
            return None, "Which table should I use? Include its filename in the question."
        if not re.fullmatch(r"[\w-][\w.-]*\.(?:csv|tsv|json)", tables[0], re.I):
            return None, "Please specify the table and column to check."
        question = f"{short} in {tables[0]}"
        plan = record_lookup.plan(question)
        if plan and plan[0] == tables[0]:
            return question, None
    return None, None
