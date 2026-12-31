# Windows handoff snapshot — 2026-12-30

This branch holds the final file state of the 60-commit Windows computer-use
work described in `XOD-Windows-Handoff-2026-12-30.md` (checkpoint commit
`c6e1d80a8f0bdb0ee6e59b0b153bb19e04a84fc4`, branch `local/fleet-reliability`
in the Razer Codex checkout at
`C:\Users\cloud\Documents\Codex\2026-12-25\okay-so-i\work\xod`).

**Warning: this is a divergent line, not a merge.** That checkout was based on
commit `e576d9b`, which is not on GitHub, and its cached `origin/main` was
stale. GitHub `main` (1.1.105, `8fb2734`) has 50+ commits since 2026-12-24
touching 18 of these same 32 files. The combined patch
(`XOD-computer-updates.patch`, e576d9b..c6e1d80) does **not** apply cleanly to
`main`. Do not merge this branch blindly; reconcile file by file, or fetch the
full local history from the Razer checkout and do a real three-way merge.

This snapshot exists so the work is preserved on GitHub today. The full
60-commit history still lives only in the Razer checkout until it can be
pushed from that machine (SSH route was down on 2026-12-30).

Scope of the work: browser tab/record identity binding, verified save
outcomes, screenshot privacy masking for editable regions
(`app/services/browser_preview.py`, 17 runtime tests passing), background
Windows UI Automation controls, canvas/OCR fallback, and the smoke/brain
test suites under `tests/`.
