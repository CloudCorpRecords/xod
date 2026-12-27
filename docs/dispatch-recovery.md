# Interrupted task actions

For task and worker calls through `execute_tool`, XOD records a pending dispatch immediately before running a tool in `outcomes.SIDE_EFFECT_TOOLS`. The reservation is keyed by origin, tool and argument fingerprint. Two overlapping calls with the same key cannot both enter the tool. Settlement removes the reservation and records the outcome in one SQLite transaction.

The record includes the worker process ID and start time of the attempt. For ordinary absolute-path replacement writes it also includes the destination and expected SHA-256 digest. File contents and command text are not stored in this record. Other activity records, tool arguments in memory and task history have separate retention behavior.

When a task restarts, XOD checks pending actions for that task. If the previous process is gone and the file matches byte for byte, the recorded result can be reused. XOD checks the file again before answering a repeated call. A missing, changed or unverifiable destination stops the task for review. The same applies to a pending action whose process is still alive. A stepwise task also checks for unknown or unverified effects such as a command or background job in the interrupted step. Earlier completed steps keep their results.

Check the destination before starting a new task after an uncertain action. The check cannot establish what happened in a different application without a verifier. This protection covers the listed tools, with separate identities for each task and worker. It cannot prevent a different task, a renamed command or an independent external service from repeating an effect. Chat calls outside Tasks retain their existing outcome checks.

## Reproduction

Run with XOD's Python dependencies installed from the repository root.

```sh
python tests/task_inbox/run_dispatch_crash_test.py
python tests/task_inbox/run_orchestrator_test.py
python tests/smoke/run_job_context.py --context --recovered
```

The crash test interrupts real temporary file writes before their results are recorded. It also simulates a background job with a local marker and terminates the child process. The orchestration decisions are scripted. The last test reads a recovered synthetic receipt. Add `--fireworks` or `--underkeel PATH_TO_CPU_BINARY` to have a live model answer from the receipt using the configured test provider.
