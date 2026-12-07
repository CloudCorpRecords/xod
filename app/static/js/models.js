// AI models: what's in use for each job, what works right now (and why not), every model on every server with what
// it can do and its score, getting more, and model servers on your network. Backend: services/model_hub.py,
// model_scores.py, model_sources.py, capabilities.py.
(() => {
  const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
  const api = async (url, method = "GET", body) =>
    (await fetch(url, { method, headers: body !== undefined ? { "Content-Type": "application/json" } : {}, body: body !== undefined ? JSON.stringify(body) : undefined })).json();
  const btn = "px-2.5 py-1 rounded-lg text-[12px] font-semibold";
  const primary = `${btn} bg-brand-500 text-surface-900 hover:bg-brand-400`;
  const quiet = `${btn} font-medium text-zinc-300 hover:text-white hover:bg-surface-700 border border-white/[0.06]`;
  const field = "w-full bg-surface-900 border border-surface-700 rounded-lg px-2.5 py-1.5 text-[13px] text-white focus:outline-none focus:border-brand-500";
  const DOT = { ok: "bg-emerald-400", limited: "bg-amber-400", off: "bg-zinc-500" };
  let data = null, caps = null, cat = null, found = null, tests = {}, pulls = {}, timer = null;
  let openRole = null, roleChoices = null;
  let filterQuery = "", filterMode = "chat";
  const _classify = (m) => (window.XodClassifyModel ? window.XodClassifyModel(m) : {
    cats: ["chat"], isVisionHelper: false, badge: "Chat & Code",
    badgeCls: "bg-white/[0.07] text-zinc-300 border-white/[0.1]",
    hint: "General-purpose model for chat and coding",
  });

  const badge = (on, yes, no, unknown) =>
    on === true ? `<span class="xm-badge xm-yes">${yes}</span>` : on === false ? (no ? `<span class="xm-badge xm-no">${no}</span>` : "")
      : unknown ? `<span class="xm-badge">${unknown}</span>` : "";
  const gb = (x) => (x ? `${x} GB` : "");
  const keyOf = (m) => `${m.provider}:${m.model}`;

  function inUse() {
    const r = data.roles;
    const b = data.brain;
    // The headline is the model that actually ANSWERS (brain_state's
    // answering model). The pick is a secondary line when it differs —
    // never the headline while something else is doing the answering.
    const chatRow = b
      ? `<button class="xm-role" style="width:100%;font:inherit;cursor:pointer;text-align:left" data-xm="role" data-job="chat"><b>Chat</b><span class="flex-1">${esc(b.answering_model || b.model)} <span class="text-zinc-500">· ${esc(b.provider_label)}</span></span><span class="text-zinc-500">›</span></button>`
        + (b.state === "not_loaded" && b.model && b.model !== b.answering_model
          ? `<button class="xm-role" style="width:100%;font:inherit;cursor:pointer;text-align:left" data-xm="role" data-job="chat"><b>Your pick</b><span class="flex-1">${esc(b.model)} <span class="text-amber-300">· not loaded</span></span><span class="text-zinc-500">›</span></button>` : "")
      : `<button class="xm-role" style="width:100%;font:inherit;cursor:pointer;text-align:left" data-xm="role" data-job="chat"><b>Chat</b><span class="flex-1">${esc(r.chat.model)} <span class="text-zinc-500">· ${esc(r.chat.server)}</span></span><span class="text-zinc-500">›</span></button>`;
    // Every role row is a door: it shows the current assignment AND opens
    // the picker scoped to that role (chat -> the model list below, seeing
    // and memory -> their own choice lists, each row with its honest state).
    return `
      <section class="space-y-2">
        <h4 class="xm-h">In use</h4>
        ${chatRow}
        ${b && b.state !== "ready" && b.problem ? `<p class="text-[12px] text-amber-300">${esc(b.problem)}</p>` : ""}
        <button class="xm-role" style="width:100%;font:inherit;cursor:pointer;text-align:left" data-xm="role" data-job="seeing"><b>Seeing</b><span class="flex-1">${esc(r.seeing.how)}</span><span class="text-zinc-500">›</span></button>
        ${openRole === "seeing" ? rolePickerHtml("seeing") : ""}
        <button class="xm-role" style="width:100%;font:inherit;cursor:pointer;text-align:left" data-xm="role" data-job="memory"><b>Memory search</b><span class="flex-1">${esc(r.memory.model)} <span class="text-zinc-500" title="${esc(r.memory.why)}">· fixed</span></span><span class="text-zinc-500">›</span></button>
        ${openRole === "memory" ? rolePickerHtml("memory") : ""}
      </section>`;
  }

  const ROLE_CHIP = {
    serving: `<span class="xm-badge xm-yes">answering now</span>`,
    ready: `<span class="xm-badge">can serve now</span>`,
    unservable: `<span class="xm-badge">installed · can't serve yet</span>`,
    not_installed: `<span class="xm-badge">not installed</span>`,
    installed: `<span class="xm-badge">installed</span>`,
    missing: `<span class="xm-badge xm-no">not installed</span>`,
  };

  function rolePickerHtml(job) {
    if (!roleChoices || roleChoices.job !== job)
      return `<div class="pl-2 py-1"><p class="text-[12px] text-zinc-500">Looking…</p></div>`;
    const rows = (roleChoices.rows || []).map((row) => {
      const action = row.state === "ready" && job === "seeing"
        ? `<button class="${quiet} shrink-0" data-xm="role-use" data-job="seeing" data-provider="${esc(row.provider)}" data-model="${esc(row.model)}">Use for seeing</button>`
        : row.state === "not_installed"
          ? `<button class="${quiet} shrink-0" data-xm="pull" data-name="${esc(row.model)}">Get</button>`
          : "";
      const p = pulls[row.model];
      const progress = p && p.status === "downloading" ? `<p class="text-[12px] text-brand-300">Downloading ${Math.round(p.percent || 0)}%</p>` : "";
      return `<div class="xm-cap">
        <div class="min-w-0 flex-1"><p class="text-[13px] text-white">${esc(row.label)}${row.size_gb ? ` <span class="text-zinc-500">· ${row.size_gb} GB</span>` : ""}</p>
        <p class="text-[12px] text-zinc-400">${esc(row.note || "")}</p>${progress}</div>
        ${ROLE_CHIP[row.state] || ""}${action}
      </div>`;
    }).join("");
    return `<div class="space-y-1.5 pl-2">${rows || `<p class="text-[12px] text-zinc-500">No choices found.</p>`}</div>`;
  }

  async function refreshRoleChoices() {
    if (!openRole) return;
    roleChoices = await api(`/api/models/role-choices?job=${encodeURIComponent(openRole)}`).catch(() => null);
    render();
  }

  function works() {
    if (!caps) return `<section><h4 class="xm-h">What works now</h4><p class="text-[12px] text-zinc-500">Checking…</p></section>`;
    return `
      <section class="space-y-1.5">
        <h4 class="xm-h">What works now <span class="text-zinc-500 font-normal">${caps.counts.ok} working · ${caps.counts.limited} limited · ${caps.counts.off} off</span></h4>
        ${caps.items.map((i) => `
          <div class="xm-cap">
            <span class="xm-dot ${DOT[i.status]}" title="${i.status}"></span>
            <div class="min-w-0 flex-1"><p class="text-[13px] text-white">${esc(i.name)}</p><p class="text-[12px] text-zinc-400">${esc(i.why)}</p></div>
            ${i.fix ? `<button class="${quiet} shrink-0" data-xm="fix" data-action="${esc(i.fix.action)}">${esc(i.fix.label)}</button>` : ""}
          </div>`).join("")}
      </section>`;
  }

  function scoreBlock(m) {
    const t = tests[keyOf(m)];
    if (t && t.status === "running") return `<p class="text-[12px] text-brand-300">Testing: ${esc(t.step || "…")}</p>`;
    const s = (t && t.result) || m.score;
    if (!s) return "";
    if (s.error) return `<p class="text-[12px] text-red-300">${esc(s.error)}</p>` +
      (s.error_detail ? `<details class="text-[12px] text-zinc-500"><summary class="cursor-pointer">Details</summary><p class="mt-1 font-mono text-[11px] break-words">${esc(s.error_detail)}</p></details>` : "");
    const rows = Object.entries(s.checks || {}).map(([k, v]) => `<li>${v.ok ? "✓" : "✗"} ${esc(k.replace("_", " "))}: ${esc(v.detail)}</li>`).join("");
    return `<details class="text-[12px] text-zinc-400"><summary class="cursor-pointer"><b class="text-white">${s.score}/100</b> on this computer ·
      ${s.speed_tps} words/s${s.seeing ? ` · sees: ${s.seeing.ok ? "yes" : "no"}` : ""}</summary>
      <ul class="mt-1 space-y-0.5">${rows}</ul>${(s.notes || []).map((n) => `<p class="text-amber-300 mt-1">${esc(n)}</p>`).join("")}</details>`;
  }

  function modelCard(m) {
    const using = m.in_use || [];
    const meta = _classify(m);
    const rolePill = `<span class="px-1.5 py-0.5 rounded border text-[10px] font-medium shrink-0 ${meta.badgeCls}">${esc(meta.badge)}</span>`;
    return `
      <div class="xm-model ${using.length ? "xm-using" : ""}">
        <div class="flex items-start justify-between gap-2">
          <div class="min-w-0">
            <div class="flex items-center gap-1.5 flex-wrap">
              <p class="text-[13px] text-white font-mono truncate" title="${esc(m.model)}">${esc(m.model)}</p>
              ${rolePill}
            </div>
            <p class="text-[11.5px] text-zinc-300/90 mt-0.5">${esc(meta.hint)}</p>
            <p class="text-[11px] text-zinc-500 mt-0.5">${esc(m.server)} · ${esc(m.where)}${m.size_gb ? ` · ${gb(m.size_gb)}` : ""}${m.fits === false ? ` · <span class="text-amber-300">too big for the GPU</span>` : ""}${m.online === false ? ` · <span class="text-red-300">not answering</span>` : ""}</p>
          </div>
          ${using.length ? `<span class="xm-badge xm-yes shrink-0">${using.join(", ")}</span>` : ""}
        </div>
        <div class="flex flex-wrap gap-1 mt-1.5">
          ${badge(m.tools, "calls tools", "no tools", "tools: untested")}${badge(m.vision, "reads images", "")}${badge(m.thinking, "thinks", "")}
          ${m.context ? `<span class="xm-badge">${Math.round(m.context / 1024)}k context</span>` : ""}
        </div>
        ${scoreBlock(m)}
        <div class="flex flex-wrap gap-1.5 mt-2">
          ${using.includes("chat") || meta.isVisionHelper ? "" : `<button class="${quiet}" data-xm="use" data-job="chat" data-i="${data.models.indexOf(m)}">Use for chat</button>`}
          ${meta.isVisionHelper ? `<span class="text-[11px] text-amber-300/80 self-center">Automatic screenshot helper</span>` : ""}
          ${m.where === "online" ? "" : `<button class="${quiet}" data-xm="test" data-i="${data.models.indexOf(m)}">${m.score ? "Test again" : "Test it"}</button>`}
        </div>
      </div>`;
  }

  function pullButton(name) {
    const p = pulls[name];
    if (p && p.status === "downloading") return `<span class="text-[12px] text-brand-300">${p.percent ?? 0}%${p.total_gb ? ` of ${p.total_gb} GB` : ""}</span>`;
    if (p && p.status === "done") return `<span class="text-[12px] text-emerald-300">Downloaded</span>`;
    if (p && (p.status === "error" || p.status === "failed")) return `<span class="text-[12px] text-red-300" title="${esc(p.error)}">Failed</span>`;
    return `<button class="${primary}" data-xm="pull" data-name="${esc(name)}">Download</button>`;
  }

  function getMore() {
    if (!cat) return `<section><h4 class="xm-h">Get more models</h4><p class="text-[12px] text-zinc-500">Loading…</p></section>`;
    const row = (m) => `
      <div class="xm-get">
        <div class="min-w-0 flex-1"><p class="text-[13px] text-white">${esc(m.label)} <span class="text-zinc-500">· ${gb(m.size_gb)}</span>
          ${m.recommended ? `<span class="xm-badge xm-yes">best fit</span>` : ""}${m.fits ? "" : `<span class="xm-badge xm-no">too big</span>`}</p>
          <p class="text-[12px] text-zinc-400">${esc(m.blurb)}</p></div>
        ${m.installed ? `<span class="text-[12px] text-zinc-500">Have it</span>` : pullButton(m.name)}
      </div>`;
    return `
      <section class="space-y-2">
        <h4 class="xm-h">Get more models</h4>
        ${cat.running ? "" : `<p class="text-[12px] text-amber-300">Ollama isn't running; downloads need it. ${cat.can_install ? "Install or start it in Tools → Setup & AI model." : ""}</p>`}
        <p class="text-[12px] text-zinc-500">For chat (they all call tools)</p>${cat.chat.map(row).join("")}
        <p class="text-[12px] text-zinc-500 pt-1">For seeing (looks at pictures and pages for a chat model that can't)</p>${cat.seeing.map(row).join("")}
        <div class="pt-1 space-y-1.5">
          <p class="text-[12px] text-zinc-500">Or search Hugging Face (GGUF models; Ollama downloads them):</p>
          <div class="flex gap-1.5"><input id="xmSearch" class="${field}" placeholder="e.g. qwen, llama, mistral, phi" value="${esc(found?.q || "")}">
            <button class="${quiet}" data-xm="search">Search</button></div>
          ${found ? (found.error ? `<p class="text-[12px] text-red-300">${esc(found.error)}</p>` : found.results.map((r) => {
            const hm = _classify({ model: r.repo, vision: r.sees });
            return `
            <div class="xm-get"><div class="min-w-0 flex-1">
              <div class="flex items-center gap-1.5 flex-wrap"><p class="text-[13px] text-white font-mono truncate">${esc(r.repo)}</p>
                <span class="px-1.5 py-0.5 rounded border text-[9.5px] font-medium ${hm.badgeCls}">${esc(hm.badge)}</span></div>
              <p class="text-[11px] text-zinc-400">${esc(hm.hint)}</p>
              <p class="text-[10.5px] text-zinc-500">${r.downloads.toLocaleString()} downloads${r.sees ? " · reads images" : ""}</p></div>${pullButton(r.pull)}</div>`;
          }).join("")) : ""}
        </div>
      </section>`;
  }

  function servers() {
    return `
      <section class="space-y-2">
        <h4 class="xm-h">Model servers</h4>
        <p class="text-[12px] text-zinc-400">Servers on this computer are found by themselves. Add one on your network (a PC with a big GPU,
          a home server, Tailscale) or an online OpenAI-compatible service. Xod never switches to one by itself.</p>
        ${data.sources.map((s) => `<div class="xm-get"><div class="min-w-0 flex-1"><p class="text-[13px] text-white">${esc(s.name)}</p>
          <p class="text-[11px] text-zinc-500 font-mono">${esc(s.url)} · ${esc(s.where)}${s.has_key ? " · key in Keychain" : ""}</p></div>
          <button class="${quiet}" data-xm="unsource" data-id="${esc(s.id)}">Remove</button></div>`).join("")}
        <div class="grid gap-1.5">
          <input id="xmUrl" class="${field}" placeholder="Address, e.g. http://192.168.1.20:11434">
          <div class="flex gap-1.5"><input id="xmName" class="${field}" placeholder="Name (optional)"><input id="xmKey" class="${field}" type="password" placeholder="Key (if it needs one)"></div>
          <div><button class="${primary}" data-xm="source">Add server</button> <span id="xmSrcMsg" class="text-[12px]"></span></div>
        </div>
      </section>`;
  }

  function hybridSummary() {
    const localCount = (data.models || []).filter((m) => m.where !== "online").length;
    const cloudCount = (data.models || []).filter((m) => m.where === "online").length;
    return `
      <section class="p-3 rounded-xl bg-surface-900/70 border border-white/[0.06] space-y-1.5">
        <div class="flex items-center justify-between gap-2">
          <h4 class="text-[12px] font-semibold text-white">Local + Cloud Hybrid</h4>
          <span class="text-[11px] text-zinc-400">${localCount} local ($0) · ${cloudCount} cloud</span>
        </div>
        <p class="text-[12px] text-zinc-400">Use any local model (Ollama, LM Studio, or built-in) for private $0 chat, vision, or memory search, and switch to a cloud model whenever you want maximum reasoning. Click any model below to switch immediately.</p>
      </section>`;
  }

  function filteredModels() {
    const q = filterQuery.trim().toLowerCase();
    return (data.models || []).filter((m) => {
      const meta = _classify(m);
      if (filterMode === "chat" && !meta.cats.includes("chat")) return false;
      if (filterMode === "fast" && !meta.cats.includes("fast")) return false;
      if (filterMode === "local" && m.where === "online") return false;
      if (filterMode === "cloud" && m.where !== "online") return false;
      if (filterMode === "vision" && !(m.vision || meta.cats.includes("vision"))) return false;
      if (filterMode === "tools" && !m.tools) return false;
      if (q) {
        const hay = `${m.model || ""} ${m.server || ""} ${m.provider || ""} ${m.where || ""} ${meta.badge} ${meta.hint}`.toLowerCase();
        if (!hay.includes(q)) return false;
      }
      return true;
    });
  }

  function inferenceStats() {
    return `
      <section class="space-y-1.5" id="xmInference">
        <h4 class="xm-h">Inference · live from the engine</h4>
        <div id="xmInferenceBody"><p class="text-[12px] text-zinc-500">Reading the serving engine's own status…</p></div>
      </section>`;
  }

  let infTimer = null;
  function infRow(k, v) {
    if (v === null || v === undefined || v === "") return "";
    // Inline styles, not utility classes: label and value must sit on the
    // same row, value right-aligned — guaranteed by the flex row itself.
    return `<div style="display:flex;justify-content:space-between;align-items:baseline;gap:10px;padding:2px 0;font-size:12px"><span style="color:#a1a1aa">${k}</span><span style="color:#fff;font-family:monospace;text-align:right">${esc(String(v))}</span></div>`;
  }
  function renderInference(s) {
    const bodyEl = document.getElementById("xmInferenceBody");
    if (!bodyEl) return;
    if (!s || !s.available) {
      bodyEl.innerHTML = `<p class="text-[12px] text-zinc-500">${esc((s && s.reason) || "The inference engine is not answering.")} Live stats appear here when Underkeel is serving.</p>`;
      return;
    }
    bodyEl.innerHTML =
      infRow("Engine", `${s.engine} ${s.engine_version || ""} · ${s.gpu || ""}`) +
      infRow("Serving", s.loading_model ? `loading ${s.loading_model}…` : (s.model || "nothing loaded")) +
      (s.model ? infRow("Model", `${s.model}${s.arch ? " · " + s.arch : ""}${s.quant ? " · " + s.quant : ""}`) : "") +
      infRow("Decode (last run)", s.last_decode_tok_s != null ? `${s.last_decode_tok_s} tok/s` : null) +
      infRow("Prefill (last run)", s.last_prefill_ms != null ? `${s.last_prefill_ms} ms` : null) +
      infRow("Context", s.context_pos != null ? `${s.context_pos} / ${s.context_max} tokens (${s.context_pct}%) · KV ${s.kv_format || ""}` : null) +
      infRow("Weights in memory", s.weights_gb ? `${s.weights_gb} GB` : null) +
      infRow("Status", s.busy ? "generating now" : "idle") +
      `<p class="text-[11px] text-zinc-500">Straight from the Underkeel server's own status, refreshed every second. It does not report ${(s.not_reported || []).join(", ")} — those are measured live in chat from the reply stream instead.</p>`;
  }
  function watchInference() {
    if (infTimer) return;
    const tick = async () => {
      if (!document.getElementById("xmInferenceBody")) { clearInterval(infTimer); infTimer = null; return; }
      try { renderInference(await api("/api/inference/stats")); } catch (e) { /* keep the last good numbers */ }
    };
    tick();
    infTimer = setInterval(tick, 1000);
  }

  function render() {
    const body = document.getElementById("modelsBody");
    if (!body) return;
    if (!data) { body.innerHTML = `<p class="text-[12px] text-zinc-500">Looking for models…</p>`; return; }
    const shown = filteredModels();
    const pill = (id, label) => `<button class="${filterMode === id ? primary : quiet}" data-xm="filter" data-mode="${id}">${label}</button>`;
    const listSection = `
      <section class="space-y-2" id="xmList">
        <h4 class="xm-h">Switch or search models <span class="text-zinc-500 font-normal">${shown.length} of ${data.models.length}</span></h4>
        <div class="flex flex-wrap gap-1.5">
          <input id="xmFilter" class="${field}" style="flex:1;min-width:180px" placeholder="Search by model or provider (e.g. glm, gpt, qwen, ollama)…" value="${esc(filterQuery)}">
        </div>
        <div class="flex flex-wrap gap-1.5">
          ${pill("chat", "Chat & Code")}${pill("fast", "Fast")}${pill("vision", "Vision")}${pill("local", "Local ($0)")}${pill("cloud", "Cloud")}${pill("all", "All")}
        </div>
        <p class="text-[11px] text-zinc-500">Images &amp; screenshots are handled automatically — pick any Chat &amp; Code model as your main brain.</p>
        ${shown.map(modelCard).join("") || `<p class="text-[12px] text-zinc-500">No models match your filter.</p>`}
      </section>`;
    body.innerHTML = inUse() + inferenceStats() + hybridSummary() + listSection + getMore() + servers() + works();
    watchInference();
    const inp = document.getElementById("xmFilter");
    if (inp) {
      inp.oninput = (e) => {
        filterQuery = e.target.value;
        const pos = e.target.selectionStart;
        render();
        const next = document.getElementById("xmFilter");
        if (next) { next.focus(); next.setSelectionRange(pos, pos); }
      };
    }
  }

  async function load() {
    [data, caps] = await Promise.all([api("/api/models").catch(() => null), api("/api/capabilities").catch(() => null)]);
    render();
    cat = await api("/api/models/catalog").catch(() => null);
    render();
    if (openRole) refreshRoleChoices();
  }

  function watch() {
    clearInterval(timer);
    timer = setInterval(async () => {
      let changed = false;
      for (const [k, t] of Object.entries(tests)) {
        if (t.status !== "running") continue;
        tests[k] = await api(`/api/models/test?key=${encodeURIComponent(k)}`);
        changed = true;
        if (tests[k].status !== "running") { data = await api("/api/models"); caps = await api("/api/capabilities"); }
      }
      for (const [n, p] of Object.entries(pulls)) {
        if (p.status !== "downloading") continue;
        pulls[n] = { ...(await api(`/api/ollama/pull?name=${encodeURIComponent(p.as || n)}`)), as: p.as };
        changed = true;
        if (pulls[n].status === "done") { data = await api("/api/models"); cat = await api("/api/models/catalog"); caps = await api("/api/capabilities"); }
      }
      if (changed) render();
      if (!Object.values(tests).some((t) => t.status === "running") && !Object.values(pulls).some((p) => p.status === "downloading")) clearInterval(timer);
    }, 1500);
  }

  async function pull(name) {
    const r = await api("/api/ollama/pull", "POST", { name });       // a Hugging Face repo is resolved to a quantization here
    if (!r.success) return showToast(r.error || "Couldn't start the download");
    pulls[name] = { status: "downloading", percent: 0, as: r.name };   // progress is under the resolved name
    render(); watch();
  }

  async function onClick(e) {
    const el = e.target.closest("[data-xm], [data-close-models]");
    if (!el) return;
    if (el.hasAttribute("data-close-models")) return window.closeModelsPanel();
    const a = el.dataset.xm, m = data && data.models[Number(el.dataset.i)];
    if (a === "filter") {
      filterMode = el.dataset.mode || "all";
      return render();
    }
    if (a === "role") {
      const job = el.dataset.job;
      if (job === "chat") {
        // The chat door is the switch-or-search list on this same page.
        document.getElementById("xmList")?.scrollIntoView({ behavior: "smooth" });
        const f = document.getElementById("xmFilter");
        if (f) setTimeout(() => f.focus(), 350);
        return;
      }
      openRole = openRole === job ? null : job;
      roleChoices = null;
      render();
      if (openRole) refreshRoleChoices();
      return;
    }
    if (a === "role-use") {
      el.disabled = true;
      const r = await api("/api/models/use", "POST", { job: el.dataset.job, provider: el.dataset.provider, model: el.dataset.model });
      showToast(r.success ? `${el.dataset.model} is now used for ${el.dataset.job}` : r.error);
      roleChoices = null;
      await load();
      if (openRole) refreshRoleChoices();
      return;
    }
    if (a === "use") {
      el.disabled = true;
      if (el.dataset.job === "chat") {
        // The one switching door: the same endpoint the switcher uses, so a
        // pick here loads an Underkeel model exactly like a pick there (the
        // /api/models/use path saved the pick without loading it, and the two
        // doors disagreed about what "in use" meant).
        const r = await api("/api/setup/choose", "POST", { provider: m.provider, model: m.model });
        if (!r.success) showToast(r.error || "Couldn't switch.");
        else if (r.warning) showToast(r.warning);
        else if (r.load && r.load.message) showToast(r.load.message);
        else showToast(`${m.model} is now used for chat`);
        return load();
      }
      const r = await api("/api/models/use", "POST", { job: el.dataset.job, provider: m.provider, model: m.model, base_url: m.base_url });
      showToast(r.success ? `${m.model} is now used for ${el.dataset.job}` : r.error);
      return load();
    }
    if (a === "test") {
      const r = await api("/api/models/test", "POST", { provider: m.provider, model: m.model, base_url: m.base_url, sees: !!m.vision });
      tests[keyOf(m)] = { status: "running", step: "Starting" };
      render(); watch();
      if (!r.success) showToast(r.error || "Couldn't start the test");
      return;
    }
    if (a === "pull") return pull(el.dataset.name);
    if (a === "search") {
      const q = document.getElementById("xmSearch").value;
      el.disabled = true; el.textContent = "Searching…";
      found = { ...(await api(`/api/models/search?q=${encodeURIComponent(q)}`)), q };
      return render();
    }
    if (a === "source") {
      const msg = document.getElementById("xmSrcMsg");
      msg.textContent = "Checking…"; msg.className = "text-[12px] text-zinc-400";
      const r = await api("/api/models/sources", "POST", { url: document.getElementById("xmUrl").value, name: document.getElementById("xmName").value,
                                                           key: document.getElementById("xmKey").value });
      if (!r.success) { msg.textContent = r.error; msg.className = "text-[12px] text-red-300"; return; }
      showToast(`Added: ${r.models.length} model${r.models.length === 1 ? "" : "s"}`);
      return load();
    }
    if (a === "unsource") { await api(`/api/models/sources/${el.dataset.id}`, "DELETE"); return load(); }
    if (a === "fix") {
      const act = el.dataset.action || "";
      if (act === "models") return document.getElementById("xmList")?.scrollIntoView({ behavior: "smooth" });
      if (act === "test") {
        const cur = data.models.find((x) => (x.in_use || []).includes("chat"));
        if (cur) { el.dataset.i = data.models.indexOf(cur); el.dataset.xm = "test"; return onClick({ target: el }); }
        return;
      }
      if (act === "get_vision") {
        const best = (cat?.seeing || []).find((x) => x.fits && !x.installed);
        return best ? pull(best.name) : showToast("No vision model fits this computer's GPU.");
      }
      if (act.startsWith("pull:")) return pull(act.slice(5));
      if (act.startsWith("link:")) return window.open(act.slice(5), "_blank", "noopener");
      if (act === "install_media") { await api("/api/media/libraries/install", "POST"); return showToast("Downloading the image engine in the background"); }
      if (act === "connectors") { window.closeModelsPanel(); return window.openMcpPanel && window.openMcpPanel(); }
      if (act === "phone") { window.closeModelsPanel(); return window.openPhonePanel && window.openPhonePanel(); }
      if (act === "keys") { window.closeModelsPanel(); return window.openSettingsModal && window.openSettingsModal(); }
    }
  }

  window.openModelsPanel = () => {
    let root = document.getElementById("modelsPanel");
    if (!root) {
      root = document.createElement("div");
      root.id = "modelsPanel";
      root.className = "tasks-panel";
      root.innerHTML = `
        <div class="tasks-scrim" data-close-models></div>
        <aside class="tasks-drawer xm-wide" role="dialog" aria-label="AI models">
          <header class="px-5 pt-5 pb-3 flex items-start justify-between gap-3 border-b border-white/[0.06]">
            <div><h3 class="font-bold text-lg text-white">AI models</h3>
              <p class="text-[12px] text-zinc-400 mt-0.5">Which model does what, what works right now, and more to try.</p></div>
            <button data-close-models class="p-1 -mr-1 rounded-lg text-zinc-500 hover:text-white hover:bg-surface-700" title="Close"><i data-lucide="x" class="size-4"></i></button>
          </header>
          <div id="modelsBody" class="flex-1 overflow-y-auto px-5 py-4 space-y-5"></div>
        </aside>`;
      document.body.appendChild(root);
      root.addEventListener("click", onClick);
      root.addEventListener("keydown", (e) => { if (e.key === "Enter" && e.target.id === "xmSearch") root.querySelector('[data-xm="search"]').click(); });
      if (window.lucide) lucide.createIcons();
    }
    root.classList.remove("hidden");
    requestAnimationFrame(() => root.classList.add("is-open"));
    data = null; caps = null; render(); load();
  };
  window.closeModelsPanel = () => {
    const root = document.getElementById("modelsPanel");
    if (!root) return;
    root.classList.remove("is-open");
    setTimeout(() => root.classList.add("hidden"), 250);
  };
})();
