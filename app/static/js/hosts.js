// Hosts screen (DEVICE-ROUTING-SPEC.md slice 1): saved hosts and cloud
// providers in one list, with live state from each engine's /api/status,
// a Set active action per row, and the active backend's name kept visible
// in the chat header. Switching goes through POST /api/hosts/active, which
// changes the backend new chats use; an unreachable host fails with the
// server's plain error and nothing is switched.
(() => {
  const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
  const api = async (url, method = "GET", body) => {
    const res = await fetch(url, { method, headers: body ? { "Content-Type": "application/json" } : {}, body: body ? JSON.stringify(body) : undefined });
    return res.json();
  };

  window.refreshActiveBackendLabel = async () => {
    const el = document.getElementById("activeBackendLabel");
    if (!el) return;
    try {
      const d = await api("/api/hosts");
      const active = (d.hosts || []).find((h) => h.host_id === d.active_host_id);
      el.textContent = active ? active.display_name : "No backend";
      el.title = active ? `Active backend: ${active.display_name}. Click to open Hosts.` : "Open Hosts";
    } catch (_) {
      el.textContent = "Hosts";
    }
  };

  function hostRow(h) {
    const badges = [];
    if (h.active) badges.push(`<span class="px-2 py-0.5 rounded-full bg-brand-500/20 text-brand-300 border border-brand-500/40 text-[10px] font-semibold">ACTIVE</span>`);
    if (h.kind === "cloud") badges.push(`<span class="px-2 py-0.5 rounded-full bg-sky-500/15 text-sky-300 border border-sky-500/30 text-[10px] font-semibold">CLOUD API</span>`);
    else badges.push(`<span class="px-2 py-0.5 rounded-full bg-zinc-500/15 text-zinc-300 border border-zinc-500/30 text-[10px] font-semibold">LOCAL DEVICE</span>`);
    let state = "";
    if (h.kind === "cloud") {
      const models = (h.models || []).filter(Boolean);
      state = h.has_key === false
        ? `<p class="text-[12px] text-amber-300/90">No API key saved. Add a key to switch to this provider.</p>`
        : `<p class="text-[12px] text-zinc-400">${models.length ? `Model: ${esc(models[0])}` : "No model configured"}</p>`;
    } else if (h.reachable && h.live) {
      const lv = h.live;
      const bits = [];
      if (lv.engine_version) bits.push(esc(lv.engine_version));
      if (lv.loaded_model) bits.push(`model ${esc(lv.loaded_model)}${lv.model_quant ? `, ${esc(lv.model_quant)}` : ""}`);
      bits.push(lv.busy ? "busy" : "idle");
      if (lv.context) bits.push(`context ${lv.context.pct}% full`);
      state = `<p class="text-[12px] text-zinc-400">${bits.join(" · ")}</p>`;
    } else {
      const last = h.last_model ? `Last seen model: ${esc(h.last_model)}${h.last_model_quant ? `, ${esc(h.last_model_quant)}` : ""}` : "Never seen";
      const when = h.last_seen_at ? ` · last seen ${esc(new Date(h.last_seen_at).toLocaleString())}` : "";
      state = `<p class="text-[12px] text-amber-300/90">Unreachable. ${last}${when} (last seen)</p>`;
    }
    const speed = h.recent_speed_tps != null
      ? `<p class="text-[11.5px] text-zinc-500">Recent speed from your history: ${h.recent_speed_tps} tokens/s</p>` : "";
    const btn = h.active
      ? `<span class="text-[12px] text-zinc-500 shrink-0">Active</span>`
      : (h.kind === "cloud" && h.has_key === false)
        ? `<button data-add-key="1" class="px-3 py-1.5 rounded-lg bg-surface-700 hover:bg-surface-600 text-zinc-100 text-[12px] font-medium shrink-0">Add a key</button>`
        : `<button data-set-active="${esc(h.host_id)}" class="px-3 py-1.5 rounded-lg bg-surface-700 hover:bg-surface-600 text-zinc-100 text-[12px] font-medium shrink-0">Set active</button>`;
    return `
      <div class="p-3.5 rounded-2xl border ${h.active ? "border-brand-500/50 bg-brand-500/[0.05]" : "border-white/[0.06]"} space-y-1">
        <div class="flex items-center justify-between gap-3">
          <p class="text-[13.5px] font-semibold text-white flex items-center gap-2 min-w-0"><span class="truncate">${esc(h.display_name)}</span>${badges.join("")}</p>
          ${btn}
        </div>
        ${state}
        ${speed}
      </div>`;
  }

  async function render(panel) {
    const body = panel.querySelector("#hostsBody");
    body.innerHTML = `<p class="text-[12.5px] text-zinc-500">Checking your hosts...</p>`;
    try {
      const d = await api("/api/hosts");
      const hosts = d.hosts || [];
      body.innerHTML = hosts.length
        ? hosts.map(hostRow).join("") + `<p class="text-[11.5px] text-zinc-500 pt-1">Switching takes effect on your next message. The first answer from a new host re-reads the conversation, so it may be slower; its served-by line shows the cost.</p>`
        : `<p class="text-[12.5px] text-zinc-400">No saved hosts yet.</p>`;
    } catch (e) {
      body.innerHTML = `<p class="text-[12.5px] text-amber-300">Could not load your hosts. ${esc(e.message || "")}</p>`;
    }
    if (window.lucide) lucide.createIcons();
  }

  window.openHostsPanel = () => {
    let root = document.getElementById("hostsPanel");
    if (!root) {
      root = document.createElement("div");
      root.id = "hostsPanel";
      root.className = "tasks-panel hidden";
      root.innerHTML = `
        <div class="tasks-scrim" data-close-hosts></div>
        <aside class="tasks-drawer" role="dialog" aria-label="Hosts">
          <header class="px-5 pt-5 pb-3 flex items-start justify-between gap-3 border-b border-white/[0.06]">
            <div><h3 class="font-bold text-lg text-white">Hosts</h3>
              <p class="text-[12px] text-zinc-400 mt-0.5">Your saved backends: engines on your devices and cloud providers, in one list. The active one serves your new chats, and every answer's served-by line names the host that actually served it.</p></div>
            <button data-close-hosts class="p-1 -mr-1 rounded-lg text-zinc-500 hover:text-white hover:bg-surface-700" title="Close"><i data-lucide="x" class="size-4"></i></button>
          </header>
          <div id="hostsBody" class="flex-1 overflow-y-auto px-5 py-4 space-y-3"></div>
        </aside>`;
      document.body.appendChild(root);
      root.addEventListener("click", async (e) => {
        if (e.target.closest("[data-close-hosts]")) {
          root.classList.remove("is-open");
          return setTimeout(() => root.classList.add("hidden"), 250);
        }
        const keyBtn = e.target.closest("[data-add-key]");
        if (keyBtn) {
          root.classList.remove("is-open");
          setTimeout(() => root.classList.add("hidden"), 250);
          if (typeof openSettingsPanel === "function") openSettingsPanel();
          if (typeof openSettingsTab === "function") openSettingsTab("search");
          return;
        }
        const btn = e.target.closest("[data-set-active]");
        if (btn) {
          btn.disabled = true;
          btn.textContent = "Switching...";
          try {
            const r = await api("/api/hosts/active", "POST", { host_id: btn.dataset.setActive });
            if (r && r.ok) {
              if (window.showToast) showToast(`Active backend: ${r.provider} (${r.model})`);
              await render(root);
              if (window.refreshActiveBackendLabel) refreshActiveBackendLabel();
              if (window.refreshTopBrainPill) refreshTopBrainPill();
            } else {
              if (window.showToast) showToast((r && r.error) || "Could not switch backends.", "error");
              await render(root);
            }
          } catch (err) {
            if (window.showToast) showToast("Could not switch backends.", "error");
            await render(root);
          }
        }
      });
      if (window.lucide) lucide.createIcons();
    }
    root.classList.remove("hidden");
    requestAnimationFrame(() => root.classList.add("is-open"));
    render(root);
  };

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", () => refreshActiveBackendLabel());
  } else {
    refreshActiveBackendLabel();
  }
})();
