"""Ground Python runtime errors in the specific files named by the user."""
import builtins
from pathlib import Path
import re

from app.agent.reconciliation import ReadOnlyQuestion

_NAME = r"[\w][\w.-]*\.(?:py|log|txt)"
_LIST = rf"({_NAME}(?:(?:, (?:and )?| and ){_NAME}){{1,3}})"
_QUERY = re.compile(
    r"(?:(?:why (?:did|does) (?:this|it|my script|the script) (?:crash|fail)|"
    r"what (?:caused|is causing) (?:this|the) (?:crash|error|failure))[?.] (?:please )?(?:check|read|look at|inspect)|"
    r"(?:(?:can|could) you |please )?(?:diagnose|explain|debug|investigate) (?:the |this )?"
    r"(?:python )?(?:crash|error|failure|traceback) (?:using|in|from)) "
    + _LIST + r"[.?]?(?: (?:read only|don't (?:edit|change) anything)[.!]?)?", re.I)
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
    match = _QUERY.fullmatch(" ".join(text.split()))
    if not match:
        return
    files = re.split(r", (?:and )?| and ", match[1], flags=re.I)
    task = CrashReport(files, "", [], "", [])
    if (len(set(map(str.casefold, files))) != len(files) or any(Path(f).is_reserved() for f in files)
            or sum(not f.lower().endswith(".py") for f in files) != 1):
        task.error = "Name one traceback log and one to three distinct Python files in the selected folder."
    return task


class CrashReport(ReadOnlyQuestion):
    review_label = "traceback diagnosis"
    proof = "Matched traceback source lines and rechecked all named files. No code was run."

    def bind(self, execute, workspace):
        self.workspace = Path(workspace).resolve() if workspace else None
        return super().bind(execute, workspace)

    def can_delegate(self, team):
        return True  # The grammar above only accepts plain filenames for local readers.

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
        i = lines.index(_HEADER) + 1
        frames = []
        while i < len(lines) and (frame := _FRAME.fullmatch(lines[i])):
            path, number = Path(frame[1]), int(frame[2])
            name = path.name
            if name not in sources or path not in (Path(name), self.workspace / name):
                raise ValueError("The trace refers to a different source file. Name the files in this traceback.")
            if (number > len(sources[name]) or i+1 >= len(lines) or not lines[i+1].startswith("    ")
                    or not lines[i+1].strip() or lines[i+1].strip() != sources[name][number-1].strip()):
                raise ValueError(f"The traceback doesn't match {name} at line {number}. Check the source version.")
            frames.append((name, number))
            i += 2
            if i < len(lines) and re.fullmatch(r" +[~^ ]+", lines[i]):
                i += 1
            if len(frames) > 32:
                raise ValueError("This traceback has more than 32 frames.")
        if not frames or {name for name, _ in frames} != set(sources) or i >= len(lines):
            raise ValueError("I couldn't match every named Python file to a complete traceback.")
        kind, _, detail = lines[i].partition(":")
        if kind not in _REASONS or any(line.strip() for line in lines[i+1:]):
            raise ValueError("I couldn't verify a single supported final Python exception.")
        reason, advice = _REASONS[kind]
        if kind == "KeyError" and re.fullmatch(r"'[A-Za-z_]\w{0,47}'", detail.strip()):
            reason = f"The lookup could not find key {detail.strip()}"
        return kind, reason, advice, frames, log, i+1

    async def prepare(self, goal, complete):
        try:
            kind, reason, advice, frames, log, line = self.evidence()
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
