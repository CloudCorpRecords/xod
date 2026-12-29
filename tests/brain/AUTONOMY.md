# Autonomy checks

Run from the repository root with the desktop Python environment and Chrome installed.

```powershell
python -B -X utf8 tests/brain/run_autonomy.py
python -B -X utf8 tests/brain/run_autonomy_public.py
python -B -X utf8 tests/smoke/run_job_context.py --context --chat-work
python -B -X utf8 tests/brain/run_research_restart.py
```

To test the installed modules on Windows, set `$env:XOD_BENCH_BACKEND` to the absolute directory containing the installed `app` package before running the first two scripts. The tests use a separate data directory. Run them without Python optimization so assertions remain enabled.

The first script runs 50 checks. Ten exercise writes and verification, ten run two workers against numeric records and check the winning answer, five retrieve past user statements, five retain action states during compaction, ten inject a lost research connection and ten run search interactions in a local Chrome fixture. The browser scenarios check routing separately from DOM execution. The retrieval tests use synthetic chats. No live model grades these results.

Additional assertions check worker planning for public comparisons, recovery of a directory operation after the owner's exit, memory settings, age and ownership checks for cleanup, limited Chrome concurrency and the low disk guard.

The second script contacts ten public documentation sites. It checks navigation, reading and a topic match in the page body. A successful read alone does not establish that the agent can explain the material or use an authenticated account. Network conditions, page revisions and access challenges may change results.

For a desktop acceptance check, select a folder with two small text records containing matching units. Ask “Check a.md and b.md. Which has the longer warranty?” Confirm the reply cites both records and the correct winner. A public comparison such as “Compare licenses for Python and SQLite” should create two read-only workers. Review the sources and answer separately from worker exit status.
