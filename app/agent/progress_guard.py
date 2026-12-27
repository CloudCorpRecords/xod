"""Bound model-generated retries without interfering with planned reads or polling."""
import hashlib
import json
import re

from app.agent.tool_args import parse_tool_arguments

_READS = {"computer_read_file", "computer_list_directory", "computer_find_files", "locate_files"}
_WRITES = {"computer_write_file", "computer_edit_file"}
_TRACK = _READS | _WRITES | {"computer_run_command", "computer_start_job"}
_POLL = re.compile(r"\b(?:monitor|poll|watch|periodically|repeatedly|until|every \d+|twice|again|repeat|retry|times)\b", re.I)


def _digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, default=str).encode()).digest()


class ProgressGuard:
    """Track equal results within a run. No file contents or command lines in notices."""

    def __init__(self, goal):
        self.polling = bool(_POLL.search(goal))
        self.history = {}
        self.written = {}
        self.warnings = 0

    def observe(self, name, args, result, failed):
        if not isinstance(result, dict) or result.get("needs_approval"):
            return
        if name not in _READS and not failed:
            # A successful mutation or command may change the meaning of earlier observations.
            self.history.clear()
            if name not in _WRITES:
                self.written.clear()
            self.warnings = 0
        if name not in _TRACK or (not failed and name not in _READS | _WRITES):
            return
        key = _digest((name, args))
        if failed:
            outcome = ("failure", _digest([result.get(k) for k in (
                "error", "status", "exit_code", "stdout", "stderr", "refused", "transient_read")]))
        elif name in _WRITES:
            if result.get("success") is not True:
                return
            self.written[_digest(args.get("filepath") or args.get("file_path") or args.get("path"))] = key
            return
        else:
            outcome = ("read", _digest(result))
        last, count = self.history.get(key, (None, 0))
        self.history[key] = (outcome, count + 1 if last == outcome else 1)

    def blocked(self, calls):
        """Withhold the entire dependent batch before dispatch, including any handoffs."""
        batch = set()
        for call in calls:
            fn = call.get("function") or {}
            name = fn.get("name")
            if name not in _TRACK:
                continue
            args, error = parse_tool_arguments(fn.get("arguments") or "{}")
            if error:
                continue
            key = _digest((name, args))
            prior, count = self.history.get(key, (None, 0))
            if name in _WRITES and (key in batch or key in self.written.values()):
                return "write", name
            batch.add(key)
            if count >= 2 and not self.polling:
                return prior[0], name
        return None


def stable_files(entries):
    """Collapse identical snapshots only. Never guess between versions."""
    files = {}
    for entry in entries or ():
        name, text = entry["file"], entry["result"]
        if files.setdefault(name, text) != text:
            return None
    return files or None


def linked_values(goal, files):
    """Follow an unambiguous chain through complete, flat key/value files."""
    if not files or not 2 <= len(files) <= 6 or not re.search(
            r"\b(?:return|give|show|provide|output|reply with) (?:only|just) (?:the )?"
            r"[\w -]{0,40}\b(?:id|identifier|number|code|sku|extension) for ", goal, re.I):
        return None
    tables = {}
    for filename, text in files.items():
        table = {}
        for line in text.splitlines():
            if not line.strip():
                continue
            pair = re.fullmatch(r"([\w][\w -]{0,63}?)\s*[:=]\s*([\w][\w.-]{0,79})\s*", line)
            if not pair or pair[1].casefold() in table:
                return None
            table[pair[1].casefold()] = (pair[1], pair[2])
        tables[filename] = table
    roots = [(name, key) for name, table in tables.items() for key in table
             if re.search(r"\bfor (?:the )?" + re.escape(key) + r"[.!?]?$", goal.strip(), re.I)]
    if len(roots) != 1:
        return None
    name, key = roots[0]
    chain = []
    while tables:
        label, value = tables.pop(name)[key]
        chain.append((name, label, value))
        if not tables:
            return chain
        matches = [(n, value.casefold()) for n, table in tables.items()
                   if value.casefold() in table and table[value.casefold()][0] == value]
        if len(matches) != 1:
            return None
        name, key = matches[0]
