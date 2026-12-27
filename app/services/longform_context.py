"""
Long-form context: holding long conversations and long documents without losing the thread
(docs/LONGFORM-CONTEXT-DESIGN.md, AGE-96).

Three pieces, all stdlib (the light core ships without numpy; semantic search over finished
work stays with services/recall.py):

  chunk store   ingest_text() / ingest_messages() split a long input (a pasted transcript, a
                file's text, a whole chat thread) into paragraph-aware chunks in longform.db,
                each with a stored token estimate. Re-ingesting a source replaces its chunks.
  recall        recall(query, budget) ranks chunks by keyword (FTS5 BM25, LIKE fallback) and
                assembles the best ones in document order inside a hard token budget: the
                result's tokens never exceed the budget, and chunks are skipped whole, never
                cut mid-thought.
  compaction    fit_budget() runs in the chat path after memory_layers.checkpointed(): when a
                history measures over budget, the full history is ingested first (so nothing
                becomes unrecoverable), the newest tail stays verbatim, and the middle becomes
                one checkpoint message from the existing summarizer seam, or a deterministic
                extractive digest if summarizing fails. Under budget it is the identity.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import math
import re
import sqlite3
import time
from typing import Any, Awaitable, Callable, Dict, List, Optional

from app.paths import DATA_DIR

logger = logging.getLogger("xod.longform")

DB = DATA_DIR / "longform.db"

CHUNK_CHARS = 1200          # target chunk size; paragraphs pack up to this
CHUNK_OVERLAP = 150         # chars shared between consecutive chunks
DEFAULT_HISTORY_BUDGET = 24000   # tokens of history the chat path will carry before compacting
TAIL_FRACTION = 0.55        # of the budget: the verbatim recent tail
DIGEST_FRACTION = 0.25      # of the budget: cap for the extractive fallback digest


def estimate_tokens(text: str) -> int:
    """The rough cut used across the codebase: ~4 chars per token."""
    return math.ceil(len(text) / 4) if text else 0


def _content_text(content: Any) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        # Never count base64 image_url bytes as text tokens or compact away attached images.
        parts = []
        for p in content:
            if isinstance(p, dict):
                if p.get("type") == "text":
                    parts.append(str(p.get("text") or ""))
                elif p.get("type") == "image_url":
                    parts.append("[attached image]")
                else:
                    parts.append(str(p.get("text") or p.get("type") or ""))
            else:
                parts.append(str(p))
        return "\n".join(x for x in parts if x)
    try:
        return json.dumps(content, ensure_ascii=False)
    except (TypeError, ValueError):
        return str(content)


def _conn() -> sqlite3.Connection:
    c = sqlite3.connect(str(DB), timeout=10, check_same_thread=False)
    c.row_factory = sqlite3.Row
    c.execute("""CREATE TABLE IF NOT EXISTS sources (
        id TEXT PRIMARY KEY, kind TEXT, title TEXT, session_id TEXT, created REAL, chars INTEGER)""")
    c.execute("""CREATE TABLE IF NOT EXISTS chunks (
        id TEXT PRIMARY KEY, source_id TEXT, seq INTEGER, text TEXT, tokens INTEGER)""")
    c.execute("CREATE INDEX IF NOT EXISTS chunks_source ON chunks(source_id, seq)")
    c.execute("CREATE VIRTUAL TABLE IF NOT EXISTS chunks_fts USING fts5(id UNINDEXED, text, tokenize='porter unicode61')")
    return c


# --------------------------------------------------------------------------------------------- chunking

def chunk_text(text: str) -> List[str]:
    """Paragraph-aware chunks of ~CHUNK_CHARS with CHUNK_OVERLAP shared between neighbours.
    A paragraph longer than the target is hard-split; short paragraphs pack together."""
    paras = [p for p in re.split(r"\n\s*\n", text or "") if p.strip()]
    pieces: List[str] = []
    for p in paras:
        if len(p) <= CHUNK_CHARS:
            pieces.append(p)
        else:
            for i in range(0, len(p), CHUNK_CHARS):
                pieces.append(p[i:i + CHUNK_CHARS])
    chunks: List[str] = []
    cur = ""
    for piece in pieces:
        if cur and len(cur) + len(piece) + 2 > CHUNK_CHARS:
            chunks.append(cur)
            cur = cur[-CHUNK_OVERLAP:] + "\n\n" + piece if CHUNK_OVERLAP else piece
        else:
            cur = cur + "\n\n" + piece if cur else piece
    if cur.strip():
        chunks.append(cur)
    return chunks


# --------------------------------------------------------------------------------------------- ingest

def ingest_text(text: str, kind: str = "document", title: str = "",
                session_id: Optional[str] = None, source_id: Optional[str] = None) -> Dict[str, Any]:
    """Chunks a long input into the store. Same source_id re-ingested replaces its chunks,
    so a growing chat thread or a revised document never duplicates."""
    text = text or ""
    if source_id is None:
        digest = hashlib.sha256(f"{kind}\x00{session_id or ''}\x00{text}".encode()).hexdigest()[:16]
        source_id = f"lf-{digest}"
    chunks = chunk_text(text)
    with _conn() as c:
        c.execute("DELETE FROM chunks_fts WHERE id IN (SELECT id FROM chunks WHERE source_id = ?)", (source_id,))
        c.execute("DELETE FROM chunks WHERE source_id = ?", (source_id,))
        c.execute("INSERT OR REPLACE INTO sources (id, kind, title, session_id, created, chars) VALUES (?,?,?,?,?,?)",
                  (source_id, kind, title, session_id, time.time(), len(text)))
        for seq, chunk in enumerate(chunks):
            cid = f"{source_id}:{seq}"
            c.execute("INSERT OR REPLACE INTO chunks (id, source_id, seq, text, tokens) VALUES (?,?,?,?,?)",
                      (cid, source_id, seq, chunk, estimate_tokens(chunk)))
            c.execute("INSERT OR REPLACE INTO chunks_fts (id, text) VALUES (?,?)", (cid, chunk))
    return {"source_id": source_id, "kind": kind, "chunks": len(chunks),
            "chars": len(text), "tokens": sum(estimate_tokens(ch) for ch in chunks)}


def render_messages(messages: List[Dict[str, Any]]) -> str:
    return "\n\n".join(f"{m.get('role', 'user')}: {_content_text(m.get('content'))}" for m in messages)


def ingest_messages(session_id: str, messages: List[Dict[str, Any]]) -> Dict[str, Any]:
    """Stores a whole chat history under chat-<session_id>, replacing the previous copy."""
    return ingest_text(render_messages(messages), kind="chat", title=f"chat {session_id}",
                       session_id=session_id, source_id=f"chat-{session_id}")


def forget_chat(session_id):
    """Remove the chat copy and search index without touching uploaded documents."""
    if not DB.exists():
        return
    source = f"chat-{session_id}"
    with _conn() as c:
        c.execute("DELETE FROM chunks_fts WHERE id IN (SELECT id FROM chunks WHERE source_id=?)", (source,))
        c.execute("DELETE FROM chunks WHERE source_id=?", (source,))
        c.execute("DELETE FROM sources WHERE id=?", (source,))


def status() -> Dict[str, Any]:
    with _conn() as c:
        sources = c.execute("SELECT COUNT(*) AS n FROM sources").fetchone()["n"]
        chunks = c.execute("SELECT COUNT(*) AS n FROM chunks").fetchone()["n"]
        tokens = c.execute("SELECT COALESCE(SUM(tokens), 0) AS t FROM chunks").fetchone()["t"]
    return {"sources": sources, "chunks": chunks, "tokens": tokens}


# --------------------------------------------------------------------------------------------- recall

def _terms(query: str) -> List[str]:
    return [t for t in re.findall(r"[a-z0-9]+", (query or "").lower()) if len(t) > 1]


def _ranked(query: str, session_id: Optional[str], limit: int) -> List[sqlite3.Row]:
    """Chunks ranked for the query: FTS5 BM25 first; a LIKE scan (newest first) when FTS has
    nothing, the query has no usable terms, or FTS itself errors."""
    scope = "AND s.session_id = ?" if session_id else ""
    params: List[Any] = []
    with _conn() as c:
        terms = _terms(query)
        if terms:
            match = " OR ".join(f'"{t}"' for t in terms[:12])
            try:
                rows = c.execute(
                    f"""SELECT ch.id, ch.source_id, ch.seq, ch.text, ch.tokens, s.title, s.kind
                        FROM chunks_fts f JOIN chunks ch ON ch.id = f.id JOIN sources s ON s.id = ch.source_id
                        WHERE chunks_fts MATCH ? {scope}
                        ORDER BY bm25(chunks_fts) LIMIT ?""",
                    [match] + ([session_id] if session_id else []) + [limit]).fetchall()
                if rows:
                    return rows
            except sqlite3.Error as e:
                logger.debug(f"fts recall fell back to scan: {e}")
        like = " OR ".join("ch.text LIKE ?" for _ in terms[:6]) or "1 = 1"
        args: List[Any] = [f"%{t}%" for t in terms[:6]]
        rows = c.execute(
            f"""SELECT ch.id, ch.source_id, ch.seq, ch.text, ch.tokens, s.title, s.kind
                FROM chunks ch JOIN sources s ON s.id = ch.source_id
                WHERE ({like}) {scope}
                ORDER BY s.created DESC, ch.seq LIMIT ?""",
            args + ([session_id] if session_id else []) + [limit]).fetchall()
        return rows


def recall(query: str, budget_tokens: int, session_id: Optional[str] = None,
           limit: int = 40) -> Dict[str, Any]:
    """Assembles the chunks that best match the query inside a hard token budget.
    Chosen chunks come back in document order; tokens_used never exceeds budget_tokens."""
    ranked = _ranked(query, session_id, limit)
    chosen: List[sqlite3.Row] = []
    used = 0
    for row in ranked:
        cost = int(row["tokens"]) + 12   # per-chunk header allowance
        if used + cost <= budget_tokens:
            chosen.append(row)
            used += cost
    chosen.sort(key=lambda r: (r["source_id"], r["seq"]))
    parts = [f"[{r['title'] or r['kind']} · part {r['seq'] + 1}]\n{r['text']}" for r in chosen]
    return {"text": "\n\n".join(parts), "chunks": len(chosen), "tokens_used": used,
            "budget_tokens": budget_tokens,
            "sources": sorted({r["source_id"] for r in chosen})}


# --------------------------------------------------------------------------------------------- compaction

async def _default_summarizer(older: List[Dict[str, Any]], prior: str) -> str:
    from app.services import memory_layers
    return await memory_layers.summarizer(older, prior)


# Injectable for tests, same seam style as memory_layers.summarizer.
summarizer: Callable[[List[Dict[str, Any]], str], Awaitable[str]] = _default_summarizer


def _cost(message):
    text = _content_text(message.get("content"))
    calls = message.get("tool_calls")
    if calls:
        text += json.dumps(calls, ensure_ascii=False)
    return 6 + math.ceil(len(text.encode("utf-8")) / 4)


def _anchors(messages, cap):
    """Keep short user constraints even if the rolling summary overlooked them."""
    lines = []
    for m in messages:
        if m.get("role") != "user" or not isinstance(m.get("content"), str):
            continue
        for line in m["content"].splitlines():
            line = line.strip()
            if 0 < len(line) <= 320 and re.search(
                    r"\b(?:never|do not|don['’]t|must|only|without|avoid|instead|limit|at most|"
                    r"stop before|ask before|no more than|leave .{0,30}open)\b", line, re.I):
                lines.append(line)
    kept = []
    for line in reversed(lines):
        if line not in kept and len(line) + 1 <= cap:
            kept.append(line)
            cap -= len(line) + 1
    return "\n".join(reversed(kept))


async def prepare_chat(session_id, messages, budget_tokens=None):
    """Keep the original thread available across both stages of compaction."""
    from app.services import memory_layers
    if budget_tokens is None:
        try:
            budget_tokens = history_budget()
        except Exception:
            logger.warning("Using fallback history budget", exc_info=True)
            budget_tokens = 2048
    if not messages:
        return messages
    head = 0
    while head < len(messages) and messages[head].get("role") == "system":
        head += 1
    turns = messages[head:]
    compact = messages
    if session_id and len(turns) > memory_layers.CHECKPOINT_AFTER:
        try:
            checked = await memory_layers.checkpointed(session_id, turns)
            if checked is not turns:
                compact = messages[:head] + checked
        except Exception:
            logger.warning("Checkpoint unavailable, using full thread for fitting", exc_info=True)
    if compact is messages and sum(map(_cost, messages)) <= budget_tokens:
        return messages
    stored = False
    if session_id:
        try:
            await asyncio.to_thread(ingest_messages, session_id, messages)
            stored = True
        except Exception:
            logger.warning("Could not archive original thread", exc_info=True)
    if compact is not messages:
        replaced = len(turns) - (len(checked) - 2)
        anchors = _anchors(turns[:replaced], min(1200, budget_tokens // 2))
        if anchors:
            checkpoint = compact[head]
            compact[head] = dict(checkpoint, content=checkpoint["content"] + "\nEarlier user constraints:\n" + anchors)
    return await fit_budget(session_id, compact, budget_tokens, archived=stored)


def _digest(middle: List[Dict[str, Any]], budget_tokens: int) -> str:
    """Deterministic extractive fallback: the head of each middle message, capped."""
    cap = max(200, int(budget_tokens * DIGEST_FRACTION) * 4)
    lines: List[str] = []
    total = 0
    for m in middle:
        line = f"{m.get('role', 'user')}: {_content_text(m.get('content'))[:240]}"
        if total + len(line) > cap:
            break
        lines.append(line)
        total += len(line)
    return "\n".join(lines)


def history_budget():
    """Recompute on every turn so a model swap cannot reuse a larger context."""
    from app.services import long_execution
    from app.services.llm import LOCAL_PROVIDERS
    info = long_execution.endpoint()
    cfg = long_execution.load()
    if cfg.get("enabled") and long_execution.matches(cfg, info):
        available = cfg["context_tokens"] - cfg["output_tokens"] - cfg["safety_tokens"]
        return min(DEFAULT_HISTORY_BUDGET, max(256, available // 2))
    if info.get("context_length") or info.get("provider") in LOCAL_PROVIDERS:
        return min(DEFAULT_HISTORY_BUDGET, max(256, int(info.get("context_length") or 8192) // 2))
    return DEFAULT_HISTORY_BUDGET


async def fit_budget(session_id: Optional[str], messages: List[Dict[str, Any]],
                     budget_tokens: int = DEFAULT_HISTORY_BUDGET, *,
                     archived: Optional[bool] = None) -> List[Dict[str, Any]]:
    """Fits a chat history to a token budget without hard truncation. Under budget: unchanged.
    Over budget: the full history is ingested into the chunk store first, leading system
    messages and the newest tail (TAIL_FRACTION of the budget) stay verbatim, and the middle
    becomes one checkpoint message (summarizer seam; extractive digest if that fails)."""
    total = sum(map(_cost, messages))
    if total <= budget_tokens or not messages:
        return messages
    if session_id and archived is None:
        try:
            await asyncio.to_thread(ingest_messages, session_id, messages)
            archived = True
        except Exception as e:
            logger.debug(f"longform ingest before compaction: {e}")
    head: List[Dict[str, Any]] = []
    i = 0
    while i < len(messages) and messages[i].get("role") == "system":
        head.append(messages[i])
        i += 1
    rest = messages[i:]
    tail: List[Dict[str, Any]] = []
    tail_tokens = 0
    tail_cap = min(int(budget_tokens * TAIL_FRACTION), budget_tokens - sum(map(_cost, head)) - 70)
    for m in reversed(rest):
        cost = _cost(m)
        if tail and tail_tokens + cost > tail_cap:
            break
        tail.append(m)
        tail_tokens += cost
    tail.reverse()
    # A tool result without its assistant call is invalid for several providers.
    # Move partial groups into the digest rather than sending an orphan result.
    while len(tail) > 1 and tail[0].get("role") in ("tool", "function"):
        tail.pop(0)
    middle = rest[:len(rest) - len(tail)]
    if not middle:
        return messages
    # Instant extractive digest (0 ms): never stall a live user turn 15-30s waiting on a
    # synchronous LLM summarization call before the first token can even start.
    summary = _digest(middle, budget_tokens)
    if summarizer is not _default_summarizer:
        try:
            custom = await asyncio.wait_for(summarizer(middle, ""), timeout=1.0)
            if isinstance(custom, str) and custom.strip():
                summary = custom.strip()[:int(budget_tokens * DIGEST_FRACTION) * 4]
        except Exception:
            logger.debug("Using extractive context digest", exc_info=True)
    available = budget_tokens - sum(map(_cost, head + tail))
    notice = ("Earlier conversation compacted to fit. Original text available in long-form context."
              if archived else "Earlier conversation compacted to fit. Some details are unavailable.")
    note = {"role": "user", "content": notice + "\n"}
    ack = {"role": "assistant", "content": "Continuing from that summary."}
    room = available - _cost(note) - _cost(ack)
    if room <= 0:
        return head + tail
    anchors = _anchors(middle, min(room * 2, 1200))
    body = ("Earlier user constraints:\n" + anchors + "\n" if anchors else "") + summary
    note["content"] += body.encode("utf-8")[:room * 4].decode("utf-8", "ignore")
    return head + [note, ack] + tail
