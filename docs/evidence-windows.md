# Evidence across long tasks

For text research turns, XOD budgets the model's follow-up decision and final answer separately. With a known context length it reserves output tokens and a safety margin. The token count is an estimate based on UTF-8 bytes. Individual model tokenizers and chat templates can differ.

When an answer would overflow, XOD keeps the current task, system instructions, supplied thread reference, failed checks and excerpts of file and browser reads. A source gets an opening and passages ranked by words in the request. Recent conversation pairs fit in remaining space. Exact constraints that exceed the available space cause an error. Image and attached document prompts keep their existing handling.

Excerpts can miss indirect references, paraphrases or contradictory statements. They are unsuitable as proof of exhaustive review. The follow-up loop can request an additional tool from its candidate list. It checks required arguments and stops for a pending approval.

## Resuming a fleet

A matching assignment is only the first check. XOD reads workspace searches, directories, browser state, memory, running jobs and other changing sources again when a coordinator resumes. For a supported single-file read, it can reuse the analysis after checking the content digest. A failed refresh is reported as a failure.

A completed general web research report can be reused for up to five minutes when the assignment still matches, every observation succeeded and there were no caveats or failed attempts. Explicit links and common time-sensitive terms in the assignment or search arguments trigger a fresh worker. This is a heuristic. Search services may also cache their own results.

The coordinator reserves reply space, keeps each task and its qualifications, then shares the available input space across reports. Shorter reports leave space for longer ones. Excerpts can omit details. If even the assignments and minimum excerpts cannot fit, XOD returns individual reports with a synthesis failure.

## Reproduce

Run from the repository root with the XOD Python dependencies installed.

```sh
python tests/smoke/run_job_context.py --context --synthesis
python tests/smoke/run_job_context.py --context --recovery
python tests/smoke/run_job_context.py --context --fleet-refresh
```

The first test uses synthetic records and a simulated 1,024-token budget. Add `--fireworks` to send the synthetic final prompt to Fireworks using the configured credential, or `--underkeel PATH_TO_ENGINE` to use a local model with `UNDERKEEL_MODELS` and `XOD_TEST_MODEL` set. The second test scripts planner, tool and model responses inside the research loop to check approval handling and rejection of a disallowed tool. The third test interrupts scripted workers after a real workspace search, changes a receipt, then checks that the resumed coordinator uses the new reference. The same provider flags enable live synthesis.
