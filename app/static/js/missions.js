// ==============================================================
// MISSIONS: the parent orchestrator (see services/missions.py)
// Lives inside the Tasks drawer: Xod plans a goal into steps,
// runs them in order as tasks, and checks each one on disk.
// ==============================================================
(() => {
  let missions = [];
  let selectedId = null;
  let detail = null;
  let lastRendered = "";

  const $ = (id) => document.getElementById(id);
  const esc = (s) => (typeof escapeHtml === "function" ? escapeHtml(String(s ?? "")) : String(s ?? ""));
  const ago = (t) => {
    if (!t) return "";
    const s = Math.max(1, Math.round(Date.now() / 1000 - t));
    return s < 60 ? `${s}s ago` : s < 3600 ? `${Math.round(s / 60)}m ago` : s < 86400 ? `${Math.round(s / 3600)}h ago` : `${Math.round(s / 86400)}d ago`;
  };

  async function api(path, opts = {}) {
    const res = await fetch(path, { headers: { "Content-Type": "application/json" }, ...opts });
    return res.json().catch(() => ({}));
  }

  const panelOpen = () => { const p = $("tasksPanel"); return p && !p.classList.contains("hidden"); };

  async function refresh() {
    if (!panelOpen()) return;
    const data = await api("/api/missions");
    if (Array.isArray(data.missions)) missions = data.missions;
    if (selectedId) {
      const d = await api(`/api/missions/${selectedId}`);
      detail = d.mission || null;
      if (!detail) selectedId = null;
    }
    render();
  }

  // ---------- rendering ----------
  const stateChip = (state) => {
    const styles = {
      planning: "bg-amber-500/15 text-amber-300",
      running: "bg-sky-500/15 text-sky-300",
      paused: "bg-orange-500/15 text-orange-300",
      done: "bg-emerald-500/15 text-emerald-300",
      failed: "bg-red-500/15 text-red-300",
    };
    return `<span class="px-1.5 py-0.5 rounded text-[10px] font-semibold ${styles[state] || "bg-white/10 text-zinc-300"}">${esc(state)}</span>`;
  };

  const verifiedChip = (s) => {
    const map = {
      verified: ["Verified on disk", "bg-emerald-500/15 text-emerald-300"],
      contradicted: ["Not true on disk", "bg-red-500/15 text-red-300"],
      failed: ["Failed", "bg-red-500/15 text-red-300"],
      unverifiable: ["Could not be checked", "bg-amber-500/15 text-amber-300"],
    };
    const hit = map[s.verified_status];
    if (hit) return `<span class="px-1.5 py-0.5 rounded text-[10px] font-semibold ${hit[1]}">${hit[0]}</span>`;
    if (s.status === "waiting") return `<span class="px-1.5 py-0.5 rounded text-[10px] font-semibold bg-orange-500/15 text-orange-300">Needs you</span>`;
    if (s.status === "skipped") return `<span class="px-1.5 py-0.5 rounded text-[10px] font-semibold bg-white/10 text-zinc-400">Skipped</span>`;
    return `<span class="px-1.5 py-0.5 rounded text-[10px] font-semibold bg-white/10 text-zinc-400">${esc(s.status)}</span>`;
  };


  // Phase 0 (simplicity redesign): a failed mission shows ONE plain sentence;
  // the full technical failure text stays verbatim under a Details disclosure.
  // Missions have no retry endpoint, so no button is offered here (tasks do
  // have one, in tasks.js). Keep internal jargon out of the sentence.
  const plainFailureSentence = (raw) => {
    const s = String(raw || "");
    if (/capability contract|declared capability|dispatched|contract equips/i.test(s))
      return "Stopped. A tool Xod needed was missing from the plan.";
    if (/not installed|no module named|command not found|ENOENT|no such file or directory/i.test(s))
      return "Stopped. A tool Xod needed isn't installed on this computer.";
    if (/timed out|timeout|deadline/i.test(s))
      return "Stopped. It took too long.";
    if (/usage limit|rate limit|quota|out of usage/i.test(s))
      return "Stopped. Xod hit a usage limit.";
    if (/permission|not allowed|denied/i.test(s))
      return "Stopped. Xod wasn't allowed to do one of the steps.";
    if (/network|connection|offline|unreachable/i.test(s))
      return "Stopped. Xod couldn't reach something it needed.";
    return "Stopped. Xod could not confirm the cause.";
  };

  function missionRow(m) {
    const p = m.progress || { subtasks: 0, done: 0, verified: 0 };
    const when = ago(m.finished_at || m.updated_at || m.created_at);
    const row = `<button onclick="selectMission('${m.id}')" class="w-full text-left bg-surface-900 border ${selectedId === m.id ? "border-brand-500" : "border-surface-700"} rounded-lg px-3 py-2 hover:border-brand-500">
      <div class="flex items-center justify-between gap-2">
        <span class="text-[13px] text-white font-medium truncate">${esc(m.goal)}</span>${stateChip(m.state)}
      </div>
      <div class="text-[11px] text-zinc-500 mt-0.5">${p.subtasks ? `${p.done}/${p.subtasks} steps done · ${p.verified} verified · ` : ""}${esc(when)}</div>
    </button>`;
    const needsNote = m.state === "paused"
      ? `<p class="text-[12px] text-amber-200/80 mt-1">Paused — one of its steps needs you. The step itself is in this section.</p>` : "";
    if (!m.failure_reason) return needsNote ? `<div>${row}${needsNote}</div>` : row;
    return `<div>
      ${row}
      <p class="text-[12px] text-zinc-300 mt-1">${esc(plainFailureSentence(m.failure_reason))}</p>
      <details class="mt-0.5"><summary class="text-[11px] text-zinc-500 cursor-pointer">Details</summary>
        <div class="text-[11px] text-zinc-400 mt-0.5 whitespace-pre-wrap">${esc(m.failure_reason)}</div></details>
      ${needsNote}
    </div>`;
  }

  function detailHtml(m) {
    if (!m) return "";
    const steps = (m.subtasks || []).map((s) => `
      <div class="border border-surface-700 rounded-lg px-3 py-2">
        <div class="flex items-center justify-between gap-2">
          <span class="text-[12px] text-white font-medium">${s.idx + 1}. ${esc(s.title)}</span>${verifiedChip(s)}
        </div>
        <div class="text-[12px] text-zinc-400 mt-0.5">${esc(s.instruction)}</div>
        ${(s.expected_effects || []).length ? `<div class="text-[11px] text-zinc-500 mt-1">Expected on disk: ${s.expected_effects.map((e) => `${esc(e.kind)} ${esc(e.path)}`).join(" · ")}</div>` : ""}
        ${(s.evidence || []).map((e) => `<div class="text-[11px] text-zinc-400 mt-0.5">Checked: ${esc(e)}</div>`).join("")}
        ${s.claimed ? `<details class="mt-1"><summary class="text-[11px] text-zinc-500 cursor-pointer">What the agent reported</summary><div class="text-[12px] text-zinc-300 mt-1 whitespace-pre-wrap">${esc(s.claimed)}</div></details>` : ""}
      </div>`).join("");
    const rep = m.report;
    const totals = (rep ? `<div class="text-[11px] text-zinc-500 mt-2">Report: ${rep.totals.done}/${rep.totals.subtasks} steps done, ${rep.totals.verified} verified on disk, ${rep.totals.failed} failed. Usage: ${esc((rep.usage || {}).status || "")}.</div>` : "")
      + `<div class="text-[11px] text-zinc-500 mt-2">If a step fails: ${m.continue_on_failure ? "Xod keeps going with the next steps." : "Xod stops and tells you."}</div>`;
    return `<div class="flex items-center justify-between gap-2 mt-1">
        <span class="text-[12px] font-semibold text-white">Plan and checks</span>
        <button onclick="selectMission(null)" class="text-[11px] text-zinc-500 hover:text-white">Close</button>
      </div>
      <div class="space-y-2 mt-2">${steps || '<div class="text-[12px] text-zinc-500">Planning...</div>'}</div>${totals}`;
  }

  // Phase 1: missions no longer render as their own block above the
  // feed. Each mission card is published into the Work feed's buckets
  // (window.__xodMissionBuckets, consumed by tasks.js render), so the
  // feed reads top to bottom: Needs you, Working, Finished.
  function render() {
    const buckets = { needs: "", running: "", finished: "", counts: { needs: 0, running: 0, finished: 0 } };
    // Phase 2: scratch/proving missions (origin stamp, services/missions.py)
    // are filtered out of the Work feed into the Playground
    // (Settings - Advanced), the same way Phase 0 treats projects.
    window.__xodScratchMissionCount = missions.filter((m) => m.scratch).length;
    for (const m of missions) {
      if (m.scratch) continue;
      const b = (window.WorkRouter && WorkRouter.missionBucket)
        ? WorkRouter.missionBucket(m.state)
        : (m.state === "paused" ? "needs" : (m.state === "planning" || m.state === "running") ? "running" : "finished");
      buckets[b] += missionRow(m);
      buckets.counts[b] += 1;
      if (selectedId && detail && detail.id === m.id) buckets[b] += detailHtml(detail);
    }
    const sig = JSON.stringify(missions) + "|" + (selectedId || "") + "|" + JSON.stringify(detail);
    window.__xodMissionBuckets = buckets;
    window.__xodMissionsSignature = sig;
    const list = $("missionsList");
    if (list) list.innerHTML = missions.some((m) => !m.scratch) ? "" : '<div class="text-[12px] text-zinc-500 px-5 pt-3">No bigger jobs yet. Give Xod a job above — it plans the steps itself when a job needs them.</div>';
    if (sig === lastRendered) return;
    lastRendered = sig;
    if (window.__xodRenderWorkFeed) window.__xodRenderWorkFeed();
    if (window.__xodRefreshStatusLine) window.__xodRefreshStatusLine();
  }

  // ---------- actions ----------
  window.selectMission = (id) => {
    selectedId = id;
    detail = null;
    lastRendered = "";
    refresh();
  };

  async function createMission(goal, continueOnFailure, folder = window.xodWorkFolder?.() ?? null) {
    const res = await api("/api/missions", {
      method: "POST",
      body: JSON.stringify({ goal, continue_on_failure: !!continueOnFailure, active_workspace_path: folder }),
    });
    if (res.success) {
      selectedId = res.mission.id;
      lastRendered = "";
      refresh();
      return res.mission;
    }
    return null;
  }
  window.__xodCreateMission = createMission;

  // Kept for compatibility: the panel's one composer routes through
  // submitWorkText (work.js) like everything else.
  window.createMissionFromPanel = async () => {
    const input = $("workInput") || $("newMissionInput");
    if (!input) return;
    const goal = (input.value || "").trim();
    if (!goal) return;
    if (window.submitWorkText) { if (await window.submitWorkText(goal)) input.value = ""; return; }
    if (await createMission(goal, !!($("missionContinueChk") || {}).checked)) input.value = "";
  };

  // Refresh with the Tasks drawer: piggyback on its open/close and poll while open.
  const openOrig = window.openTasksPanel;
  window.openTasksPanel = () => { if (openOrig) openOrig(); refresh(); };
  setInterval(refresh, 4000);
})();
