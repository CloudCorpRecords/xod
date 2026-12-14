#!/usr/bin/env python3
"""Unit tests for app/agent/tool_args.py — run from the repo root."""
import json, sys
sys.path.insert(0, ".")
from app.agent.tool_args import (parse_tool_arguments,
                                 repair_arguments_string,
                                 sanitize_history_arguments)

fails = []

def check(name, cond, extra=""):
    print(("PASS " if cond else "FAIL ") + name + (" " + str(extra) if not cond else ""))
    if not cond:
        fails.append(name)

# 1. valid JSON passes through untouched
args, err = parse_tool_arguments('{"path": "a.txt", "content": "hi"}')
check("valid", err is None and args == {"path": "a.txt", "content": "hi"})

# 2. dict input passes through
args, err = parse_tool_arguments({"path": "a.txt"})
check("dict_input", err is None and args == {"path": "a.txt"})

# 3. empty string = no args
args, err = parse_tool_arguments("")
check("empty", err is None and args == {})

# 4. raw newline inside a string value (Ember file-content slip) is repaired
raw = '{"path": "notes.txt", "content": "line one\nline two"}'
args, err = parse_tool_arguments(raw)
check("raw_newline_repaired", err is None and args and
      args.get("content") == "line one\nline two", (args, err))

# 5. trailing comma repaired
args, err = parse_tool_arguments('{"path": "a.txt", "content": "x",}')
check("trailing_comma", err is None and args == {"path": "a.txt", "content": "x"}, (args, err))

# 6. truncated mid-string (stream cut) repaired by closure
raw = '{"path": "big.py", "content": "def f():\n    return 42'
args, err = parse_tool_arguments(raw)
check("truncated_string", err is None and args and
      args.get("content", "").startswith("def f():"), (args, err))

# 7. fenced JSON repaired
args, err = parse_tool_arguments('```json\n{"path": "a.txt"}\n```')
check("fenced", err is None and args == {"path": "a.txt"}, (args, err))

# 8. hopeless garbage -> error, NOT empty args, tool must not run
args, err = parse_tool_arguments('{"path": "a.txt", "content": "x" }}} {{{')
check("garbage_errors", args is None and err and "NOT run" in err, (args, err))
args, err = parse_tool_arguments('I will now call the tool with these arguments')
check("prose_errors", args is None and err is not None, (args, err))

# 8b. an unterminated string is a truncation: closing it is the right repair
args, err = parse_tool_arguments('{"path": "a.txt", "content": "unterminated and } weird {{{')
check("truncated_weird_content", err is None and args and
      args.get("content") == "unterminated and } weird {{{", (args, err))

# 9. non-object JSON -> error
args, err = parse_tool_arguments('[1, 2, 3]')
check("non_object_errors", args is None and err is not None, (args, err))

# 10. sanitize: malformed history arguments are repaired or neutralized,
#     valid ones untouched, and every arguments string parses afterwards
msgs = [
    {"role": "user", "content": "write the file"},
    {"role": "assistant", "content": "", "tool_calls": [
        {"id": "1", "type": "function", "function":
         {"name": "computer_write_file",
          "arguments": '{"path": "x.txt", "content": "a\nb"}'}},
        {"id": "2", "type": "function", "function":
         {"name": "computer_write_file",
          "arguments": '{"path": "y.txt", "content": "ok"}'}},
        {"id": "3", "type": "function", "function":
         {"name": "computer_run_command",
          "arguments": '{"command": "echo hi" }}}'}},
    ]},
    {"role": "tool", "tool_call_id": "1", "content": "{}"},
    {"role": "tool", "tool_call_id": "2", "content": "{}"},
    {"role": "tool", "tool_call_id": "3", "content": "{}"},
]
n = sanitize_history_arguments(msgs)
tcs = msgs[1]["tool_calls"]
allparse = True
for tc in tcs:
    try:
        json.loads(tc["function"]["arguments"])
    except Exception:
        allparse = False
check("sanitize_all_parse", allparse and n == 2, (n, [tc["function"]["arguments"] for tc in tcs]))
check("sanitize_repaired_content",
      json.loads(tcs[0]["function"]["arguments"]).get("content") == "a\nb")
check("sanitize_valid_untouched",
      tcs[1]["function"]["arguments"] == '{"path": "y.txt", "content": "ok"}')
check("sanitize_hopeless_neutralized",
      tcs[2]["function"]["arguments"] == "{}")

# 11. repair of the exact code2-13 shape: long python content with quotes
payload = {"path": "main.py",
           "content": "import csv\n\ndef total_amount(csv_text):\n    rows = list(csv.reader(csv_text.splitlines()))\n    return sum(float(r[1]) for r in rows[1:])\n"}
raw = json.dumps(payload)
raw_broken = raw.replace("\\n", "\n")  # newlines escaped->raw inside strings
args, err = parse_tool_arguments(raw_broken)
check("code213_shape", err is None and args == payload, (err,))

print("\n%d failures" % len(fails))
sys.exit(1 if fails else 0)
