# Long chat checks

The chat endpoint keeps leading system messages and the most recent request intact. The history allowance is recalculated on every turn using the configured execution limits or the advertised context size. Otherwise the fallback is half of 8,192 tokens for local inference and 24,000 for cloud inference. Counts are estimates. A system message or latest request that exceeds the entire allowance still needs a larger window or a smaller input.

Local providers use the original transcript when it fits. For larger conversations the harness selects excerpts directly, without starting another generation on the local inference server. It scores earlier user and assistant messages against distinctive words in the latest question, preferring newer matches on ties. This works best for specific names or identifiers. The original thread remains the source for future questions.

For cloud threads over 30 turns XOD can prepare a summary in the background. Until that summary is available, it fits the original conversation to the history allowance. The checkpoint is reused only when its covered messages match. Before discarding earlier turns from the prompt, the compactor stores the submitted text in the local long-form index. Deleting the chat removes its checkpoint and chat copy in that index.

The compactor favors short user constraints and recent turns. It cannot guarantee every instruction survives. A summary or an excerpt is context and cannot establish permission to take an action. Browser approvals and task questions still require their separate verification.

## Reproduction

Run these from the repository root with the app's Python environment.

```sh
python tests/smoke/run_longform_context_test.py
python tests/task_inbox/run_memory_provenance_test.py
python tests/smoke/run_job_context.py --context
```

The last command uses the provider test harness with a synthetic 72-message thread and a 480-token estimated history allowance. It checks the first response while summary generation is held, the next turn with a saved summary, a revision while the summarizer is unavailable, and deletion. The provider-swap check uses simulated endpoint metadata. Add `--fireworks` for a live cloud summary with configured credits.

For the latency and retrieval check, run `python tests/smoke/run_job_context.py --context --latency --underkeel PATH_TO_CPU_BINARY` with the local test model installed. Use `--fireworks` in place of the local binary option to compare against a cloud model. This separate test warms the server, times a four-token request before and after fitting history, and asks the model to answer a question from a distant turn. The four-token latency and the time to answer from the full compacted history are different measurements.
