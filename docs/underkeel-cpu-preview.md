# Windows CPU preview • Underkeel 491dc8e

This experimental distribution is optional. It runs stock GGUF weights without loading CUDA. It does not include model weights. The ordinary XOD distribution can still use a configured engine or a cloud API.

## Build and verification

The preview archive contains two cumulative patches. Apply XOD-Harness-v109.patch to XOD at bd6e9b13 and Underkeel-v109.patch to Underkeel at 8eae1dfd. Check each with `git apply --check` before applying it. The included Windows x64 CPU executable and MIT license are in the underkeel folder. Set XOD_CPU_BUNDLE_DIR to that absolute folder when using XOD's optional Electron packaging configuration in electron/scripts/windows-cpu.cjs.

The loader checks SHA-256 before starting a bundled binary. It also accepts the previous 290393d bundle if the new file is absent. An explicit engine path still takes precedence. The source can be built with `cargo build --locked --release --features disable-cuda --bin underkeel`. A local rebuild can have a different checksum. Use an explicit path for testing a trusted local build.

The engine packs activations across 8–16 prompt tokens while retaining each token’s original reduction order. Set `UNDERKEEL_CPU_SCALAR_PROJECT=1` before starting the engine to use the older projection. Single-token decode is unchanged. The release library suite passed 85 tests with two ignored by default. The ignored block_matches_serial_and_rewind test was then run separately using stock Llama 3.2 1B and 3B Q4_K_M and Qwen3 0.6B Q8_0. Cached keys, values and next-token logits matched bit for bit for the tested positions. The scalar override was also tested on Llama 3.2 1B. The unrelated R8 benchmark remained skipped.

## Observations from one Windows machine

On AC power, with no sibling builds or benchmarks, an i9-12900H host ran five independent sessions per executable with six Rayon workers. The test used the same stock Llama 3.2 1B Q4_K_M file, greedy generation, zero prefix hits and a simulated 1,024-token text budget. The synthetic two-store chat comparison ran through XOD’s chat API. Search and page responses were fixtures and speculative prefill was disabled. Each session started a new server. Timing starts at XOD's call to the streaming model service and includes engine startup. It excludes search time and desktop rendering.

| Median | 290393d | 491dc8e |
| --- | ---: | ---: |
| Prompt processing | 40.81 s | 9.37 s |
| First content | 46.56 s | 15.11 s |
| Stream complete | 54.03 s | 21.33 s |

All ten answers matched both deadlines. The first three sessions per build flagged a fast sample for response time. The comparison was extended to five sessions per build, retaining all original samples. Underkeel’s verdict tool flagged the fifth candidate session as a slow outlier on all three metrics and returned NO-RECORD. Treat the medians as observations only. Both verdicts and individual samples are included in the preview archive. No CUDA, Metal or other hardware speed claim is made.

To repeat, set UNDERKEEL_MODELS to the model folder, XOD_TEST_MODEL to llama3.2:1b and RAYON_NUM_THREADS to 6. Run `python tests/smoke/run_job_context.py --context --web-chat --cpu-timing --underkeel PATH_TO_CPU_EXE` once per independent session, alternating the two builds. The recorded order was old, new, new, old, old, new, new, old, old, new.
