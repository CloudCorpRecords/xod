// Memory management for the desktop shell, decided in one place so it can be tested
// (same pattern as mode.js). The numbers come from the 2026-12-06 blow-up on the
// 16 GB M1: a fresh Xod idles at ~0.6 GB total, and after days of never reloading,
// the page had grown the app to 8.92 GB and macOS ran out of application memory.
// Diagnosis: docs/MEMORY-DIAGNOSIS-2026-12-06.md.
//
// The shell watches the whole app's footprint (app.getAppMetrics()) and sheds in
// two stages, well before the OS has to pause the app:
//
//   soft   clear Chromium's cache, ask the page to trim what it holds (chat DOM,
//          decoded images), and close built-app preview windows past the cap.
//          Safe at any time, including while the person is looking at the app.
//   reset  destroy and recreate the main window's renderer. Everything real
//          (chats, tasks, settings) lives in the server, so the page rebuilds as
//          it was. Only ever done while the window is hidden: never yank the UI
//          out from under the person using it.
//
// Cooldowns keep a shedding loop from thrashing: a soft shed that does not help
// is not retried every minute, and a renderer reset is a rare event, not a cycle.

const SOFT_LIMIT_MB = 1536;          // ~2.5x the fresh footprint: growth, not use
const HARD_LIMIT_MB = 2560;          // reset territory (hidden window only)
const APP_WINDOW_CAP = 3;            // built-app preview windows kept at once
const CHECK_MS = 60 * 1000;          // watchdog cadence
const SOFT_COOLDOWN_MS = 5 * 60 * 1000;
const RESET_COOLDOWN_MS = 30 * 60 * 1000;

// app.getAppMetrics() reports workingSetSize in KB per process (main, renderers,
// GPU, helpers, and the bundled Python server is NOT included: it is a separate
// process tree the metrics do not claim, which is right: the shed levers here act
// on the shell and its renderers).
function totalMB(metrics) {
  if (!Array.isArray(metrics)) return 0;
  let kb = 0;
  for (const m of metrics) kb += (m && m.memory && m.memory.workingSetSize) || 0;
  return kb / 1024;
}

function decideShed({ totalMB: total, windowVisible } = {}) {
  const t = Number(total) || 0;
  if (t >= HARD_LIMIT_MB) return windowVisible ? "soft" : "reset";
  if (t >= SOFT_LIMIT_MB) return "soft";
  return "none";
}

function due(lastAt, now, cooldownMs) {
  return !lastAt || (Number(now) - Number(lastAt)) >= cooldownMs;
}

// Which entries of a least-recently-used list exceed the cap, oldest first.
// entries: [{ key, lastUsedAt }]. Returns the keys to close.
function lruExcess(entries, cap) {
  if (!Array.isArray(entries) || entries.length <= cap) return [];
  return [...entries]
    .sort((a, b) => (a.lastUsedAt || 0) - (b.lastUsedAt || 0))
    .slice(0, entries.length - cap)
    .map((e) => e.key);
}

module.exports = {
  SOFT_LIMIT_MB, HARD_LIMIT_MB, APP_WINDOW_CAP, CHECK_MS,
  SOFT_COOLDOWN_MS, RESET_COOLDOWN_MS,
  totalMB, decideShed, due, lruExcess,
};
