// How Xod runs: the headless / lightweight switch (services/run_mode.py). The same switch as the
// desktop tray and `xod mode` in the terminal: all three read and write desktop.json.
(() => {
  const el = () => document.getElementById("runModeSection");
  let serial = 0, saving = false;
  async function load() {
    const box = el();
    if (!box || saving) return;
    const request = ++serial;
    let m;
    try {
      const r = await fetch("/api/mode");
      if (!r.ok) throw new Error();
      m = await r.json();
    } catch (e) {
      if (request === serial) box.textContent = "Can’t read background settings. Reopen Settings to retry.";
      return;
    }
    if (request !== serial) return;
    const row = (key, title, sub, on) => `
      <label class="flex items-start gap-3 cursor-pointer">
        <input type="checkbox" data-mode="${key}" ${on ? "checked" : ""} class="mt-0.5 accent-brand-500">
        <span><span class="text-[13px] text-zinc-200">${title}</span><br><span class="text-[11px] text-zinc-500">${sub}</span></span>
      </label>`;
    box.innerHTML = `
      <div class="space-y-3 rounded-xl bg-surface-750 p-4 border border-surface-700">
        <h4 class="text-xs font-semibold uppercase tracking-wider text-zinc-300">How Xod runs</h4>
        <label class="flex items-center justify-between gap-3 text-[13px] text-zinc-200">
          When I close Xod
          <select data-mode="close" class="rounded-lg bg-surface-900 px-3 py-2 text-zinc-100">
            <option value="quiet">Background · save memory</option>
            <option value="warm">Background · quick reopen</option>
            <option value="quit">Quit Xod</option>
          </select>
        </label>
        <p class="text-[12px] text-zinc-400" role="status"></p>
        <details>
        <summary class="cursor-pointer text-xs text-zinc-300">Startup and server options</summary>
        ${row("headless", "Headless", "Start with no window next time. Use the terminal (<code>xod</code>), the tray, or Open Xod.", m.headless)}
        ${row("lightweight", "Lightweight", "A lean server: optional background work off, an idle browser closes after 3 minutes. Tasks, routines and approvals keep working.", m.lightweight)}
        ${m.pending_restart ? `<p class="text-[11px] text-amber-300">Lightweight applies when Xod restarts.</p>` : ""}
        ${m.overridden_by_env && m.overridden_by_env.length ? `<p class="text-[11px] text-amber-300">Overridden for this run by ${m.overridden_by_env.join(", ")}.</p>` : ""}
        <p class="text-[11px] text-zinc-500">Same switch in the terminal: <code>xod mode headless on|off</code>, <code>xod mode light on|off</code>.</p>
        </details>
      </div>`;
    const close = box.querySelector("select");
    const status = box.querySelector("[role=status]");
    close.value = !m.background ? "quit" : m.light_background ? "quiet" : "warm";
    status.textContent = !m.background ? "Closing quits the desktop app. Background approvals may stop."
      : (m.light_background ? "Releases the window and pauses optional checks. " : "Keeps the window in memory. ")
        + "Tasks and enabled approvals continue in the tray. Approval rules stay unchanged.";
    const controls = box.querySelectorAll("[data-mode]");
    controls.forEach((cb) => cb.addEventListener("change", async () => {
      const body = cb === close ? { background: close.value !== "quit", light_background: close.value === "quiet" }
        : { [cb.dataset.mode]: cb.checked };
      saving = true;
      ++serial;
      controls.forEach(c => c.disabled = true);
      let failed = false;
      try {
        const r = await fetch("/api/mode", { method: "POST", headers: { "Content-Type": "application/json" },
          body: JSON.stringify(body) });
        if (!r.ok) failed = true;
      } catch (e) { failed = true; }
      saving = false;
      await load();
      const note = box.querySelector("[role=status]");
      if (failed && note) note.textContent = "Could not save this change. Check the server and retry.";
    }));
  }
  // Refresh whenever Settings opens (wrapped once every script has loaded, whatever their order).
  function hook() {
    const open = window.openSettingsModal;
    if (typeof open === "function" && !open.__runMode) {
      window.openSettingsModal = function (...args) { const r = open.apply(this, args); load(); return r; };
      window.openSettingsModal.__runMode = true;
    }
    load();
  }
  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", hook);
  else hook();
  window.loadRunMode = load;
  window.addEventListener("focus", () => { if (el()?.getClientRects().length) load(); });
})();
