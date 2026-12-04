# AGENTS.md — working on Xod

Guidance for AI agents working in this repository. Start with
`docs/AI_HANDOFF.md` — it is the maintained handoff for this codebase
(architecture, runbooks, current state). This file adds the one contract
that lives across repos.

## The Underkeel provider contract

Xod's default local inference engine is **Underkeel**
(github.com/CloudCorpRecords/underkeel), consumed over its
OpenAI-compatible surface at `http://127.0.0.1:11435/v1`. Xod contains
no engine code.

- **Identify by name, not by port.** A server counts as Underkeel only
  when `GET /api/status` returns `"engine": "underkeel"`. Any other
  server on the port is a different engine and must not be adopted as
  Underkeel.
- **Adopt first.** If an Underkeel server is already running (e.g. the
  standalone managed service), Xod uses it and never binds a second
  instance. Xod starts its own only when none answers.
