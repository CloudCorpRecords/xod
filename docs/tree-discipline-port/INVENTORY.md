# Tree discipline port: inventory of Xod before the port

Taken 2026-12-08 against the canonical tree at commit d6be4f2 (shipped
v1.1.88). Rene's directive: Tree's operating discipline should also apply
to Xod, so Xod can do it also. This file records what Xod already had,
with exact paths, before anything was added.

## (a) System prompt, persona, instruction files

- `app/agent/prompts.py` holds the runtime instruction layer:
  `BASE_RESEARCHER_PROMPT` (the operator/researcher system prompt),
  `PERSONA_PROMPTS` (four personas, all built on the base prompt), and
  `format_memory_context()` which formats recalled memories for
  injection.
- `app/agent/researcher.py` assembles the live system prompt per
  session: persona prompt, plus caller extras, plus an active-workspace
  scope block, plus recalled memories (around line 549), plus
  `soul.prompt_note()` and the turn-quality lessons note in the
  synthesis path (around lines 1421 and 1834).
- `app/services/soul.py` is the companion layer: mood, bond, growth, and
  a learning note learned from the user's messages (thanks, corrections
  such as "too long" or "that's wrong", recurring topics). Its
  `prompt_note()` shapes answer style. Its idle-life journal lives in
  the data folder's `soul.json`; it is a character journal, not a work
  record.
- Repo-level guidance for agents developing Xod (not runtime behavior):
  `AGENTS.md` at the repo root and `docs/AI_HANDOFF.md`.

## (b) Memory and notes persistence across sessions

All personal state lives outside the repo in one per-user data folder
(`app/paths.py`: `DATA_DIR`, macOS `~/Library/Application Support/Xod`,
override with `XOD_DATA_DIR`).

- `app/services/memory_service.py`: the persistent memory vault.
  SQLite rows in `DATA_DIR/xod.db` with embeddings; `store_memory`,
  `search_memories` (semantic plus full text), `list_memories`,
  `auto_index_workspace`, `seed_initial_memories_if_empty`. Exposed to
  the agent as the `memory_store`, `memory_search`, `memory_list`,
  `memory_index_workspace` tools in `app/agent/tools.py`.
- `app/services/recall.py`: dated episodes from past chats and finished
  tasks in `DATA_DIR/recall.db`. The `memory_search` tool merges recall
  episodes, `app/services/user_memory.py` facts about the person, and
  saved notes.
- Session start recall is query-driven, not a record re-read:
  `app/agent/researcher.py` (around line 549) searches the vault with
  the user's first query and injects the top 3 matches. There was no
  plain-text daily log, no curated long-term file, and no standing
  rules file that a session re-reads to reconstruct state.
- `app/services/turn_quality.py`: corrections already become lessons.
  A correction is stored against its turn ("when asked X, the answer Y
  was corrected: Z") and `lessons_note()` injects the top 2 relevant
  lessons per turn (wired in `app/agent/researcher.py` around line
  413). Lessons are retrieved per query; nothing graduated a repeated
  correction into an always-on standing rule.
- `app/services/work_state.py`: live task snapshot and note from the
  task queue, exposed via the `xod_tasks` tool.
- `app/services/event_log.py` and `app/services/agent_log.py`:
  operational logs, not agent-authored work notes.

## (c) How task completion is reported

- Tools return structured results. `app/agent/context.py` bounds what
  the model sees of large results and stamps excerpts with an explicit
  notice: an excerpt is not evidence of absence or success, and a
  truncated source must be re-read.
- `app/agent/evidence.py`: the `EvidenceBoard` accumulates telemetry
  and a full `tool_audit_trail` during research runs and renders
  compact summaries to protect small context windows.
- `app/services/decisive_evidence.py`: a delivery contract for a small
  set of decisive tools. Their complete structured payload is stored
  out of band and rendered deterministically into the delivered answer,
  so the model's prose cannot replace the evidence.
- `app/agent/healing.py`: a repairer that checks tool results and
  retries or fixes failed calls.
- What was missing: no general rule, in prompt or code, that a task is
  only done when its result has been verified at the destination (the
  file, thread, page, or repo the task claims to describe). Individual
  tools verify their own writes in places, and the file-organization
  synthesis prompt says to name only files a tool result shows were
  really written, but there was no standing read-back discipline across
  all work, and no work journal to reconstruct from.

## What the port adds

- `app/services/working_record.py`: the file-backed working record in
  `DATA_DIR`: a daily journal (`journal/YYYY-MM-DD.md`), a curated
  long-term file (`MEMORY.md`), and standing rules (`RULES.md`), with
  a bounded session-start brief.
- New agent tools in `app/agent/tools.py`: `journal_write`,
  `working_brief`, `standing_rule`, `curate_memory`.
- A WORKING DISCIPLINE section appended to `BASE_RESEARCHER_PROMPT` in
  `app/agent/prompts.py`, inherited by every persona.
- Session-start injection of the working brief in
  `app/agent/researcher.py`, next to the existing memory recall.
- `tests/smoke/run_working_record_test.py`: deterministic smoke test.
