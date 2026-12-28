#!/usr/bin/env python3
"""Route test: the apps operator must not claim filesystem/web jobs whose
text happens to contain app words ("notes.txt", "inbox/").

Regression for the 2026-12-14 Ember CU battery: file-01 (create notes.txt)
and file-02 (rename files in .../inbox/) were claimed by operator.route
because DOMAINS matches "notes" and "inbox" inside paths; the operator has
no filesystem tools, so both died with "I can't ... with the tools
available here". An absolute path or a URL in the request now bails out of
operator.route so the computer worker / browser lanes own the job.

Run from the repo root: python3 tests/test_operator_filesystem_route.py
(app.services.llm is stubbed; tools_for is monkeypatched.)
"""
import sys, types

sys.path.insert(0, ".")
fake_llm = types.ModuleType("app.services.llm")
fake_llm.llm_service = object()
sys.modules.setdefault("app.services", types.ModuleType("app.services"))
sys.modules["app.services.llm"] = fake_llm

from app.agent import operator

operator.tools_for = lambda q: [{"function": {"name": "mcp__mac__notes_create"}}]

fails = []

def check(name, cond):
    print(("PASS " if cond else "FAIL ") + name)
    if not cond:
        fails.append(name)

# Filesystem jobs wearing app words: operator must NOT claim them.
check("notes_txt_create_not_claimed", operator.route(
    "Create a file at /Users/alex/workspace/xod-ember-integration/"
    "cu-sandbox/notes.txt with exactly these three lines: Shopping list") is None)
check("inbox_rename_not_claimed", operator.route(
    "In the folder /Users/alex/workspace/xod-ember-integration/"
    "cu-sandbox/inbox there are three files. Rename report-draft.txt to "
    "report-final.txt") is None)
check("url_inbox_not_claimed", operator.route(
    "Open my webmail inbox at http://127.0.0.1:8931/inbox in the browser") is None)
check("windows_path_not_claimed", operator.route(
    "edit C:\\Users\\Example\\docs\\plan.txt and rename it") is None)

# Genuine apps jobs: still claimed.
check("reminder_claimed", operator.route("check off milk on my reminders") is not None)
check("calendar_claimed", operator.route("move my dentist appointment to Friday") is not None)
check("note_claimed", operator.route("add a note about the meeting tomorrow") is not None)
check("mail_question_claimed", operator.route("what emails do I have unread") is not None)

print("\n%d failures" % len(fails))
sys.exit(1 if fails else 0)
