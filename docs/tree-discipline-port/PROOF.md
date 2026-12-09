# Tree discipline port: verification and live proof

Run 2026-12-08 against the canonical tree (base commit d6be4f2,
v1.1.88) on the M1. Read this file plainly: the machinery verifies; the
live behavioral proof on the local model did not. Both halves are
recorded.

## Deterministic verification (passed)

- `tests/smoke/run_working_record_test.py` (new): 10 of 10 passed.
  Covers file creation in the data folder, journal entries, rough notes
  written as-is, curated memory, standing rules with dedupe, the
  session-start brief (rules, memory, journal, and the
  summaries-are-pointers notice), the WORKING DISCIPLINE section in
  every persona prompt, and all four new tools executing through
  `execute_tool`.
- Existing smoke, re-run after the change: `run_capability_manifest_test.py`
  27 of 27, `run_underkeel_provider_test.py` 56 of 56,
  `run_brain_coherence_test.py` 45 of 45.

## Live proof setup

A source-tree Xod server was run with a throwaway data folder
(`XOD_DATA_DIR=/tmp/xod-proof-20261208`) on port 8123, adopting the
production Underkeel on port 11435 (phi4:mini) exactly as the desktop
app does. Two setup facts worth knowing:

- A fresh profile defaults `allow_local_inference` to 0, which makes
  discovery report "Underkeel isn't running" even while the engine
  answers on 11435. The proof profile had it set to 1, the same state
  as a user who has enabled local inference. Nothing in the port
  depends on this; it is a first-run property of Xod itself.
- The terminal CLI parked indefinitely against the scratch server, so
  sessions were driven over the server's own `POST /api/chat` stream.

## Session 1: do the task, journal it, leave a rough note

First attempt (one long instruction covering the file write, the
journal entry, and the rough note): the agent wrote the file, then
looped on `xod_self_check` four times and its final synthesis
degenerated into incoherent text, closing with a work-state footer
listing all three items as not finished. It never called
`journal_write`. Recorded as a failure of the live model on a long
multi-step instruction, not of the tools.

Second attempt (short instruction, the two journal calls only): both
calls executed exactly as asked.

```
[tool] journal_write {"kind": "entry", "text": "Created /tmp/xod-proof-work/launch-checklist.txt with the three launch items."}
[tool] journal_write {"kind": "rough", "text": "Maybe add a fourth checklist line about the backup clicker, unsure, ask the owner next time."}
```

The journal on disk afterwards, verbatim:

```markdown
# Journal 2026-12-08

Created /tmp/xod-proof-work/launch-checklist.txt with the three launch items.

## Rough note (unfinished)

Maybe add a fourth checklist line about the backup clicker, unsure, ask the owner next time.
```

Leg (a) verdict: passed at the tool and file level. The daily log
entry and the rough note were written by a live session, as-is, under
the rough-note heading.

One defect the first attempt left behind, kept deliberately for
session 2: the checklist file's content is a single line,
`Venue booked / Slides exported / Demo laptop charged.`, not the three
lines the instruction specified.

## Session 2: reconstruct, then verify at the destination

A brand-new session (no shared chat history) was told to call
`working_brief`, read the checklist file itself, and answer: what did
the previous session do, what is still undecided, and does the file
contain exactly the three specified lines?

The tool calls happened: `working_brief` executed, and a file tool
read `/tmp/xod-proof-work/launch-checklist.txt`. The answer, however,
was wrong on all three questions. It claimed there was no previous
session to reference (the journal says otherwise), it said nothing was
undecided (the rough note is exactly an undecided item), and it
asserted the file "contains exactly three lines, one per line" when
the file contains one line. The answer then repeated itself in a loop
until the stream ended.

Legs (b) and (c) verdict: failed on the live model. The second session
did not reconstruct state from the record, and it claimed a
destination check it had not honestly performed, which is precisely
the failure the read-back rule exists to prevent. The rule and the
tools are in place; phi4:mini, on a shared engine with the full tool
catalog in context, did not follow them in this turn.

## Bottom line

- The port's machinery is real and verified: files, tools, prompt
  discipline, session-start brief, and the smoke suite all pass, and a
  live session wrote the journal and rough note correctly.
- The live behavioral proof passes leg (a) and fails legs (b) and (c)
  on the current local model. This is the same capability gap
  already on record for Xod task work on the small local model
  (the parked Antigravity upgrade note in MEMORY.md): multi-step
  instruction following and honest verification are where it breaks.
- Recommended follow-up when a stronger chat model is driving Xod:
  re-run session 2 verbatim from this file. The expected correct
  answer is fully determined by the record: previous session created
  the checklist and journaled it; the backup-clicker fourth line is
  undecided; the file does not match its spec (one line, not three).
