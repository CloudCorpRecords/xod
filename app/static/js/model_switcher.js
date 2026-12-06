// The model switcher at the top of the page: searchable across all cloud + local models, and one click to
// use another one you have (Underkeel first, then online with a saved key, Ollama, LM Studio, built-in).
// Switching is instant: it goes through /api/setup/choose, with no restart. Also says when macOS won't let
// Xod read its saved keys.
let modelSwitcher = null;
let modelSwitcherQuery = "";

const _EMBED_MODEL_RE = /(embed|nomic-embed|bge-|mxbai-embed|text-embedding)/i;

function toggleModelSwitcher() {
  const p = document.getElementById("modelSwitcherPanel");
  p.classList.toggle("hidden");
  if (!p.classList.contains("hidden")) {
    modelSwitcherQuery = "";
    loadModelSwitcher();
  }
}
document.addEventListener("click", (e) => {
  const p = document.getElementById("modelSwitcherPanel");
  if (p && !p.classList.contains("hidden") && !e.target.closest("#modelSwitcherPanel, #modelSwitcherBtn, #statusBrainSwitchBtn")) p.classList.add("hidden");
});

async function loadModelSwitcher() {
  const p = document.getElementById("modelSwitcherPanel");
  if (!modelSwitcher) p.innerHTML = `<div class="p-3 text-zinc-500">Looking for your models…</div>`;
  try {
    modelSwitcher = await (await fetch("/api/models/quick")).json();
  } catch (e) {
    p.innerHTML = `<div class="p-3 text-red-300">Couldn't reach Xod.</div>`;
    return;
  }
  renderModelSwitcher();
}

function filterModelSwitcher(val) {
  modelSwitcherQuery = String(val || "");
  renderModelSwitcher(true);
}

function renderModelSwitcher(keepFocus = false) {
  const p = document.getElementById("modelSwitcherPanel");
  const r = modelSwitcher;
  if (!p || !r) return;
  const q = modelSwitcherQuery.trim().toLowerCase();
  const groups = {};
  (r.choices || []).forEach((c, i) => {
    if (!c.current && _EMBED_MODEL_RE.test(String(c.model || c.label || ""))) return;
    if (q) {
      const hay = `${c.label || ""} ${c.model || ""} ${c.provider || ""} ${c.group || ""} ${c.group === "Online" ? "cloud" : "local"} ${(c.engines || []).map((e) => `${e.engine} ${e.model}`).join(" ")}`.toLowerCase();
      if (!hay.includes(q)) return;
    }
    (groups[c.group] = groups[c.group] || []).push([c, i]);
  });
  const isLocal = (g) => g === "Underkeel" || g === "Ollama" || g === "LM Studio" || g === "Built-in";
  // One state vocabulary, computed by the backend from brain_state (the
  // same source every headline renders): "answering chats" / "loaded" /
  // "your pick" / "your pick · waiting for memory" (a load is genuinely in
  // flight) / "your pick · needs memory freed" (the budget refused it
  // outright; waiting will not change that, and the brain line names the
  // memory to free). A non-answering pick is never called "in use" here.
  const stateTag = (c) => c.state === "answering"
    ? `<span class="text-[10px] text-brand-300">answering chats</span>`
    : c.state === "loaded"
      ? `<span class="text-[10px] text-zinc-500">loaded</span>`
      : c.state === "waiting"
        ? `<span class="text-[10px] text-amber-300">your pick · waiting for memory</span>`
        : c.state === "blocked"
          ? `<span class="text-[10px] text-amber-300">your pick · needs memory freed</span>`
          : c.state === "pick"
            ? `<span class="text-[10px] text-brand-300">your pick</span>`
            : c.missing ? `<span class="text-[10px] text-amber-300">offline</span>` : "";
  // A model that exists under more than one local engine gets ONE row
  // with an engine strip: each engine is named, the serving one is lit,
  // and clicking another engine serves the model from that engine (the
  // choice sticks per model; Underkeel is the default).
  const engineStrip = (c, i) => (c.engines && c.engines.length > 1) ? `
    <div class="flex items-center gap-1 pl-6 pr-2 pb-1.5">
      <span class="text-[10px] text-zinc-500">engine:</span>
      ${c.engines.map((e, j) => `<button onclick="useEngineChoice(${i}, ${j})" class="text-[10px] px-1.5 py-0.5 rounded ${e.provider === c.provider ? "bg-brand-500/20 text-brand-200" : "bg-white/[0.04] text-zinc-400 hover:text-white"}" title="${escapeHtml(e.model)}">${escapeHtml(e.engine)}${e.loaded ? " · loaded" : ""}</button>`).join("")}
    </div>` : "";
  const row = ([c, i]) => `
    <div>
    <button onclick="useModelChoice(${i})" class="w-full flex items-center gap-2 px-2 py-1.5 rounded-lg text-left ${c.state === "answering" ? "bg-brand-500/15 text-white" : "text-zinc-300 hover:bg-surface-700"}">
      <span class="size-1.5 rounded-full shrink-0 ${c.state === "answering" ? "bg-emerald-400" : c.state === "waiting" || c.state === "blocked" || c.missing ? "bg-amber-400" : "bg-transparent"}"></span>
      <span class="flex-1 min-w-0 truncate" title="${escapeHtml(c.model)}">${escapeHtml(c.label)}</span>
      ${c.device_label === "online" ? `<span class="text-[10px] px-1.5 py-0.5 rounded bg-sky-500/10 text-sky-300 shrink-0">${escapeHtml(c.engine_label || "Cloud")}</span>` : `<span class="text-[10px] px-1.5 py-0.5 rounded bg-emerald-500/10 text-emerald-300 shrink-0">${escapeHtml(c.engine_label || c.group)}</span>`}
      ${c.device_label ? `<span class="text-[10px] text-zinc-500 shrink-0">${escapeHtml(c.device_label)}</span>` : ""}
      ${c.size_gb ? `<span class="text-[10px] text-zinc-500">${c.size_gb} GB</span>` : ""}
      ${stateTag(c)}
    </button>
    ${engineStrip(c, i)}
    </div>`;
  const keys = r.keys && !r.keys.readable ? `
    <div class="m-1 mb-2 p-2 rounded-lg bg-amber-500/10 text-amber-200 space-y-1.5">
      <div>Your saved API keys are safe, but macOS isn't letting Xod read them right now.</div>
      <button onclick="retryKeychain()" class="px-2 py-1 rounded-md bg-amber-500/20 hover:bg-amber-500/30 text-amber-100">Try again</button>
      <span class="text-amber-300/80">then choose <b>Always Allow</b></span>
    </div>` : "";
  const searchBox = `
    <div class="p-1.5 pb-1 sticky top-0 bg-surface-800/95">
      <input id="modelSwitcherSearch" type="text" value="${escapeHtml(modelSwitcherQuery)}"
             oninput="filterModelSwitcher(this.value)"
             placeholder="Search models (e.g. glm, gpt, qwen, local)…"
             class="w-full bg-surface-900 border border-white/[0.08] rounded-lg px-2.5 py-1.5 text-[12px] text-white placeholder-zinc-500 focus:outline-none focus:border-brand-500" />
    </div>`;
  const fixedOrder = ["In use", "Underkeel", "Online", "Ollama", "LM Studio", "Built-in"];
  const order = [...fixedOrder, ...Object.keys(groups).filter((g) => !fixedOrder.includes(g))];
  const body = order.filter((g) => groups[g]).map((g) => `
    <div class="px-2 pt-2 pb-1 text-[10px] uppercase tracking-wider text-zinc-500">${g === "Online" ? "Cloud (your API keys)" : fixedOrder.includes(g) ? g + " (local)" : g + " (your network)"}</div>
    ${groups[g].map(row).join("")}`).join("") || `<div class="p-3 text-[12px] text-zinc-500">No models match "${escapeHtml(modelSwitcherQuery)}".</div>`;
  p.innerHTML = searchBox + keys + `<div class="max-h-72 overflow-y-auto">${body}</div>` + `
    <div class="mt-2 pt-2 border-t border-white/[0.05] flex flex-wrap items-center justify-between gap-2 px-2 pb-1 text-[11.5px] text-zinc-400">
      <button onclick="document.getElementById('modelSwitcherPanel').classList.add('hidden'); if(window.openModelsPanel) openModelsPanel();" class="text-brand-300 hover:text-brand-200 font-medium">All models &amp; Local AI →</button>
      <button onclick="document.getElementById('modelSwitcherPanel').classList.add('hidden'); openSettingsModal()" class="hover:text-white">Keys &amp; providers</button>
    </div>`;
  if (keepFocus) {
    const inp = document.getElementById("modelSwitcherSearch");
    if (inp) { inp.focus(); inp.setSelectionRange(inp.value.length, inp.value.length); }
  }
}

async function useModelChoice(i) {
  const c = modelSwitcher.choices[i];
  if (c.current || c.missing) return;
  const res = await (await fetch("/api/setup/choose", { method: "POST", headers: { "Content-Type": "application/json" },
                                                        body: JSON.stringify({ provider: c.provider, model: c.model, base_url: c.base_url || undefined }) })).json();
  if (!res.success) { showToast(res.error || "Couldn't switch."); return; }
  // An Underkeel pick also loads the model (the server's own /api/models/load):
  // the answer says which happened — loaded now, already loaded, or the stated
  // reason it could not load (never a silent fallback later).
  if (res.warning) showToast(res.warning);
  else if (res.load && res.load.message) showToast(res.load.message);
  else showToast(`Chats now use ${c.label}`);
  document.getElementById("modelSwitcherPanel").classList.add("hidden");
  modelSwitcher = null;
  if (typeof loadConfig === "function") await loadConfig(); else await updateLMStudioUI();
}

async function useEngineChoice(i, j) {
  const c = modelSwitcher.choices[i];
  const e = (c.engines || [])[j];
  if (!e || (e.provider === c.provider && e.model === c.model)) return;
  const res = await (await fetch("/api/setup/choose", { method: "POST", headers: { "Content-Type": "application/json" },
                                                        body: JSON.stringify({ provider: e.provider, model: e.model }) })).json();
  if (!res.success) { showToast(res.error || "Couldn't switch."); return; }
  if (res.warning) showToast(res.warning);
  else if (res.load && res.load.message) showToast(res.load.message);
  else showToast(`${c.label} now served by ${e.engine}`);
  document.getElementById("modelSwitcherPanel").classList.add("hidden");
  modelSwitcher = null;
  if (typeof loadConfig === "function") await loadConfig(); else await updateLMStudioUI();
}

async function retryKeychain() {
  const res = await (await fetch("/api/secrets/retry", { method: "POST" })).json();
  showToast(res.readable ? "Your saved keys are back." : "macOS still says no. Open Keychain Access if no prompt appeared.");
  if (res.readable && typeof loadConfig === "function") await loadConfig();
  await loadModelSwitcher();
}
