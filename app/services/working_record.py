"""
The working record: Xod's own continuity files, kept in the data folder.

Tree's discipline, ported (2026-12-08): what survives between sessions is
a written record, and a session starts by re-reading that record and
reconstructing state from it, never by trusting that it remembers.

Three files, all plain Markdown the user can open and read:

  journal/YYYY-MM-DD.md   the daily log. Entries are appended as work
                          happens. Rough notes (half-formed plans, open
                          questions) are appended here too, as-is, under
                          their own heading: a bad note reconstructs
                          better than a confident summary.
  MEMORY.md               the curated long-term file. Small on purpose:
                          distilled facts and decisions that stay true
                          across days. Written by curate_memory only.
  RULES.md                standing rules. When the user corrects the
                          same behavior a second time, the correction
                          graduates into a rule here, and every later
                          session reads it before it works.

Summaries anywhere in this record are pointers back to source records,
not the truth. The brief this module builds for session start says so,
out loud, every time.

Nothing here replaces the SQLite memory vault (services/memory_service):
the vault is for recall by meaning; the working record is for
reconstruction in order.
"""
import threading
from datetime import date, timedelta
from pathlib import Path
from typing import Optional

from app.paths import DATA_DIR

_LOCK = threading.Lock()

JOURNAL_DIR = DATA_DIR / "journal"
MEMORY_PATH = DATA_DIR / "MEMORY.md"
RULES_PATH = DATA_DIR / "RULES.md"

_MEMORY_HEADER = """# Xod's curated memory

Distilled facts and decisions that stay true across days. Kept small on
purpose. Everything here is a pointer: the daily journal and the source
records are the truth; if this file and a source disagree, the source
wins and this file gets fixed.
"""

_RULES_HEADER = """# Xod's standing rules

Rules the user has settled by correcting the same behavior twice. They
bind every session until the user changes them. New rules are appended
at the bottom with their date.
"""

_BRIEF_NOTICE = (
    "This is your working record, re-read at session start. Reconstruct "
    "state from it; do not treat it as recall you already have. Its "
    "summaries are pointers back to source records, not the truth: when "
    "a claim here matters, read the source before you rely on it."
)


def _today() -> date:
    return date.today()


def journal_path(day: Optional[date] = None) -> Path:
    return JOURNAL_DIR / f"{(day or _today()).isoformat()}.md"


def _ensure_files() -> None:
    JOURNAL_DIR.mkdir(parents=True, exist_ok=True)
    if not MEMORY_PATH.exists():
        MEMORY_PATH.write_text(_MEMORY_HEADER, encoding="utf-8")
    if not RULES_PATH.exists():
        RULES_PATH.write_text(_RULES_HEADER, encoding="utf-8")
    path = journal_path()
    if not path.exists():
        path.write_text(f"# Journal {_today().isoformat()}\n", encoding="utf-8")


def _append(path: Path, text: str) -> None:
    with open(path, "a", encoding="utf-8") as f:
        f.write(text)


def append_journal(text: str, kind: str = "entry") -> Path:
    """Append to today's journal. kind is "entry" or "rough".

    A rough note is a half-formed plan written down as-is, rough edges
    and open questions included, instead of being dropped or tidied
    into a confident summary.
    """
    text = (text or "").strip()
    if not text:
        raise ValueError("journal text is empty")
    with _LOCK:
        _ensure_files()
        path = journal_path()
        if kind == "rough":
            _append(path, f"\n## Rough note (unfinished)\n\n{text}\n")
        else:
            _append(path, f"\n{text}\n")
        return path


def append_curated(text: str) -> Path:
    """Append one distilled fact or decision to the curated file."""
    text = (text or "").strip()
    if not text:
        raise ValueError("curated text is empty")
    with _LOCK:
        _ensure_files()
        _append(MEMORY_PATH, f"\n- ({_today().isoformat()}) {text}\n")
        return MEMORY_PATH


def add_rule(text: str) -> Path:
    """Record a standing rule. Exact duplicates are not written twice."""
    text = " ".join((text or "").split())
    if not text:
        raise ValueError("rule text is empty")
    with _LOCK:
        _ensure_files()
        existing = RULES_PATH.read_text(encoding="utf-8")
        for line in existing.splitlines():
            body = line.split(") ", 1)[-1].strip() if ") " in line else line.strip()
            if body.rstrip(".").lower() == text.rstrip(".").lower():
                return RULES_PATH
        _append(RULES_PATH, f"\n- ({_today().isoformat()}) {text}\n")
        return RULES_PATH


def _tail(path: Path, max_chars: int) -> str:
    if not path.exists():
        return ""
    text = path.read_text(encoding="utf-8")
    if len(text) <= max_chars:
        return text.strip()
    return "[... earlier part omitted; open the file for the full record ...]\n" + text[-max_chars:].strip()


def read_brief(max_chars: int = 6000) -> str:
    """The session-start brief: rules, curated memory, recent journal.

    Bounded so it fits a small local context window. Standing rules are
    never truncated from the front: they bind first.
    """
    with _LOCK:
        _ensure_files()
        rules = _tail(RULES_PATH, 1800)
        memory = _tail(MEMORY_PATH, 1800)
        today_text = _tail(journal_path(), 1400)
        yesterday_text = _tail(journal_path(_today() - timedelta(days=1)), 800)
    parts = ["## WORKING RECORD (RE-READ AT SESSION START)", _BRIEF_NOTICE]
    if rules:
        parts.append("### Standing rules\n" + rules)
    if memory:
        parts.append("### Curated memory\n" + memory)
    if yesterday_text:
        parts.append("### Yesterday's journal (tail)\n" + yesterday_text)
    if today_text:
        parts.append("### Today's journal so far\n" + today_text)
    brief = "\n\n".join(parts)
    if len(brief) > max_chars:
        brief = brief[:max_chars] + "\n[... brief truncated; call working_brief or open the files for the rest ...]"
    return brief


def stats() -> dict:
    with _LOCK:
        _ensure_files()
        days = sorted(p.name for p in JOURNAL_DIR.glob("*.md"))
        return {
            "journal_dir": str(JOURNAL_DIR),
            "journal_days": days,
            "memory_path": str(MEMORY_PATH),
            "rules_path": str(RULES_PATH),
            "memory_chars": len(MEMORY_PATH.read_text(encoding="utf-8")),
            "rules_chars": len(RULES_PATH.read_text(encoding="utf-8")),
        }
