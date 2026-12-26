// ==============================================================
// SURFACES (Phase 2, simplicity redesign): the five top-level
// surfaces - Ask, Work, Library, Family, Settings - are the app's
// whole primary navigation. The 21-destination Tools menu is gone;
// every one of its items lives in exactly one mapped home below
// (the mapping table in XOD-SIMPLICITY-REDESIGN-2026-11-05.md s.3),
// or is reachable by asking. Nothing was deleted: every old opener
// (openHealthPanel, openRoutingPanel, openModelLabModal, ...) still
// exists and is what the rows below call.
//
//   Ask      = home: face, status line, chats, the one composer.
//   Work     = the Work drawer (tasks.js): Feed / Routines & goals
//              section / History tab (Activity, with undo).
//   Library  = projects, files, media, memory, collections.
//   Family   = device cards (family.js) + Messages (Agent Mail).
//   Settings = Brain (the model picker's final home), Look, Voice,
//              Connections, Updates, and the Advanced drawer
//              (closed by default): Model routing, Model Lab,
//              Health diagnostics, Playground.
// ==============================================================
(() => {
  const $ = (id) => document.getElementById(id);
  const esc = (s) => (typeof escapeHtml === "function" ? escapeHtml(String(s ?? "")) : String(s ?? ""));

  async function api(path) {
    const res = await fetch(path, { headers: { "Content-Type": "application/json" } });
    return res.json().catch(() => ({}));
  }

  // ---------- panel open/close helpers (tasks-drawer pattern) ----------
  function openDrawer(id) {
    const p = $(id);
    if (!p) return;
    p.classList.remove("hidden");
    requestAnimationFrame(() => p.classList.add("is-open"));
  }
  function closeDrawer(id) {
    const p = $(id);
    if (!p) return;
    p.classList.remove("is-open");
    setTimeout(() => p.classList.add("hidden"), 250);
  }
  window.openLibraryPanel = () => {
    if (window.surfaceHighlight) window.surfaceHighlight("library");
    openDrawer("libraryPanel");
    renderLibraryProjects();
    setTimeout(() => {
      const inp = $("librarySearchInput");
      if (inp) inp.focus();
    }, 80);
  };
  window.closeLibraryPanel = () => closeDrawer("libraryPanel");
  window.openSettingsPanel = () => {
    if (window.surfaceHighlight) window.surfaceHighlight("settings");
    openDrawer("settingsPanel");
    window.XodEngine?.refresh();
    if (window.lucide) lucide.createIcons();
    renderPlayground();
    syncBrainMirror();
    refreshTopAutonomy();
  };
  window.closeSettingsPanel = () => closeDrawer("settingsPanel");

  function closeAllSurfaces() {
    ["tasksPanel", "libraryPanel", "settingsPanel", "familyPanel", "healthPanel",
     "activityPanel", "routinesPanel", "xodsPanel", "phonePanel", "mailPanel"].forEach((id) => {
      const p = $(id);
      if (p && !p.classList.contains("hidden")) {
        p.classList.remove("is-open");
        setTimeout(() => p.classList.add("hidden"), 250);
      }
    });
  }

  // ---------- the five-surface navigation ----------
  window.surfaceHighlight = (name) => {
    document.querySelectorAll("#surfaceNav [data-surface]").forEach((b) =>
      b.classList.toggle("is-active", b.dataset.surface === name));
  };
  window.goSurface = (name) => {
    window.surfaceHighlight(name);
    if (name === "ask") {
      closeAllSurfaces();
      const input = $("chatInput");
      if (input) input.focus();
      return;
    }
    if (name === "work") { if (window.openTasksPanel) openTasksPanel(); return; }
    if (name === "library") { window.openLibraryPanel(); return; }
    if (name === "family") { if (window.openFamilyPanel) openFamilyPanel(); return; }
    if (name === "settings") { window.openSettingsPanel(); return; }
  };

  // Opening a drawer directly (old deep links, other panels) keeps
  // the nav highlight honest.
  ["openTasksPanel", "openFamilyPanel"].forEach((fn) => {
    const orig = window[fn];
    if (orig) window[fn] = () => {
      window.surfaceHighlight(fn === "openTasksPanel" ? "work" : "family");
      return orig();
    };
  });

  // ---------- Work tabs: Feed / Routines & goals / History ----------
  window.showWorkTab = (tab) => {
    const feed = tab === "feed";
    const form = $("workComposerForm");
    if (form) form.classList.toggle("hidden", !feed);
    const scroll = $("workFeedScroll");
    if (scroll) scroll.classList.toggle("hidden", !feed);
    const routines = $("workRoutinesView");
    if (routines) routines.classList.toggle("hidden", tab !== "routines");
    const history = $("workHistoryView");
    if (history) history.classList.toggle("hidden", tab !== "history");
    [["workTabFeed", "feed"], ["workTabRoutines", "routines"], ["workTabHistory", "history"]].forEach(([id, t]) => {
      const b = $(id);
      if (b) b.classList.toggle("is-active", t === tab);
    });
    if (tab === "history" && window.__xodRenderActivityInto) {
      const body = $("workHistoryBody");
      if (body) window.__xodRenderActivityInto(body);
    }
    if (tab === "routines") renderWorkRoutines();
  };

  async function renderWorkRoutines() {
    const host = $("workRoutinesList");
    if (!host) return;
    try {
      const [r, g] = await Promise.all([api("/api/routines"), api("/api/goals")]);
      const routines = r.routines || [];
      const goals = g.goals || [];
      const rows = [
        ...goals.map((x) => `<div class="task-card"><p class="task-title">${esc(x.title || x.text || "Goal")}</p><p class="text-[12px] text-zinc-400">Goal · ${esc(x.status || "active")}</p></div>`),
        ...routines.map((x) => `<div class="task-card"><p class="task-title">${esc(x.name || x.title || "Routine")}</p><p class="text-[12px] text-zinc-400">Routine · ${x.enabled === false ? "paused" : "on"}</p></div>`),
      ];
      host.innerHTML = rows.length ? rows.join("")
        : `<p class="text-[13px] text-zinc-500 py-6 text-center">No routines or goals yet. Ask Xod to repeat something, or set a goal it should work toward.</p>`;
    } catch (_) {
      host.innerHTML = `<p class="text-[13px] text-zinc-500 py-6 text-center">Could not load routines just now.</p>`;
    }
  }

  // ---------- Library: real projects + search, filters, and quick-pick ----------
  let libraryFilter = "all";
  let libraryProjectsCache = [];

  window.setLibraryFilter = (cat) => {
    libraryFilter = cat || "all";
    document.querySelectorAll("#libraryFilterBar [data-lib-filter]").forEach((b) =>
      b.classList.toggle("is-active", b.dataset.libFilter === libraryFilter));
    window.filterLibraryPanel();
  };

  window.filterLibraryPanel = () => {
    const q = (($("librarySearchInput") || {}).value || "").trim().toLowerCase();
    let visibleCount = 0;
    document.querySelectorAll("#libraryBody [data-lib-section]").forEach((sec) => {
      const secName = sec.dataset.libSection;
      const secAllowed = libraryFilter === "all" || libraryFilter === secName;
      if (!secAllowed) {
        sec.classList.add("hidden");
        return;
      }
      let secHasMatch = false;
      sec.querySelectorAll("[data-lib-item]").forEach((item) => {
        const hay = ((item.dataset.libItem || "") + " " + (item.textContent || "")).toLowerCase();
        const match = !q || hay.includes(q);
        item.classList.toggle("hidden", !match);
        if (match) { secHasMatch = true; visibleCount++; }
      });
      sec.classList.toggle("hidden", !secHasMatch);
    });
    const empty = $("libraryEmptyState");
    if (empty) empty.classList.toggle("hidden", visibleCount > 0);
  };

  window.useLibraryProjectInChat = (name) => {
    window.closeLibraryPanel();
    const input = $("chatInput");
    if (input) {
      const prefix = `In project "${name}": `;
      if (!input.value.startsWith(prefix)) input.value = prefix + input.value;
      input.focus();
    }
    if (typeof showToast === "function") showToast(`Picked "${name}" for chat`);
  };

  async function renderLibraryProjects() {
    const host = $("libraryProjects");
    if (!host) return;
    try {
      const data = await api("/api/projects");
      const real = (data.projects || []).filter((p) => !p.scratch);
      libraryProjectsCache = real;
      host.innerHTML = real.length
        ? real.map((p) => `
          <div class="task-card hover:border-brand-500 flex items-center justify-between gap-2" data-lib-item="${esc((p.name || '') + ' ' + (p.description || '') + ' ' + (p.slug || ''))}">
            <button onclick="openLibraryProject('${esc(p.slug)}')" class="flex-1 min-w-0 text-left">
              <p class="task-title truncate">${esc(p.name)}</p>
              ${p.description ? `<p class="text-[12px] text-zinc-400 truncate">${esc(p.description)}</p>` : ""}
            </button>
            <button onclick="useLibraryProjectInChat('${esc(p.name)}')" class="px-2 py-1 rounded-md bg-surface-700 hover:bg-surface-600 text-[11px] text-zinc-200 shrink-0" title="Reference this project in chat">Pick</button>
          </div>`).join("")
        : `<p class="text-[13px] text-zinc-500" data-lib-item="no projects empty">No projects yet. Ask Xod to start one.</p>`;
    } catch (_) {
      host.innerHTML = `<p class="text-[13px] text-zinc-500" data-lib-item="error">Could not load projects just now.</p>`;
    }
    window.filterLibraryPanel();
    if (window.lucide) lucide.createIcons();
  }

  // ---------- 1-click Top-Bar & Settings Autonomy Mode switcher ----------
  let autonomyState = { mode: "standard", locked: false, disclaimer: "" };
  let pendingAutonomyMode = null;

  function renderAutonomyUI() {
    const mode = autonomyState.mode || "standard";
    const locked = !!autonomyState.locked;
    const label = mode === "xod" ? "Xod Mode" : mode === "turbo" ? "Turbo" : "Standard";

    const topLabel = $("topAutonomyLabel");
    const topDot = $("topAutonomyDot");
    const topBtn = $("topAutonomyBtn");
    if (topLabel) topLabel.textContent = label;
    if (topDot) {
      topDot.className = "size-1.5 rounded-full shrink-0 " + (
        mode === "xod" ? "bg-purple-400" : mode === "turbo" ? "bg-amber-400" : "bg-brand-400"
      );
    }
    if (topBtn) {
      topBtn.classList.toggle("border-amber-400/50", mode === "turbo");
      topBtn.classList.toggle("border-purple-400/50", mode === "xod");
    }

    const badge = $("settingsAutonomyBadge");
    if (badge) {
      badge.textContent = locked ? `${label} (locked)` : label;
      badge.className = "text-[11px] font-medium " + (
        mode === "xod" ? "text-purple-300" : mode === "turbo" ? "text-amber-300" : "text-zinc-300"
      );
    }
    const lockNote = $("topAutonomyLockNote");
    if (lockNote) lockNote.classList.toggle("hidden", !locked);

    document.querySelectorAll("[data-amode], [data-settings-amode]").forEach((btn) => {
      const m = btn.dataset.amode || btn.dataset.settingsAmode;
      const active = m === mode;
      btn.disabled = locked;
      btn.classList.toggle("opacity-50", locked);
      btn.classList.toggle("ring-1", active);
      btn.classList.toggle("ring-brand-400", active && m === "standard");
      btn.classList.toggle("ring-amber-400", active && m === "turbo");
      btn.classList.toggle("ring-purple-400", active && m === "xod");
    });

    const showConfirm = !!pendingAutonomyMode;
    const msg = autonomyState.disclaimer ||
      `Enable ${pendingAutonomyMode === "xod" ? "Xod Mode" : "Turbo Mode"}? Execution safety rails will be turned off.`;
    [["topAutonomyConfirm", "topAutonomyConfirmText"], ["settingsAutonomyConfirm", "settingsAutonomyConfirmText"], ["modalAutonomyConfirm", "modalAutonomyConfirmText"]].forEach(([boxId, txtId]) => {
      const box = $(boxId), txt = $(txtId);
      if (box) box.classList.toggle("hidden", !showConfirm);
      if (txt && showConfirm) txt.textContent = msg;
    });

    const muse = autonomyState.muse_auto_approve || {};
    const mMode = muse.mode || "off";
    // One glance state (issue #99): the mode AND whether the presser is
    // actually pressing right now, in the same badge. "Always" alone read
    // as "set up" even when the watcher was not running or not pressing.
    const mLabel = mMode === "always"
      ? (muse.pressing_now ? "Always · pressing now" : "Always · not pressing")
        + (muse.approved > 0 ? ` · ${muse.approved} approved` : "")
      : mMode === "away" ? "When away" : "Off";
    document.querySelectorAll("[data-muse-badge]").forEach((el) => {
      el.textContent = mLabel;
      el.className = "text-[10.5px] font-medium " + (
        mMode === "always" ? "text-emerald-300" : mMode === "away" ? "text-amber-300" : "text-zinc-400"
      );
    });
    document.querySelectorAll("[data-muse-mode]").forEach((btn) => {
      const active = btn.dataset.museMode === mMode;
      btn.classList.toggle("ring-1", active);
      btn.classList.toggle("ring-emerald-400", active && mMode === "always");
      btn.classList.toggle("ring-amber-400", active && mMode === "away");
      btn.classList.toggle("ring-zinc-400", active && mMode === "off");
      btn.classList.toggle("bg-white/[0.1]", active);
    });
  }

  window.setMuseAutoMode = async (mode) => {
    try {
      const res = await fetch("/api/crew/settings/auto-approve", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ mode }),
      });
      const data = await res.json().catch(() => ({}));
      if (!res.ok) {
        if (typeof showToast === "function") showToast(data.detail || "Could not update Muse auto-approve.");
        return;
      }
      autonomyState.muse_auto_approve = {
        mode: data.mode || mode,
        on: !!data.on,
        pressing_now: !!data.pressing_now,
        approved: Number(data.approved || 0),
        backend: data.backend || null,
        watcher_running: !!data.watcher_running,
        watcher_notice: data.watcher_notice || null,
        accessibility_error: data.accessibility_error || null,
        last_skip: data.last_skip || null,
      };
      renderAutonomyUI();
      const label = mode === "always" ? "Always" : mode === "away" ? "When away" : "Off";
      if (typeof showToast === "function") showToast(`Muse App Auto-Approve: ${label}`);
    } catch (_) {
      if (typeof showToast === "function") showToast("Could not reach Xod to update Muse auto-approve.");
    }
  };

  async function refreshTopAutonomy() {
    try {
      const res = await api("/api/autonomy/mode");
      if (res && res.mode) {
        autonomyState = res;
        renderAutonomyUI();
      }
    } catch (_) {}
  }
  window.refreshTopAutonomy = refreshTopAutonomy;

  window.toggleTopAutonomyMenu = (e) => {
    if (e) e.stopPropagation();
    const m = $("topAutonomyMenu");
    if (!m) return;
    const willOpen = m.classList.contains("hidden");
    m.classList.toggle("hidden");
    if (willOpen) refreshTopAutonomy();
  };

  async function applyTopAutonomy(mode, confirmed) {
    try {
      const res = await fetch("/api/autonomy/mode", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ mode, confirmed_disclaimer: !!confirmed }),
      });
      const data = await res.json().catch(() => ({}));
      if (!res.ok) {
        if (typeof showToast === "function") showToast(data.detail || "Could not change mode right now.");
        return;
      }
      autonomyState = data;
      pendingAutonomyMode = null;
      renderAutonomyUI();
      const m = $("topAutonomyMenu");
      if (m) m.classList.add("hidden");
      const label = mode === "xod" ? "Xod Mode" : mode === "turbo" ? "Turbo" : "Standard";
      const museNote = (mode === "turbo" || mode === "xod") && data.muse_auto_approve && data.muse_auto_approve.mode === "always"
        ? " (+ Muse Auto-Approve: Always)"
        : "";
      if (typeof showToast === "function") showToast(`Autonomy Mode: ${label}${museNote}`);
    } catch (_) {
      if (typeof showToast === "function") showToast("Could not reach Xod to switch mode.");
    }
  }

  window.selectTopAutonomy = (mode) => {
    if (autonomyState.locked) {
      if (typeof showToast === "function") showToast("Wait for the running job to finish before changing mode.");
      return;
    }
    if (mode === "standard") {
      pendingAutonomyMode = null;
      applyTopAutonomy("standard", false);
      return;
    }
    pendingAutonomyMode = mode;
    renderAutonomyUI();
  };
  window.confirmTopAutonomy = () => {
    if (pendingAutonomyMode) applyTopAutonomy(pendingAutonomyMode, true);
  };
  window.cancelTopAutonomy = () => {
    pendingAutonomyMode = null;
    renderAutonomyUI();
  };

  document.addEventListener("click", (e) => {
    const wrap = $("topAutonomyWrap"), menu = $("topAutonomyMenu");
    if (wrap && menu && !wrap.contains(e.target)) {
      menu.classList.add("hidden");
      const inSettingsAutonomy = e.target && e.target.closest && e.target.closest("[data-settings-amode], #settingsAutonomyConfirm, #modalAutonomyConfirm");
      if (pendingAutonomyMode && !inSettingsAutonomy) { pendingAutonomyMode = null; renderAutonomyUI(); }
    }
  });
  refreshTopAutonomy();

  window.openLibraryProject = (slug) => {
    window.closeLibraryPanel();
    if (typeof switchSidebarTab === "function") switchSidebarTab("projects");
    setTimeout(() => {
      const row = document.querySelector(`.sb-project-row[data-slug="${CSS.escape(slug)}"]`);
      if (row) row.click();
    }, 60);
  };

  // ---------- Settings - Advanced - Playground ----------
  // Scratch projects (Phase 0) and scratch tasks/missions (Phase 2's
  // origin stamp) live here, out of the main lists. Display-only:
  // nothing is deleted, and everything stays reachable.
  async function renderPlayground() {
    const host = $("settingsPlayground");
    if (!host) return;
    try {
      const [projects, tasks, missions] = await Promise.all([
        api("/api/projects"), api("/api/tasks"), api("/api/missions"),
      ]);
      const pgProjects = (projects.projects || []).filter((p) => p.scratch);
      const pgTasks = (tasks.tasks || []).filter((t) => t.scratch);
      const pgMissions = (missions.missions || []).filter((m) => m.scratch);
      const item = (label, sub) => `<div class="py-1.5 border-b border-white/[0.04]"><p class="text-[13px] text-zinc-200">${esc(label)}</p><p class="text-[11px] text-zinc-500">${esc(sub)}</p></div>`;
      host.innerHTML = `
        ${pgProjects.length ? `<p class="text-[11px] uppercase tracking-wider text-zinc-500 font-semibold pt-1">Projects (${pgProjects.length})</p>` + pgProjects.map((p) => item(p.name, "Scratch project")).join("") : ""}
        ${pgTasks.length ? `<p class="text-[11px] uppercase tracking-wider text-zinc-500 font-semibold pt-2">Jobs (${pgTasks.length})</p>` + pgTasks.map((t) => item(t.title, `Job · ${t.status}`)).join("") : ""}
        ${pgMissions.length ? pgMissions.map((m) => item(m.goal, `Bigger job · ${m.state}`)).join("") : ""}
        ${(!pgProjects.length && !pgTasks.length && !pgMissions.length) ? `<p class="text-[12px] text-zinc-500">Empty. Test and proving work Xod does for itself lands here instead of in your lists.</p>` : ""}`;
    } catch (_) {
      host.innerHTML = `<p class="text-[12px] text-zinc-500">Could not load the Playground just now.</p>`;
    }
  }
  window.__xodRenderPlayground = renderPlayground;

  // ---------- Settings - Brain mirror in the status detail ----------
  // The model picker itself lives in Settings - Brain (its final
  // home). The status detail keeps a one-line summary so the top bar
  // still answers "which model?" without opening Settings.
  function syncBrainMirror() {
    const mirror = $("statusBrainMirror");
    const src = $("headerStatusText");
    if (mirror && src) mirror.textContent = src.textContent || "";
    // The brain problem (a pick that isn't loaded) mirrors too, in full —
    // it wraps on its own line and never ellipsizes.
    const prob = $("statusBrainProblem");
    if (prob && src) {
      const p = (src.dataset.problem || "").trim();
      const detail = $("xodStatusDetailLine");
      const sameAsTop = detail && detail.textContent.trim() === p;
      prob.textContent = sameAsTop ? "" : p;
      prob.classList.toggle("hidden", !p || sameAsTop);
    }
  }
  window.__xodSyncBrainMirror = syncBrainMirror;
  const origToggleStatus = window.toggleStatusDetail;
  if (origToggleStatus) {
    window.toggleStatusDetail = () => { origToggleStatus(); setTimeout(syncBrainMirror, 60); };
  }
  setInterval(syncBrainMirror, 5000);
})();
