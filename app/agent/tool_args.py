"""Tool-call argument integrity (fix/cu-toolcall-argument-integrity).

Why this exists: Ember (and other models) sometimes emit tool_call `arguments`
that are not valid JSON — long file-content payloads get truncated, contain raw
newlines inside strings, unescaped quotes, or trailing commas. Two failure
modes followed in the old code:

1. The malformed arguments string was stored in the conversation history and
   re-sent verbatim on the next request; strict OpenAI-compatible servers
   (Meta Model API) reject the WHOLE request with HTTP 400
   "`arguments` must be valid JSON", killing the run mid-task
   (observed repeatedly on Ember, e.g. battery task code2-13).
2. At execution time the agent loops did `json.loads(raw)` and on ValueError
   silently substituted `args = {}`, then RAN the tool with empty arguments —
   computer_write_file wrote an empty file, and the model was never told its
   arguments were malformed, so it could not correct itself.

This module is the one place that parses tool arguments now:

- `repair_arguments_string(raw)`: conservative repairs, in order — strip a
  wrapping code fence, escape raw control characters inside string literals,
  drop trailing commas, close a truncated string/bracket stack. Returns the
  repaired string only if it parses to a JSON object; otherwise None.
- `parse_tool_arguments(raw)`: returns (args_dict, None) on success (repair
  included), or (None, model_facing_error) when unrepairable. Callers must NOT
  execute the tool on error; they return the error as the tool result so the
  model can re-issue the call with well-formed JSON.
- `sanitize_history_arguments(messages)`: in-place repair of assistant
  tool_calls inside a message list about to be sent to a model API. Anything
  unrepairable becomes "{}" — a past call's arguments are context, not an
  instruction, and one bad string must never poison every later request.
"""

import json
from typing import Any, Dict, List, Optional, Tuple


def _loads_object(s: str) -> Optional[Dict[str, Any]]:
    try:
        obj = json.loads(s)
    except Exception:
        return None
    return obj if isinstance(obj, dict) else None


def _strip_fence(s: str) -> str:
    t = s.strip()
    if t.startswith("```"):
        lines = t.splitlines()
        if lines and lines[0].startswith("```"):
            lines = lines[1:]
        if lines and lines[-1].strip() == "```":
            lines = lines[:-1]
        return "\n".join(lines).strip()
    return s


def _escape_raw_controls(s: str) -> str:
    """Escape literal newline/tab/CR characters that appear INSIDE JSON string
    literals (a common model slip when writing file content)."""
    out = []
    in_str = False
    esc = False
    for ch in s:
        if in_str:
            if esc:
                out.append(ch)
                esc = False
            elif ch == "\\":
                out.append(ch)
                esc = True
            elif ch == '"':
                out.append(ch)
                in_str = False
            elif ch == "\n":
                out.append("\\n")
            elif ch == "\r":
                out.append("\\r")
            elif ch == "\t":
                out.append("\\t")
            elif ord(ch) < 0x20:
                out.append("\\u%04x" % ord(ch))
            else:
                out.append(ch)
        else:
            out.append(ch)
            if ch == '"':
                in_str = True
    return "".join(out)


def _strip_trailing_commas(s: str) -> str:
    out = []
    in_str = False
    esc = False
    i = 0
    n = len(s)
    while i < n:
        ch = s[i]
        if in_str:
            out.append(ch)
            if esc:
                esc = False
            elif ch == "\\":
                esc = True
            elif ch == '"':
                in_str = False
            i += 1
            continue
        if ch == '"':
            in_str = True
            out.append(ch)
            i += 1
            continue
        if ch == ",":
            j = i + 1
            while j < n and s[j] in " \t\r\n":
                j += 1
            if j < n and s[j] in "}]":
                i += 1  # drop the comma
                continue
        out.append(ch)
        i += 1
    return "".join(out)


def _close_truncated(s: str) -> Optional[str]:
    """If s is a truncated JSON object/array (stream cut off mid-string or
    mid-structure), close the open string and the bracket stack. Returns None
    when the text is not a plausible truncated prefix."""
    stack = []
    in_str = False
    esc = False
    for ch in s:
        if in_str:
            if esc:
                esc = False
            elif ch == "\\":
                esc = True
            elif ch == '"':
                in_str = False
            continue
        if ch == '"':
            in_str = True
        elif ch in "{[":
            stack.append(ch)
        elif ch in "}]":
            if not stack:
                return None
            opener = stack.pop()
            if (opener == "{") != (ch == "}"):
                return None
    if not stack and not in_str:
        return None  # balanced already; truncation is not the problem
    out = s
    if esc:
        out += "\\"
    if in_str:
        out += '"'
    # A dangling key with no value ("{\"a\":") or a trailing comma cannot be
    # closed into a valid object reliably; only close when the tail is a
    # complete value, a closed string, or a nested opener.
    tail = out.rstrip()
    if tail.endswith(":") or tail.endswith(","):
        return None
    for opener in reversed(stack):
        out += "}" if opener == "{" else "]"
    return out


def repair_arguments_string(raw: str) -> Optional[str]:
    """Return a repaired arguments string that parses to a JSON object, or
    None when the damage is beyond conservative repair."""
    if not isinstance(raw, str):
        return None
    s = raw.strip()
    if not s:
        return None
    if _loads_object(s) is not None:
        return s
    candidates = []
    step = _strip_fence(s)
    candidates.append(step)
    step2 = _escape_raw_controls(step)
    candidates.append(step2)
    candidates.append(_strip_trailing_commas(step2))
    closed = _close_truncated(_strip_trailing_commas(step2))
    if closed:
        candidates.append(closed)
    for cand in candidates:
        if cand and _loads_object(cand) is not None:
            return cand
    return None


def parse_tool_arguments(raw: Any) -> Tuple[Optional[Dict[str, Any]], Optional[str]]:
    """Parse one tool call's arguments.

    Returns (args, None) on success — including after repair — or
    (None, error) where error is written for the MODEL: it is returned as the
    tool result so the model can re-issue the call correctly.
    """
    if raw is None:
        return {}, None
    if isinstance(raw, dict):
        return raw, None
    if not isinstance(raw, str):
        return None, ("Your tool call arguments were not valid JSON (they were "
                      "not an object). Re-issue the call with a single JSON "
                      "object as the arguments.")
    s = raw.strip()
    if not s:
        return {}, None
    obj = _loads_object(s)
    if obj is not None:
        return obj, None
    fixed = repair_arguments_string(s)
    if fixed is not None:
        return _loads_object(fixed), None
    return None, ("Your tool call arguments were not valid JSON and could not "
                  "be repaired (first 120 chars: %r). The tool was NOT run. "
                  "Re-issue the call with well-formed JSON arguments: escape "
                  "quotes and newlines inside string values, and keep the "
                  "payload complete." % s[:120])


def sanitize_history_arguments(messages: List[Dict[str, Any]]) -> int:
    """Repair assistant tool_call arguments in a message list about to be
    sent to a model API. Returns how many argument strings were changed.
    Unrepairable strings become "{}" so one malformed call can never make
    every later request fail with a 400."""
    changed = 0
    for m in messages:
        if not isinstance(m, dict) or m.get("role") != "assistant":
            continue
        tcs = m.get("tool_calls")
        if not isinstance(tcs, list):
            continue
        for tc in tcs:
            if not isinstance(tc, dict):
                continue
            fn = tc.get("function")
            if not isinstance(fn, dict):
                continue
            raw = fn.get("arguments")
            if raw is None:
                fn["arguments"] = "{}"
                changed += 1
                continue
            if isinstance(raw, dict):
                fn["arguments"] = json.dumps(raw)
                changed += 1
                continue
            if not isinstance(raw, str):
                fn["arguments"] = "{}"
                changed += 1
                continue
            if _loads_object(raw) is not None:
                continue
            fixed = repair_arguments_string(raw)
            fn["arguments"] = fixed if fixed is not None else "{}"
            changed += 1
    return changed
