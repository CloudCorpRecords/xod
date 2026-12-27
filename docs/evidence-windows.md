# Evidence across long tasks

For text research turns, XOD budgets the model's follow-up decision and final answer separately. With a known context length it reserves output tokens and a safety margin. The token count is an estimate based on UTF-8 bytes. Individual model tokenizers and chat templates can differ.

When an answer would overflow, XOD keeps the current task, system instructions, supplied thread reference, failed checks and excerpts of file and browser reads. A source gets an opening and passages ranked by words in the request. Recent conversation pairs fit in remaining space. Exact constraints that exceed the available space cause an error. Image and attached document prompts keep their existing handling.

Excerpts can miss indirect references, paraphrases or contradictory statements. They are unsuitable as proof of exhaustive review. The follow-up loop can request an additional tool from its candidate list. It checks required arguments and stops for a pending approval.

## Reproduce

Run from the repository root with the XOD Python dependencies installed.

```sh
python tests/smoke/run_job_context.py --context --synthesis
python tests/smoke/run_job_context.py --context --recovery
```

The first test uses synthetic records and a simulated 1,024-token budget. Add `--fireworks` to send the synthetic final prompt to Fireworks using the configured credential, or `--underkeel PATH_TO_ENGINE` to use a local model with `UNDERKEEL_MODELS` and `XOD_TEST_MODEL` set. The second test scripts planner, tool and model responses inside the research loop to check approval handling and rejection of a disallowed tool.
