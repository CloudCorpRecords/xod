/* Live System Resource Monitor & Xod Task Manager (top bar pill + popover) */
(function () {
  let _open = false;
  let _sort = "cpu";
  let _last = null;
  let _timer = null;
  let _armedPid = null;
  let _armedTimer = null;

  const esc = (s) => String(s == null ? "" : s)
    .replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;").replace(/"/g, "&quot;");

  function _barColor(pct) {
    if (pct >= 80) return "bg-rose-400";
    if (pct >= 50) return "bg-amber-400";
    return "bg-emerald-400";
  }

  function _updatePill(d) {
    const dot = document.getElementById("topResourceDot");
    const txt = document.getElementById("topResourceText");
    if (!dot || !txt || !d) return;
    const cpu = Math.round(d.cpu_percent || 0);
    const ramUsed = d.ram_used_gb != null ? d.ram_used_gb : "—";
    const ramTot = d.ram_total_gb != null ? Math.round(d.ram_total_gb) : "—";
    const anyBusy = (d.ai_engines || []).some((e) => e.busy);
    const hot = cpu >= 75 || (d.ram_percent || 0) >= 85;
    const warm = anyBusy || cpu >= 45 || (d.ram_percent || 0) >= 70;

    dot.className = "size-2 rounded-full shrink-0 " + (
      hot ? "bg-rose-400 animate-pulse" :
      warm ? "bg-amber-400 animate-pulse" :
      "bg-emerald-400"
    );
    txt.innerHTML = `<span class="${hot ? "text-rose-300" : warm ? "text-amber-200" : "text-zinc-200"}">CPU ${cpu}%</span><span class="hidden md:inline text-zinc-500"> · </span><span class="hidden md:inline text-zinc-300">${ramUsed}/${ramTot}G</span>`;
  }

  function _renderPopover(d) {
    const pop = document.getElementById("topResourcePopover");
    if (!pop) return;
    if (!d) {
      pop.innerHTML = `<div class="py-4 text-center text-zinc-400">Sampling system resources…</div>`;
      return;
    }
    const cpu = d.cpu_percent || 0;
    const ramPct = d.ram_percent || 0;
    const engines = d.ai_engines || [];
    const procs = d.processes || [];

    const engineRows = engines.length ? engines.map((e) => {
      const model = e.loaded_model || "No model loaded";
      const badge = e.busy
        ? `<span class="px-1.5 py-0.5 rounded text-[10px] font-semibold bg-amber-500/20 text-amber-300 border border-amber-500/35 animate-pulse">BUSY</span>`
        : e.loaded_model
          ? `<span class="px-1.5 py-0.5 rounded text-[10px] font-medium bg-emerald-500/15 text-emerald-300 border border-emerald-500/30">Loaded</span>`
          : `<span class="px-1.5 py-0.5 rounded text-[10px] text-zinc-500 bg-white/[0.04]">Idle</span>`;
      const meta = [
        e.execution_path ? e.execution_path.toUpperCase() : null,
        e.size_gb ? `${e.size_gb} GB` : null,
        e.tok_s ? `${e.tok_s} tok/s` : null,
      ].filter(Boolean).join(" · ");
      const ejectBtn = e.can_eject
        ? `<button type="button" onclick="XodResources.eject('${esc(e.id)}','${esc(e.loaded_model || "")}',this)" class="px-2 py-1 rounded-lg bg-rose-500/15 hover:bg-rose-500/25 text-rose-300 border border-rose-500/30 text-[10.5px] font-medium shrink-0 transition-colors">Eject</button>`
        : "";
      return `
        <div class="flex items-center justify-between gap-2 px-2.5 py-2 rounded-xl bg-white/[0.03] border border-white/[0.06]">
          <div class="min-w-0">
            <div class="flex items-center gap-1.5">
              <span class="font-semibold text-zinc-100 text-[11.5px]">${esc(e.name)}</span>
              ${badge}
            </div>
            <div class="text-[11px] text-zinc-300 truncate mt-0.5">${esc(model)}</div>
            ${meta ? `<div class="text-[10px] text-zinc-500 font-mono">${esc(meta)}</div>` : ""}
          </div>
          ${ejectBtn}
        </div>`;
    }).join("") : `<div class="text-[11px] text-zinc-500 px-1">No local AI engines detected.</div>`;

    const procRows = procs.map((p) => {
      const catCls = p.category === "ai"
        ? "bg-amber-500/15 text-amber-300 border-amber-500/30"
        : p.category === "xod"
          ? "bg-emerald-500/15 text-emerald-300 border-emerald-500/30"
          : "bg-white/[0.05] text-zinc-400 border-white/[0.08]";
      const catLbl = p.category === "ai" ? "AI" : p.category === "xod" ? "Xod" : "App";
      const ramStr = p.ram_mb >= 1024 ? `${p.ram_gb.toFixed(1)} GB` : `${Math.round(p.ram_mb)} MB`;
      const cpuHot = p.cpu_percent >= 80 ? "text-rose-300 font-semibold" : p.cpu_percent >= 25 ? "text-amber-300" : "text-zinc-300";
      const isArmed = _armedPid === p.pid;
      let actionHtml = `<span class="text-[10px] text-zinc-600 px-1.5">system</span>`;
      if (p.can_stop) {
        if (isArmed) {
          actionHtml = `
            <div class="flex items-center gap-1 shrink-0">
              <button type="button" onclick="XodResources.kill(${p.pid}, false, this)" class="px-1.5 py-0.5 rounded bg-rose-500/25 hover:bg-rose-500/40 text-rose-200 border border-rose-500/40 text-[10px] font-semibold">Stop</button>
              <button type="button" onclick="XodResources.kill(${p.pid}, true, this)" class="px-1.5 py-0.5 rounded bg-rose-600/40 hover:bg-rose-600/60 text-white border border-rose-500/50 text-[10px] font-semibold" title="Force quit immediately (SIGKILL)">Force</button>
            </div>`;
        } else {
          actionHtml = `<button type="button" onclick="XodResources.arm(${p.pid})" class="px-2 py-0.5 rounded-md bg-white/[0.04] hover:bg-rose-500/20 text-zinc-400 hover:text-rose-300 border border-white/[0.07] hover:border-rose-500/30 text-[10.5px] transition-colors shrink-0">Stop</button>`;
        }
      }
      return `
        <div class="flex items-center justify-between gap-2 px-2 py-1.5 rounded-lg hover:bg-white/[0.04] transition-colors">
          <div class="flex items-center gap-1.5 min-w-0 flex-1">
            <span class="px-1.5 py-0.5 rounded text-[9.5px] font-semibold border shrink-0 ${catCls}">${catLbl}</span>
            <span class="truncate text-zinc-200 text-[11.5px]" title="${esc(p.name)} (PID ${p.pid})">${esc(p.name)}</span>
          </div>
          <div class="flex items-center gap-2.5 shrink-0 font-mono text-[11px]">
            <span class="${cpuHot} w-14 text-right">${p.cpu_percent.toFixed(0)}%</span>
            <span class="text-zinc-400 w-14 text-right">${ramStr}</span>
            ${actionHtml}
          </div>
        </div>`;
    }).join("");

    pop.innerHTML = `
      <div class="space-y-3">
        <div class="flex items-center justify-between">
          <div>
            <div class="text-[12.5px] font-semibold text-white">Computer Resources</div>
            <div class="text-[10.5px] text-zinc-400 font-mono">${d.cpu_cores} cores${d.load_avg && d.load_avg.length ? ` · load ${d.load_avg[0]}` : ""}</div>
          </div>
          <button type="button" onclick="XodResources.refresh()" class="px-2 py-1 rounded-lg bg-white/[0.05] hover:bg-white/[0.1] text-zinc-300 text-[11px] transition-colors">Refresh</button>
        </div>

        <!-- CPU & RAM Meters -->
        <div class="grid grid-cols-2 gap-2">
          <div class="p-2.5 rounded-xl bg-white/[0.03] border border-white/[0.06] space-y-1.5">
            <div class="flex items-center justify-between text-[11px]">
              <span class="text-zinc-400">CPU</span>
              <span class="font-mono font-semibold text-zinc-100">${cpu.toFixed(0)}%</span>
            </div>
            <div class="h-1.5 rounded-full bg-white/[0.07] overflow-hidden">
              <div class="h-full ${_barColor(cpu)} transition-all duration-300" style="width:${Math.min(100, cpu)}%"></div>
            </div>
          </div>
          <div class="p-2.5 rounded-xl bg-white/[0.03] border border-white/[0.06] space-y-1.5">
            <div class="flex items-center justify-between text-[11px]">
              <span class="text-zinc-400">Memory</span>
              <span class="font-mono font-semibold text-zinc-100">${d.ram_used_gb} / ${d.ram_total_gb} GB</span>
            </div>
            <div class="h-1.5 rounded-full bg-white/[0.07] overflow-hidden">
              <div class="h-full ${_barColor(ramPct)} transition-all duration-300" style="width:${Math.min(100, ramPct)}%"></div>
            </div>
          </div>
        </div>

        <!-- AI Engines -->
        <div class="space-y-1.5">
          <div class="text-[10.5px] uppercase tracking-wider text-zinc-500 font-semibold px-0.5">AI Engines &amp; Models</div>
          <div class="space-y-1.5">${engineRows}</div>
        </div>

        <!-- Top Processes -->
        <div class="space-y-1.5">
          <div class="flex items-center justify-between px-0.5">
            <span class="text-[10.5px] uppercase tracking-wider text-zinc-500 font-semibold">Running Processes</span>
            <div class="inline-flex rounded-lg bg-white/[0.04] p-0.5 border border-white/[0.07] text-[10.5px]">
              <button type="button" onclick="XodResources.setSort('cpu')" class="px-2 py-0.5 rounded-md ${_sort === 'cpu' ? 'bg-white/[0.12] text-white font-medium' : 'text-zinc-400 hover:text-zinc-200'}">By CPU</button>
              <button type="button" onclick="XodResources.setSort('ram')" class="px-2 py-0.5 rounded-md ${_sort === 'ram' ? 'bg-white/[0.12] text-white font-medium' : 'text-zinc-400 hover:text-zinc-200'}">By RAM</button>
            </div>
          </div>
          <div class="space-y-0.5 max-h-[260px] overflow-y-auto pr-0.5">${procRows}</div>
        </div>
      </div>
    `;
  }

  async function refresh() {
    if (document.hidden) return;
    try {
      const res = await fetch(`/api/system/resources?sort=${_sort}`);
      if (!res.ok) return;
      _last = await res.json();
      _updatePill(_last);
      if (_open) _renderPopover(_last);
    } catch {}
  }

  function _schedule() {
    if (_timer) clearInterval(_timer);
    _timer = setInterval(refresh, _open ? 2500 : 15000);   // closed, the pill only needs to be roughly fresh; each poll walks the process table and probes three engines
  }

  function toggle(ev) {
    if (ev) ev.stopPropagation();
    const pop = document.getElementById("topResourcePopover");
    if (!pop) return;
    _open = !_open;
    pop.classList.toggle("hidden", !_open);
    if (_open) {
      // Close model deck popover if open
      const deck = document.getElementById("topModelDeckPopover");
      if (deck) deck.classList.add("hidden");
      _renderPopover(_last);
      refresh();
    }
    _schedule();
  }

  function close() {
    if (!_open) return;
    _open = false;
    const pop = document.getElementById("topResourcePopover");
    if (pop) pop.classList.add("hidden");
    _schedule();
  }

  function setSort(s) {
    _sort = s === "ram" ? "ram" : "cpu";
    refresh();
  }

  function arm(pid) {
    _armedPid = pid;
    if (_armedTimer) clearTimeout(_armedTimer);
    _armedTimer = setTimeout(() => { _armedPid = null; if (_open && _last) _renderPopover(_last); }, 5000);
    if (_open && _last) _renderPopover(_last);
  }

  async function kill(pid, force, btn) {
    if (btn) { btn.disabled = true; btn.textContent = "…"; }
    _armedPid = null;
    try {
      const res = await (await fetch("/api/system/kill", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ pid, force: Boolean(force) }),
      })).json();
      if (!res.ok && window.showToast) showToast(res.error || "Could not stop process", "error");
      else if (window.showToast) showToast(`Stopped ${res.name || "process"} (PID ${pid})`);
    } catch (e) {
      if (window.showToast) showToast("Failed to stop process", "error");
    }
    setTimeout(refresh, 400);
  }

  async function eject(engine, model, btn) {
    if (btn) { btn.disabled = true; btn.textContent = "Ejecting…"; }
    try {
      const res = await (await fetch("/api/system/eject", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ engine, model }),
      })).json();
      if (!res.ok && window.showToast) showToast(res.error || "Could not eject model", "error");
      else if (window.showToast) showToast(`Ejected ${model || engine}`);
      if (window.refreshTopBrainPill) window.refreshTopBrainPill();
    } catch {
      if (window.showToast) showToast("Failed to eject model", "error");
    }
    setTimeout(refresh, 500);
  }

  document.addEventListener("click", (e) => {
    const wrap = document.getElementById("topResourceWrap");
    if (_open && wrap && !wrap.contains(e.target)) close();
  });

  window.XodResources = { toggle, close, refresh, setSort, arm, kill, eject };

  // Start light background polling once DOM is ready
  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", () => { refresh(); _schedule(); });
  } else {
    refresh();
    _schedule();
  }
})();
