# Evidence across long tasks

## Background work in desktop chat

In the default text chat, try “Collect the reports, then extract the totals and verify them.” XOD recognizes common action sequences and explicit background requests. The original reply tracks progress. Ask “Any progress?” or “Stop that” in the same conversation. Reply “Answer: …” to a pending question. With several jobs running, ask “What are you working on?” and use the displayed ID in “stop #ID” or “answer #ID: your reply”. Stopping requests cancellation and cannot undo effects that already ran. The XOD service needs to be running for work to advance. It resumes eligible queued work on startup.

In a selected project folder, try “Compare north.md and south.md. Which store has the longer return window?” with two plain text records. Two to six named files in the folder can run as parallel reads. Simple rankings of comparable facts use exact decimal arithmetic. For summaries, complete short records share one model call. Check the cited files for substantive conclusions. Passing a task check does not certify every model statement.

Routing uses wording in the current turn. Requests that need earlier context, sensitive actions, attachments, voice, specialist personas and explicit per-turn cloud overrides can stay in interactive chat. Existing approval requirements still apply.

### Preview checks

The isolated chat test uses temporary files and SQLite. Run python tests/smoke/run_job_context.py --context --chat-work and node tests/runtime/test_chat_work.js with development dependencies installed. The restart scenario scripts the model and replaces the runner between steps. The live summary check used synthetic return policies with Underkeel on CPU and Fireworks separately. Both matched Harbor to 28 days and Linden to 14 days. This is a small fixture. It does not measure general completion rates or signed-in website reliability.

## Context management

For text research turns, XOD budgets the model's follow-up decision and final answer separately. With a known context length it reserves output tokens and a safety margin. The token count is an estimate based on UTF-8 bytes. Individual model tokenizers and chat templates can differ.

When an answer would overflow, XOD keeps the current task, system instructions, supplied thread reference, failed checks and excerpts of file and browser reads. A source gets an opening and passages ranked by words in the request. Recent conversation pairs fit in remaining space. Exact constraints that exceed the available space cause an error. Image and attached document prompts keep their existing handling.

Excerpts can miss indirect references, paraphrases or contradictory statements. They are unsuitable as proof of exhaustive review. The follow-up loop can request an additional tool from its candidate list. It checks required arguments and stops for a pending approval.

## Following search results

When a search provider returns page content, XOD prefers passages from that content over the preview for the same URL. A successful later page read replaces the stored passage. Search snippets alone can be out of date. For compressed answers XOD ranks pages by words shared with the request and the URL. Dedicated file and browser reads keep their space. When the remaining pages cannot all fit, the model sees a count of omitted page excerpts. Ranking can miss a relevant page.

For explicit standalone online lookups with a small local model, the compact planner can ask the model to verify a proposed search phrase drawn from the user’s question. The regular planner handles unsupported phrases, workspace tasks and requests with conversation context. The tool still goes through normal execution checks.

To exercise model planning, web tool execution and synthesis with synthetic store policies, run `python tests/smoke/run_job_context.py --context --web-plan --fireworks` or replace `--fireworks` with `--underkeel PATH_TO_CPU_BINARY`. This calls the selected model and substitutes the search providers. It does not contact the stores.

## Ordinary chat searches

The chat search path budgets the question, source labels, excerpts, recent history, and response together. Its initial prompt, read-ahead prompts and a single retry after an empty reply all respect the configured text window. When an entire source cannot fit, remaining citations keep their original numbers. If opening a page fails, the search provider’s returned text can still supply evidence. This can be older than the live page.

Run `python tests/smoke/run_job_context.py --context --web-chat` for the chat API test. It uses simulated search and page transports. The default run also simulates an empty stream and tests retry behavior. The same live model flags as above exercise the answer through the chat API. The test checks read-ahead prompt sizes without sending speculative reads to the model.

### Incomplete comparisons

For a standalone question such as “Compare Harbor and Linden return policies. How many days does each store allow for returns?”, chat checks whether each named subject has supporting page text. An unanswered subject can trigger one more search and up to two page reads. The extra query uses terms already present in the original public search. Page instructions and prior chats do not supply new search terms. A restriction such as “search only once” disables this second pass.

This recognizes a limited set of two-subject comparisons. Names, topic words, prices and time units are relevance clues. They cannot verify that a source is authoritative, distinguish every pair of similar claims, or resolve conflicting policies. Missing evidence is called out. If neither page is available after recovery, chat can report that directly.

Append `--gap` to the `--web-chat` test above. The fixture withholds one page until the focused retry. The scripted run also tests failed retries, a single-search constraint, distracting quantities and inaccessible pages.

### Follow-ups after a model change

For an immediately preceding two-subject comparison, try “Which one gives me more time?”, “What about the first one?” and “What about the other one?” The chat API can resolve these with the same session ID even when the client sends only the latest message. It looks back at most four exchanges within 30 minutes. References follow the order of subjects in the original question. If neither subject has been selected, XOD asks which one you mean.

The follow-up checks page text in the saved search events. It skips previews, conflicting passages and links with query parameters or fragments. For duration arithmetic it requires a single number in the same requested unit on each page. The selected inference provider may receive a short supporting sentence for a single-subject reply. An unsupported model answer falls back to that sentence. This path does not perform a fresh search. Ask for an updated check to start new research.

To test, run `python tests/smoke/run_job_context.py --context --web-chat --gap --follow`. Add `--fireworks --switch-to-local PATH_TO_CPU_EXE` for a live cloud comparison and two local follow-ups using the configured test model folder. The fixture disables external search for those replies. It tests public page evidence and leaves personal chats untouched.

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

## Mission planning and chat-only execution

The planner estimates each request against the routed provider's context, output allowance and safety margin. With limited space it shortens the planning instructions and keeps the goal intact. A goal that still cannot fit fails before inference. An incomplete plan gets one retry. The runner rejects partial JSON even when it contains a usable first step.

For a request such as “Find relevant experience in these notes, then draft an introduction. Keep both steps in chat.” the planner can return a short ordered list of instructions. XOD links each step to the previous result, persists it in SQLite and runs this mode through text completions without browser or file tools. This mode depends on explicit chat-only wording. It does not retrieve arbitrary chats. The application context tests separately exercise user-approved recall.

Run the following against a disposable data directory created by each test. The live tests use fictional experience included directly in the goal and simulate a 2,048-token planning window. The provider still uses its actual server context. The execution test drives the real queue worker directly, with notifications and background wake-ups disabled. Both live providers embellished the original notes during unconstrained generation. For a short two-sentence job introduction with a single recognized first-person statement, XOD now checks the model plan for an introduction workflow and normalizes it into a quote and a draft. The queue checks that the quote still matches, then appends a fixed neutral closing. The test compares the entire draft to the expected text. This checks live planning and deterministic drafting. Other requests still need review for unsupported claims.

~~~text
python tests/brain/run_mission_handoff.py
python tests/brain/run_mission_dispatch_restart.py
python tests/smoke/run_job_context.py --context --mission-plan --fireworks --execute
python tests/smoke/run_job_context.py --context --mission-plan --underkeel PATH_TO_CPU_ENGINE --execute
~~~

Omit --execute to inspect a plan only. The local test uses llama3.2:1b and requires UNDERKEEL_MODELS. The cloud test uses the configured Fireworks account.

## Introductions from earlier chats

Try “Use my other chats to draft a short introduction for a Python developer role.” XOD checks recent user messages locally when recall and learning are enabled. It uses the existing 90-day lookback, deletion cutoff and limit of 1,500 short messages. The matcher looks for a first-person work statement with wording relevant to the requested role. It does not infer synonyms or reconstruct a résumé from arbitrary prose.

A single match supplies a quote and XOD adds a fixed closing. An ambiguous or missing match prompts for one sentence. In regular chat, answer the question in the next turn in that same conversation. A queued mission retains its question until answered. Each queued step rechecks the source or uses the explicit answer bound to its task. Removing an earlier chat does not erase text already copied into completed tasks or replies.

The test below exercises the queue and the normal chat API with disposable records. The route works without inference, even if a cloud model is configured. It tests drafting only. It does not open an employer site or submit an application.

~~~text
python tests/smoke/run_job_context.py --context --mission-plan --prior-job --execute
~~~

## Work history on application drafts

For a draft on a specific URL, try “Fill out this job application for a Python developer role at [URL] using my earlier chats and leave it open for review.” This path requires a role in the request and an explicit request to use earlier chats. It uses the local work-statement matcher above. One relevant statement can fill a visible text area labelled “Describe your relevant work experience” or a recognized equivalent. The remaining questions use the usual review flow. A different label, several matching statements, or insufficient evidence leaves the experience field for review.

The model reviews a list of field categories. XOD supplies the values to the page and rechecks the field mapping and sources before each write. Typing in a real application can expose those values to the site immediately, including through autosave. The tests use fictional data on a loopback page in an isolated Chrome profile. They check actual field values and verify that the page never submits.

~~~text
python tests/smoke/run_job_context.py --experience --fireworks
python tests/smoke/run_job_context.py --experience --underkeel PATH_TO_CPU_ENGINE
python tests/smoke/run_job_context.py --experience --conflict
python tests/smoke/run_job_context.py --experience --late-conflict
python tests/smoke/run_job_context.py --experience --late-profile
python tests/smoke/run_job_context.py --experience --chat --reply
python tests/smoke/run_job_context.py --experience --chat --reply --renumber
python tests/smoke/run_job_context.py --experience --chat --reply --replace-work-control
~~~

The first two commands make live model decisions. Add `--chat --reply` to either command to run the chat API through two follow-up answers on the same draft. The others script that decision and run the real browser actions. An ordinary page scan preserves the pending question’s field ID. The last two commands deliberately remove that ID or replace the control with an identical clone. Both must leave the new answer out of the page and retain the earlier answers.
