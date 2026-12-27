"""Verify Python traceback frames inside the selected project without executing source."""
import builtins
import hashlib
import stat
from pathlib import Path
import re

from app.agent.reconciliation import ReadOnlyQuestion

_NAME = r"[\w][\w.-]*\.(?:py|log|txt)"
_LIST = rf"({_NAME}(?:(?:, (?:and )?| and ){_NAME}){{0,3}})"
_QUERY = re.compile(
    r"(?:(?:why (?:did|does) (?:this|it|my script|the script) (?:crash|fail)|"
    r"what (?:caused|is causing) (?:this|the) (?:crash|error|failure))[?.] (?:please )?(?:check|read|look at|inspect)|"
    r"(?:(?:can|could) you |please )?(?:diagnose|explain|debug|investigate) (?:the |this )?"
    r"(?:python )?(?:crash|error|failure|traceback) (?:using|in|from)) "
    + _LIST + r"[.?]?(?: (?:read only|don't (?:edit|change) anything)[.!]?)?", re.I)
_LOG_FIRST = re.compile(
    r"(?:(?:can|could) you |please )?(?:check|read|look at|inspect) (\w[\w.-]*\.(?:txt|log))"
    r"(?: and tell me |[.?] |, )(?:(?:why (?:did )?(?:it|this|my script|the script) "
    r"(?:crash(?:ed)?|fail(?:ed)?))|what (?:caused (?:this|the) (?:crash|error)|went wrong))[.?]?", re.I)
_FRAME = re.compile(r'  File "([^"\r\n]+)", line ([1-9]\d{0,6}), in (?:\w+|<\w+>)')
_HEADER = "Traceback (most recent call last):"
_REASONS = {
    "KeyError": ("A requested key was missing from a dictionary or other mapping", "Check which keys the caller supplies and validate required fields before lookup."),
    "IndexError": ("An index was outside the available sequence", "Check the sequence length and the index at the failing call."),
    "ZeroDivisionError": ("Python tried to divide a number by zero", "Check how the denominator is calculated and handle zero explicitly."),
    "AttributeError": ("An attribute lookup failed", "Check the object's actual type and whether it can be None."),
    "NameError": ("A name could not be resolved", "Check spelling, imports and the scope where the name is assigned."),
    "UnboundLocalError": ("A local variable was read before assignment", "Check branches where the assignment may be skipped."),
    "ModuleNotFoundError": ("Python could not find a module", "Check the import name and the environment used to start the script."),
    "FileNotFoundError": ("A filesystem path was missing", "Check the working directory and how the path is built."),
    "TypeError": ("An operation received an incompatible type or argument", "Check the argument types and the called function's signature."),
    "ValueError": ("An operation rejected a value", "Validate the input format and allowed range before this operation."),
}


def question(text):
    if not isinstance(text, str) or len(text) > 700:
        return
    query = " ".join(text.split())
    match = _QUERY.fullmatch(query) or _LOG_FIRST.fullmatch(query)
    if not match:
        return
    files = re.split(r", (?:and )?| and ", match[1], flags=re.I)
    if len(files) == 1 and files[0].lower().endswith(".py"):
        return
    task = CrashReport(files, "", [], "", [])
    if (len(set(map(str.casefold, files))) != len(files) or any(Path(f).is_reserved() for f in files)
            or sum(not f.lower().endswith(".py") for f in files) != 1):
        task.error = "Name one traceback log and one to three distinct Python files in the selected folder."
    return task


class CrashReport(ReadOnlyQuestion):
    review_label = "traceback diagnosis"
    proof = "Matched the traceback to the source lines and rechecked every file. XOD did not run the project."

    def bind(self, execute, workspace):
        self.workspace = Path(workspace).resolve() if workspace else None
        return super().bind(execute, workspace)

    log_digest = None
    discovery_notice = ""

    def can_delegate(self, team):
        return len(self.inputs) > 1

    def _allowed_path(self, root, path):
        # Reject links and Windows junctions before following any path component.
        if root != self.workspace or not re.fullmatch(r"(?:\w[\w.-]*/){0,8}\w[\w.-]*\.(?:py|txt|log)", path, re.I):
            return False
        current = root
        try:
            for part in path.split("/"):
                if Path(part).is_reserved() or part.endswith("."):
                    return False
                current = current / part
                info = current.lstat()
                if stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
                    return False
            return stat.S_ISREG(info.st_mode) and current.resolve(strict=True) == current
        except (OSError, ValueError, RuntimeError):
            return False

    def _returned_path(self, actual, path):
        return Path(actual) == self.workspace / path and self._allowed_path(self.workspace, path)

    def calls(self, step):
        # The conductor executes at most four tools per step, including rechecks.
        done = self.confirmed if self.body else self.sources
        return [call for path, call in zip(self.inputs, super().calls(step)) if path not in done][:4]

    def _relative(self, raw):
        # Purely lexical checks first. A remote or outside path must never be probed.
        path = Path(raw)
        if path.is_absolute():
            try:
                path = path.relative_to(self.workspace)
            except ValueError:
                raise ValueError("The trace refers to a file outside the selected folder.") from None
        name = path.as_posix()
        if not re.fullmatch(r"(?:\w[\w.-]*/){0,8}\w[\w.-]*\.py", name, re.I):
            raise ValueError("The trace contains an unsupported Python source path.")
        return name

    def summary(self, body):
        return body

    def evidence(self):
        if set(self.sources) != set(self.inputs) or any(
                "\ufffd" in s or "\x00" in s or len(s.encode()) > 60000 for s in self.sources.values()):
            raise ValueError("I need complete UTF-8 files up to 60,000 bytes each.")
        log, = [f for f in self.inputs if not f.lower().endswith(".py")]
        lines = self.sources[log].splitlines()
        if lines.count(_HEADER) != 1:
            raise ValueError(f"Give me one complete Python traceback in {log}.")
        sources = {name: self.sources[name].splitlines() for name in self.inputs if name != log}
        discover = not sources
        if self.log_digest and hashlib.sha256(self.sources[log].encode()).digest() != self.log_digest:
            raise ValueError("The traceback changed during source discovery. Please try again.")
        i = lines.index(_HEADER) + 1
        frames = []
        while i < len(lines) and (frame := _FRAME.fullmatch(lines[i])):
            name, number = self._relative(frame[1]), int(frame[2])
            if not discover and name not in sources:
                raise ValueError("The trace refers to a different source file. Name the files in this traceback.")
            if (i+1 >= len(lines) or not lines[i+1].startswith("    ") or not lines[i+1].strip()
                    or (not discover and (number > len(sources[name])
                        or lines[i+1].strip() != sources[name][number-1].strip()))):
                raise ValueError(f"The traceback doesn't match {name} at line {number}. Check the source version.")
            frames.append((name, number))
            i += 2
            if i < len(lines) and re.fullmatch(r" +[~^ ]+", lines[i]):
                i += 1
            if len(frames) > 32:
                raise ValueError("This traceback has more than 32 frames.")
        if not frames or (not discover and {name for name, _ in frames} != set(sources)) or i >= len(lines):
            raise ValueError("I couldn't match every named Python file to a complete traceback.")
        kind, _, detail = lines[i].partition(":")
        if kind not in _REASONS or any(line.strip() for line in lines[i+1:]):
            raise ValueError("I couldn't verify a single supported final Python exception.")
        reason, advice = _REASONS[kind]
        if kind == "KeyError" and re.fullmatch(r"'[A-Za-z_]\w{0,47}'", detail.strip()):
            reason = f"The lookup could not find key {detail.strip()}"
        return kind, reason, advice, frames, log, i+1

    async def prepare(self, goal, complete):
        if set(self.sources) != set(self.inputs):
            return  # Await the next sequential batch.
        try:
            kind, reason, advice, frames, log, line = self.evidence()
            if len(self.inputs) == 1:
                names = list(dict.fromkeys(name for name, _ in frames))
                if len(names) > 8 or len(set(map(str.casefold, names))) != len(names):
                    raise ValueError("Choose a traceback with up to eight unambiguous source files.")
                if not all(self._allowed_path(self.workspace, name) for name in names):
                    raise ValueError("A traceback source is missing or linked. Check the selected project folder.")
                self.log_digest = hashlib.sha256(self.sources[log].encode()).digest()
                self.discovery_notice = "Checking traceback sources in this project: " + ", ".join(names)
                self.inputs.extend(names)
                self.sources.clear()
                return
        except ValueError as exc:
            self.error = str(exc)
            return
        name, number = frames[-1]
        chain = " -> ".join(f"{f}:{n}" for f, n in frames)
        facts = (f"{log}:{line} reports {kind} at {name}:{number}.\n"
                 f"Call path (outermost first) — {chain}.")
        # No source text, filenames, private keys or traceback details sent to inference.
        prompt = ("Which built-in Python exception best matches this description?\n"
                  f"{_REASONS[kind][0]}.\n")
        choices = "Choose one of: " + ", ".join(sorted(_REASONS)) + ".\n"
        for hint in ("", choices):
            content = prompt + hint + "Reply with just the exception class name, with no explanation."
            try:
                review = await complete(messages=[{"role":"user", "content":content}], temperature=0,
                                        max_tokens=24, think=False, task="work_check")
                result = (review.get("content") or "").strip()
            except Exception:
                self.body = facts + "\nModel review was unavailable. Only the recorded failure is shown."
                return
            # A real alternative diagnosis stands. Only repair a generic or
            # nonexistent class name, never ask the model to change its mind.
            label = result.removesuffix(".").strip("\x60")
            if not hint and (label in {"BaseException", "Exception"} or (
                    re.fullmatch(r"[A-Z][a-zA-Z]{0,60}Error", label) and not hasattr(builtins, label))):
                continue
            break
        if not re.fullmatch(r"(?:\x60" + kind + r"\x60|" + kind + r")\.?", result):
            self.body = facts + "\nModel review disagreed. Only the recorded failure is shown."
            return
        self.body = f"{facts}\n{reason}. {advice}"
