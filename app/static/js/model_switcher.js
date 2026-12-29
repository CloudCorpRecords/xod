// The model switcher inside Settings → Brain: a VHS-style tape deck for local & cloud models.
// Top deck slot clearly shows LOADED <model> (with Eject), NO MODEL LOADED, or LOADING <model>
// with a live progress bar while swapping tapes. Below it: clean one-click model rows, grouped
// by serving device (This computer · local, or any answering network device).
let modelSwitcher = null;

let modelSwitcherQuery = "";
let modelSwitcherDevice = null;
let modelSwitcherFilter = "chat"; // "chat" | "all" | "fast" | "vision" | "cloud"
let modelSwitcherBusy = false;
let modelSwitcherLoading = null; // { label, engine, stage, pct }
let _switcherProgressTimer = null;

const _EMBED_MODEL_RE = /(embed|nomic-embed|bge-|mxbai-embed|text-embedding)/i;
const _VISION_HELPER_RE = /(qwen\d*\.?\d*-?vl.*:[1-8]b|qwen\d*\.?\d*-?vl-[1-8]b|llava|moondream|minicpm-v|bakllava|granite-vision|pixtral.*small)/i;

function _classifyModel(c) {
  const name = String(c.model || c.label || c.repo || "");
  const low = name.toLowerCase();
  const sz = Number(c.size_gb || 0);
  const isCloud = c.group === "Online" || c.where === "online";
  const isEmbed = _EMBED_MODEL_RE.test(low);
  const isVisionHelper = !isCloud && (_VISION_HELPER_RE.test(low) || (Boolean(c.vision || c.sees) && sz > 0 && sz <= 5.5));
  const hasVision = isCloud || isVisionHelper || Boolean(c.vision || c.sees) || /(\bvl\b|-vl|vision|pixtral|gpt-4o|gpt-5|claude-3|claude-4|gemini)/i.test(low);

  if (isEmbed) {
    return {
      cats: ["embed"],
      isVisionHelper: false,
      badge: "Memory / Search",
      badgeCls: "bg-zinc-500/15 text-zinc-400 border-zinc-500/30",
      hint: "Background text-embedding model for search — not for chat",
    };
  }
  if (isCloud) {
    return {
      cats: ["cloud", "chat", "vision"],
      isVisionHelper: false,
      badge: "Cloud",
      badgeCls: "bg-indigo-500/15 text-indigo-300 border-indigo-500/30",
      hint: "Runs in the cloud — chat, coding & native image reading",
    };
  }
  if (isVisionHelper) {
    return {
      cats: ["vision"],
      isVisionHelper: true,
      badge: "Auto Vision",
      badgeCls: "bg-amber-500/15 text-amber-300 border-amber-500/30",
      hint: "Used automatically when you drop screenshots — no need to pick for chat",
    };
  }
  if (/qwen4.*35b.*q4/i.test(low)) {
    return {
      cats: ["chat"],
      isVisionHelper: false,
      badge: "Best Overall",
      badgeCls: "bg-emerald-500/15 text-emerald-300 border-emerald-500/30",
      hint: "Sharpest local brain for coding, planning & everyday work",
    };
  }
  if (/qwen4.*35b.*q2/i.test(low)) {
    return {
      cats: ["chat"],
      isVisionHelper: false,
      badge: "Lighter 35B",
      badgeCls: "bg-sky-500/15 text-sky-300 border-sky-500/30",
      hint: "Smaller Q2 version — uses less RAM, slightly lower precision",
    };
  }
  if (/(qwen3.*30b|qwen3-moe)/i.test(low)) {
    return {
      cats: ["chat"],
      isVisionHelper: false,
      badge: "Coding & Chat",
      badgeCls: "bg-emerald-500/15 text-emerald-300 border-emerald-500/30",
      hint: "Fast 30B MoE all-rounder for coding & general work",
    };
  }
  if (/(gpt-oss-20b|deepseek-r1|qwq|\bo[134]\b|reasoning)/i.test(low)) {
    return {
      cats: ["chat"],
      isVisionHelper: false,
      badge: "Reasoning",
      badgeCls: "bg-violet-500/15 text-violet-300 border-violet-500/30",
      hint: "Step-by-step reasoning model for complex analysis & problem solving",
    };
  }
  if (/(coder|codestral|deepseek-coder|qwen.*coder|starcoder|devstral)/i.test(low)) {
    return {
      cats: ["chat"],
      isVisionHelper: false,
      badge: "Coding",
      badgeCls: "bg-emerald-500/15 text-emerald-300 border-emerald-500/30",
      hint: "Specialized for writing, reviewing, and debugging code",
    };
  }
  if (/(phi4:mini|phi-4-mini|llama.*[1-4]b|qwen.*[0-4]\.?[0-9]?b|gemma.*[1-4]b|tiny|mini\b)/i.test(low) || (sz > 0 && sz <= 4.5)) {
    return {
      cats: ["chat", "fast"],
      isVisionHelper: false,
      badge: "Ultra Fast",
      badgeCls: "bg-cyan-500/15 text-cyan-300 border-cyan-500/30",
      hint: "Lightweight model — instant replies for quick questions",
    };
  }
  if (hasVision) {
    return {
      cats: ["chat", "vision"],
      isVisionHelper: false,
      badge: "Chat + Vision",
      badgeCls: "bg-brand-500/15 text-brand-300 border-brand-500/30",
      hint: "Handles chat, coding & reads images directly",
    };
  }
  if (/(70b|72b|65b|120b|405b)/i.test(low) || sz >= 36) {
    return {
      cats: ["chat"],
      isVisionHelper: false,
      badge: "Heavyweight",
      badgeCls: "bg-violet-500/15 text-violet-300 border-violet-500/30",
      hint: "Large high-capability model — best for deep work (needs lots of RAM)",
    };
  }
  if (/(7b|8b|9b)/i.test(low) || (sz > 0 && sz <= 9)) {
    return {
      cats: ["chat", "fast"],
      isVisionHelper: false,
      badge: "Fast",
      badgeCls: "bg-cyan-500/15 text-cyan-300 border-cyan-500/30",
      hint: "Quick everyday chat with low memory use",
    };
  }
  return {
    cats: ["chat"],
    isVisionHelper: false,
    badge: "Chat & Code",
    badgeCls: "bg-white/[0.07] text-zinc-300 border-white/[0.1]",
    hint: "General-purpose local model for chat, writing, and coding",
  };
}
window.XodClassifyModel = _classifyModel;

function selectModelSwitcherFilter(f) {
  modelSwitcherFilter = f || "chat";
  renderModelSwitcher(false);
}

function _syncSwitcherBtn() {
  const p = document.getElementById("modelSwitcherPanel");
  const btn = document.getElementById("modelSwitcherBtn");
  if (btn && p) btn.textContent = p.classList.contains("hidden") ? "Switch" : "Hide";
}

function openModelSwitcherInline() {
  const p = document.getElementById("modelSwitcherPanel");
  if (!p) return;
  p.classList.remove("hidden");
  modelSwitcherQuery = "";
  modelSwitcherDevice = null;
  _syncSwitcherBtn();
  loadModelSwitcher();
}

function toggleModelSwitcher() {
  const p = document.getElementById("modelSwitcherPanel");
  if (!p) return;
  p.classList.toggle("hidden");
  _syncSwitcherBtn();
  if (!p.classList.contains("hidden")) {
    modelSwitcherQuery = "";
    modelSwitcherDevice = null;
    loadModelSwitcher();
  }
}

function _syncTopBrainPill(r) {
  const dot = document.getElementById("topBrainDot");
  const lbl = document.getElementById("topBrainLabel");
  const rt = document.getElementById("topBrainRuntime");
  if (!lbl) return;
  if (modelSwitcherLoading) {
    if (dot) dot.className = "size-2 rounded-full bg-brand-400 animate-pulse shrink-0";
    lbl.textContent = `Loading: ${modelSwitcherLoading.label} (${modelSwitcherLoading.pct}%)`;
    if (rt) { rt.textContent = modelSwitcherLoading.engine || ""; rt.classList.toggle("hidden", !rt.textContent); }
    return;
  }
  if (!r) return;
  const choices = r.choices || [];
  const brain = r.brain || {};
  const loadedRow = choices.find((c) => c.loaded && c.state === "answering")
    || choices.find((c) => c.loaded)
    || (brain.state === "ready" ? choices.find((c) => c.state === "answering") : null);
  const currentChoice = choices.find((c) => c.current);
  const loadedName = loadedRow
    ? loadedRow.label
    : (brain.loaded_model || (brain.state === "ready" ? brain.answering_model : "") || (currentChoice ? (currentChoice.label || currentChoice.model) : "") || r.current_model || brain.model || "");
  if (loadedName) {
    if (dot) dot.className = "size-2 rounded-full bg-emerald-400 shrink-0";
    lbl.textContent = loadedRow ? loadedName : loadedName;
    const rtText = loadedRow
      ? (loadedRow.execution_path === "keel" ? "Keel" : (loadedRow.runtime_label || loadedRow.engine_label || loadedRow.group || ""))
      : (brain.provider_label || brain.provider || (currentChoice && currentChoice.group) || "");
    if (rt) {
      rt.textContent = rtText;
      rt.className = rtText === "Keel"
        ? "hidden 2xl:inline-block text-[10px] px-1.5 py-0.5 rounded bg-violet-500/20 text-violet-300 shrink-0"
        : rtText === "MLX"
          ? "hidden 2xl:inline-block text-[10px] px-1.5 py-0.5 rounded bg-sky-500/20 text-sky-300 shrink-0"
          : "hidden 2xl:inline-block text-[10px] px-1.5 py-0.5 rounded bg-white/[0.07] text-zinc-300 shrink-0";
      rt.classList.toggle("hidden", !rtText);
    }
  } else {
    if (dot) dot.className = "size-2 rounded-full bg-zinc-500 shrink-0";
    lbl.textContent = "Pick a model";
    if (rt) { rt.textContent = ""; rt.classList.add("hidden"); }
  }
}

// The header is a connection picker. The full catalog stays in Settings.
const connectionPicker = (() => {
  const pop = document.getElementById("topModelDeckPopover");
  const trigger = document.getElementById("topBrainBtn");
  let turn = 0, saving = false, state, quick, mode, sources, chosen;
  const visible = () => pop && !pop.classList.contains("hidden");
  const isOff = () => document.documentElement.classList.contains("xe-paused");
  const control = "/api/inference/control";
  const cloud = c => c.device_id === "online" || c.group === "Online" || c.where === "online";
  const valid = id => !!id && !_EMBED_MODEL_RE.test(id) && !/(^|[-/])(tts|whisper|moderation|rerank|dall-e|gpt-image|transcribe)(-|$)/i.test(id);
  const $ = id => pop.querySelector("[data-pick="+id+"]");
  async function api(url, body) {
    const response = await fetch(url, body ? {
      method:"POST", headers:{"Content-Type":"application/json"}, body:JSON.stringify(body)
    } : {cache:"no-store",signal:AbortSignal.timeout(14000)});
    if (!response.ok) throw Error("Couldn't reach the engine ("+response.status+").");
    const data = await response.json();
    if (data.success === false) throw Error(data.error || "The selection was not saved.");
    return data;
  }
  function pill(r) {
    const text = document.getElementById("topBrainLabel");
    const tag = document.getElementById("topBrainRuntime");
    const dot = document.getElementById("topBrainDot");
    if (!text || modelSwitcherLoading) return;
    const current = r?.choices?.find(c => c.current);
    if (!isOff() && !current) return;
    text.textContent = isOff() ? "AI off" : (current.label || current.model);
    if (dot) dot.style.background = isOff() || current?.missing ? "#8992a6" : "#8dd39b";
    if (tag) {
      tag.textContent = isOff() ? "" : current.missing ? "Unavailable" : cloud(current) ? "Cloud" : "Local";
      tag.style.display = isOff() ? "none" : "inline-block";
    }
  }
  function options(el, items) {
    el.replaceChildren(...items.map(([value,label]) => new Option(label,value)));
  }
  function choices() {
    const groups = new Map();
    const devices = new Map((quick.serving_devices || []).map(d => [d.id,d]));
    function add(p, url, name, id, label, active=false) {
      const key = p+"|"+url;
      if (!groups.has(key)) groups.set(key,{key,provider:p,url,name,models:new Map()});
      const group=groups.get(key);
      if (valid(id)) group.models.set(id,label || id);
      if (active) group.selected=id;
      return group;
    }
    for (const c of quick.choices || []) {
      if (c.missing || c.online===false || c.state==="blocked" || !valid(c.model)) continue;
      if (devices.get(c.device_id)?.online===false) continue;
      const remote = c.device_id?.startsWith("source:");
      if (remote && !devices.has(c.device_id)) continue;
      for (const e of c.engines?.length ? c.engines : [c]) {
        const p=state.providers.find(s=>s.provider===e.provider);
        if (!p || p.ready===false || e.state==="blocked" || !valid(e.model)) continue;
        const kind=remote?"local":cloud(c)||p.mode==="cloud"?"cloud":"local";
        if (kind!==mode || (mode==="local" && state.local_allowed===false)) continue;
        const url=c.base_url || "";
        const name=remote ? devices.get(c.device_id).label+" · Network" : url ? c.engine_label || c.group : p.label;
        add(e.provider,url,name,e.model,c.engines?.length ? e.model : c.group==="Online" ? e.model.split("/").pop() : c.label, e.current);
      }
    }
    if(mode==="cloud") for(const p of state.providers){
      if(p.mode==="cloud" && p.ready===true) add(p.provider,"",p.label,p.model);
    }
    if(mode==="local" && state.installed && state.local_allowed!==false && !groups.has("underkeel|")){
      const uk=state.providers.find(p=>p.provider==="underkeel");
      if(uk?.downloads?.length) for(const id of uk.downloads) add("underkeel","","Underkeel",id);
    }
    return [...groups.values()].sort((a,b)=>a.name.localeCompare(b.name));
  }
  function note(message, bad=false) {
    $("note").textContent=message;
    $("note").classList.toggle("cp-error",bad);
  }
  function fireworksNote() {
    if(chosen?.provider!=="fireworks") return;
    const label=chosen.models.get($("model").value);
    if(!label) return;
    const rates=label.split(" · ")[1];
    note("Fireworks serverless · "+(rates?.includes("out per 1M") ? rates+" tokens (USD)" : "price unknown")+
      ". Uncensored status unverified. Hosted models may refuse requests.");
  }
  function showModels(group) {
    if (!group || group!==chosen) return;
    const rows=[...group.models.entries()].sort((a,b)=>{
      if(group.provider==="fireworks"){
        const rate=row=>Number(row[1].match(/\$([\d.]+) out per 1M/)?.[1] || Infinity);
        const delta=rate(a)-rate(b);
        if(delta) return delta;
      }
      return a[1].localeCompare(b[1]);
    });
    options($("model"),rows);
    const saved=state.providers.find(p=>p.provider===group.provider)?.model;
    const preferred=group.selected || saved;
    if(group.models.has(preferred)) $("model").value=preferred;
    $("model").disabled=!rows.length;
    $("apply").disabled=!rows.length;
    $("apply").textContent=mode==="local" ? "Use local model" : "Use cloud model";
    note(!rows.length ? "No chat models available. Check this connection." :
      mode==="cloud" ? "Requests go to "+group.name+". Usage charges may apply." :
      group.url ? "Requests go to the selected server." : "Runs on this computer.");
  }
  async function providerChanged() {
    const ticket=++turn;
    const group=chosen=sources[Number($("provider").value)];
    if (!group) return;
    if (mode!=="cloud" || group.url || group.provider==="custom") return showModels(group);
    $("apply").textContent="Use cloud model";
    $("model").disabled=$("apply").disabled=true;
    options($("model"),[["","Checking models…"]]);
    note("Checking "+group.name+"…");
    let fallback=false;
    try {
      const data=await api("/api/llm/models?provider="+encodeURIComponent(group.provider));
      if(ticket!==turn) return;
      const ids=(data.models||[]).filter(m=>valid(m.id));
      if(ids.length){
        group.models.clear();
        for(const m of ids) group.models.set(m.id,m.name && m.name!==m.id ? m.name.replace(/\s+\([^)]*(?:Ctx|\$|\/1M)[^)]*\).*$/i,"") : m.id.split("/").pop());
      } else fallback=true;
    } catch {fallback=true;}
    if(ticket!==turn) return;
    showModels(group);
    $("model").onchange=fireworksNote;
    fireworksNote();
    if(fallback) note("Live list unavailable. Showing configured models.",true);
  }
  function pick(id) {
    if(saving) return;
    $("source").textContent=id==="cloud"?"Provider":"Engine or device";
    ++turn; mode=id; chosen=null;
    pop.querySelectorAll("[data-mode]").forEach(b=>b.setAttribute("aria-pressed",String(b.dataset.mode===mode)));
    $("fields").hidden=mode==="off";
    $("apply").disabled=false;
    $("apply").hidden=false;
    if(mode==="off"){
      $("apply").textContent="Turn AI off";
      $("apply").hidden=state.paused;
      note(state.paused?"AI is off. Choose Cloud or Local to start again.":"Pause new AI requests. Existing work may finish. Keys and approvals stay unchanged.");
      return;
    }
    sources=choices();
    $("fields").hidden=!sources.length;
    $("apply").hidden=!sources.length;
    if(!sources.length){
      note(mode==="cloud"?"No cloud providers connected. Add a key in Settings.":
        state.local_allowed===false?"Local inference is disabled in Settings.":"No local models found. Start an engine or download a model, then refresh.");
      return;
    }
    options($("provider"),sources.map((s,i)=>[String(i),s.name]));
    $("provider").selectedIndex=Math.max(0,sources.findIndex(s=>s.selected || (s.provider===state.current.provider && (!s.url || s.url===state.current.base_url))));
    providerChanged();
  }
  async function apply(){
    if(saving || $("apply").disabled) return;
    const off=mode==="off";
    if(!off && !chosen?.models.has($("model").value)) return;
    const body=off?{action:"off"}:{action:"select",provider:chosen.provider,model:$("model").value,base_url:chosen.url};
    ++turn; saving=true;
    pop.querySelectorAll("button,select").forEach(el=>el.disabled=true);
    note(off?"Pausing AI…":"Applying model…");
    try {
      const result=await api(control,body);
      document.documentElement.classList.toggle("xe-paused",off);
      pill(quick);
      close();
      showToast(result.warning || result.message || "Saved.");

      window.XodEngine?.refresh();
      if(typeof loadConfig==="function") Promise.resolve(loadConfig()).catch(()=>{});
      loadModelSwitcher();
    }catch(err){
      pop.querySelectorAll("button,select").forEach(el=>el.disabled=false);
      note(err.message,true);
    }finally{saving=false;}
  }
  function close(){
    ++turn;
    pop.classList.add("hidden");trigger?.setAttribute("aria-expanded","false");
  }
  async function open(){
    if(!pop || saving) return;
    const ticket=++turn;
    pop.classList.remove("hidden");trigger?.setAttribute("aria-expanded","true");
    pop.innerHTML='<div class="cp" role="status">Checking connections…</div>';
    try{
      const [s,r]=await Promise.all([api(control),api("/api/models/quick")]);
      if(ticket!==turn || !visible())return;
      state=s; quick=r; modelSwitcher=r;

      const uk=s.providers.find(p=>p.provider==="underkeel");
      if(uk && s.installed && s.local_allowed!==false && !(r.choices||[]).some(c=>c.provider==="underkeel" && !c.missing)){
        api("/api/inference/underkeel/models").then(data=>{
          if(state!==s || !visible())return;
          uk.downloads=data.models || [];
          if(mode==="local" && !saving && !chosen && uk.downloads.length)pick("local");
          else if(mode==="local" && chosen && uk.downloads.length && !sources.some(g=>g.provider==="underkeel")){
            const group=choices().find(g=>g.provider==="underkeel");
            if(group){$("provider").add(new Option(group.name,String(sources.length)));sources.push(group);}
          }
        }).catch(()=>{});
      }
      document.documentElement.classList.toggle("xe-paused",s.paused);
      _syncTopBrainPill(r);
      const current=(r.choices||[]).find(c=>c.current && !c.missing);
      const configured=s.providers.find(p=>p.provider===s.current.provider);
      const active=s.paused?"off":(current?cloud(current):configured?.mode==="cloud")?"cloud":"local";
      pop.innerHTML='<div class="cp"><div class="cp-title"><strong>AI connection</strong><button data-pick="refresh">Refresh</button></div>'+
        '<div class="cp-modes" role="group" aria-label="AI connection">'+
        ["Cloud","Off","Local"].map(n=>'<button data-mode="'+n.toLowerCase()+'">'+n+'</button>').join("")+'</div>'+
        '<div data-pick="fields"><label><span data-pick="source"></span><select data-pick="provider"></select></label><label>Model<select data-pick="model"></select></label></div>'+
        '<p data-pick="note" role="status"></p><button data-pick="apply"></button>'+
        '<div class="cp-links"><button data-pick="models">Manage models</button><button data-pick="settings">Keys &amp; providers</button></div></div>';
      pop.querySelectorAll("[data-mode]").forEach(b=>b.onclick=()=>pick(b.dataset.mode));
      $("provider").onchange=providerChanged;
      $("apply").onclick=apply;
      $("refresh").onclick=open;
      $("models").onclick=()=>{close();window.openModelsPanel?.();};
      $("settings").onclick=()=>{close();openSettingsModal();};
      pick(active);
    } catch(error){
      if(ticket!==turn)return;
      pop.innerHTML='<div class="cp">Couldn’t check connections. <button data-pick="retry">Retry</button></div>';
      $("retry").onclick=open;
    }
  }
  if(pop){
    pop.addEventListener("keydown",ev=>{if(ev.key==="Escape"){ev.stopPropagation();close();trigger?.focus();}});
    new MutationObserver(()=>pill(modelSwitcher)).observe(document.documentElement,{attributes:true,attributeFilter:["class"]});
  }
  return {open,close,pill,visible};
})();


function toggleTopModelDeck(ev) {
  ev?.stopPropagation();
  if(connectionPicker.visible())connectionPicker.close();
  else connectionPicker.open();
}

document.addEventListener("click", (e) => {
  const pop = document.getElementById("topModelDeckPopover");
  const wrap = document.getElementById("topBrainWrap");
  if (pop && !pop.classList.contains("hidden") && wrap && !wrap.contains(e.target)) {
    connectionPicker.close();
  }
});

// Populate the top bar Loaded pill immediately on boot
if (document.readyState === "loading") {
  document.addEventListener("DOMContentLoaded", () => { loadModelSwitcher(); });
} else {
  setTimeout(() => { loadModelSwitcher(); }, 150);
}

async function loadModelSwitcher() {
  const containers = [
    document.getElementById("modelSwitcherPanel"),
  ].filter(Boolean);
  if (!modelSwitcher) {
    containers.forEach((p) => { if (!p.classList.contains("hidden")) p.innerHTML = `<div class="p-3 text-zinc-500">Checking loaded model…</div>`; });
  }
  const ctrl = new AbortController();
  const timer = setTimeout(() => ctrl.abort(), 12000);
  try {
    const res = await fetch("/api/models/quick", { signal: ctrl.signal });
    if (!res.ok) throw new Error(`HTTP ${res.status}`);
    modelSwitcher = await res.json();

  } catch (e) {
    if (!modelSwitcher) {
      containers.forEach((p) => {
        if (!p.classList.contains("hidden")) {
          p.innerHTML = `<div class="p-3 text-red-300 flex items-center justify-between gap-2"><span>Couldn't load models.</span><button onclick="loadModelSwitcher()" class="px-2 py-0.5 rounded bg-white/10 text-white text-[11px]">Retry</button></div>`;
        }
      });
      // If Underkeel was busy on boot, retry automatically in 5s so the top bar pill updates
      setTimeout(() => { if (!modelSwitcher) loadModelSwitcher(); }, 5000);
    }
    return;
  } finally {
    clearTimeout(timer);
  }
  renderModelSwitcher();
}

function filterModelSwitcher(val) {
  modelSwitcherQuery = String(val || "");
  renderModelSwitcher(true);
}

function selectModelSwitcherDevice(devId) {
  modelSwitcherDevice = devId || "this_computer";
  renderModelSwitcher(false);
}

function _startDeckProgress(label, engine, hadLoaded) {
  _stopDeckProgress();
  modelSwitcherLoading = {
    label,
    engine,
    stage: hadLoaded ? "Ejecting current model…" : `Loading ${label}…`,
    pct: 12,
  };
  renderModelSwitcher(false);
  const t0 = Date.now();
  _switcherProgressTimer = setInterval(() => {
    if (!modelSwitcherLoading) { _stopDeckProgress(); return; }
    const sec = (Date.now() - t0) / 1000;
    // Ease asymptotically toward 92% while the server finishes swapping weights.
    const nextPct = Math.min(92, Math.round(12 + 80 * (1 - Math.exp(-sec / 4.5))));
    let stage = modelSwitcherLoading.stage;
    if (hadLoaded && sec < 1.2) stage = "Ejecting current model…";
    else if (sec < 4.0) stage = `Loading ${label} into ${engine}…`;
    else if (sec < 10.0) stage = `Allocating memory for ${label}…`;
    else stage = `Still loading ${label} (${Math.round(sec)}s)…`;
    modelSwitcherLoading.pct = nextPct;
    modelSwitcherLoading.stage = stage;
    const bar = document.getElementById("deckProgressBar");
    const stg = document.getElementById("deckProgressStage");
    const pctEl = document.getElementById("deckProgressPct");
    if (bar) bar.style.width = `${nextPct}%`;
    if (stg) stg.textContent = stage;
    if (pctEl) pctEl.textContent = `${nextPct}%`;
    _syncTopBrainPill(modelSwitcher);
  }, 200);
}

function _finishDeckProgress(stageText) {
  _stopDeckProgress();
  if (modelSwitcherLoading) {
    modelSwitcherLoading.pct = 100;
    modelSwitcherLoading.stage = stageText || "Loaded!";
    const bar = document.getElementById("deckProgressBar");
    const stg = document.getElementById("deckProgressStage");
    const pctEl = document.getElementById("deckProgressPct");
    if (bar) bar.style.width = "100%";
    if (stg) stg.textContent = modelSwitcherLoading.stage;
    if (pctEl) pctEl.textContent = "100%";
  }
}

function _stopDeckProgress() {
  if (_switcherProgressTimer) {
    clearInterval(_switcherProgressTimer);
    _switcherProgressTimer = null;
  }
}

function _renderDeckSlot(r) {
  // 1. Actively switching / loading a tape
  if (modelSwitcherLoading) {
    const ld = modelSwitcherLoading;
    return `
      <div class="mb-2.5 p-2.5 rounded-lg bg-brand-500/10 border border-brand-400/25 space-y-1.5">
        <div class="flex items-center justify-between gap-2">
          <div class="flex items-center gap-2 min-w-0">
            <span class="size-2 rounded-full bg-brand-400 animate-pulse shrink-0"></span>
            <span class="text-[10px] uppercase tracking-wider font-semibold text-brand-300 shrink-0">Loading</span>
            <span class="text-[12.5px] font-semibold text-white truncate" title="${escapeHtml(ld.label)}">${escapeHtml(ld.label)}</span>
          </div>
          <span id="deckProgressPct" class="text-[11px] font-mono text-brand-200 shrink-0">${ld.pct}%</span>
        </div>
        <div class="w-full h-1.5 rounded-full bg-white/[0.08] overflow-hidden">
          <div id="deckProgressBar" class="h-full rounded-full bg-brand-400 transition-all duration-200" style="width:${ld.pct}%"></div>
        </div>
        <div id="deckProgressStage" class="text-[11px] text-zinc-400">${escapeHtml(ld.stage)}</div>
      </div>`;
  }

  // 2. Find what is actually loaded / answering right now (never show LOADED when nothing is loaded)
  const choices = r.choices || [];
  const brain = r.brain || {};
  const loadedRow = choices.find((c) => c.loaded && c.state === "answering")
    || choices.find((c) => c.loaded)
    || (brain.state === "ready" ? choices.find((c) => c.state === "answering") : null);
  const loadedName = loadedRow
    ? loadedRow.label
    : (brain.loaded_model || (brain.state === "ready" ? brain.answering_model : "") || "");
  const loadedProvider = loadedRow ? loadedRow.provider : (brain.provider || "");
  const loadedEngine = loadedRow ? (loadedRow.engine_label || loadedRow.group) : (brain.provider_label || brain.provider || "");
  const loadedDevice = loadedRow ? loadedRow.device_label : (brain.device || "");
  const loadedSize = loadedRow && loadedRow.size_gb ? `${loadedRow.size_gb} GB` : "";
  const isKeel = loadedRow && loadedRow.execution_path === "keel";

  if (loadedName) {
    const canEject = loadedProvider === "underkeel";
    return `
      <div class="mb-2.5 p-2.5 rounded-lg bg-emerald-500/[0.08] border border-emerald-400/25">
        <div class="flex items-center justify-between gap-2">
          <div class="flex items-center gap-2 min-w-0">
            <span class="size-2 rounded-full bg-emerald-400 shrink-0"></span>
            <span class="text-[10px] uppercase tracking-wider font-semibold text-emerald-300 shrink-0">Loaded</span>
            <span class="text-[13px] font-semibold text-white truncate" title="${escapeHtml(loadedName)}">${escapeHtml(loadedName)}</span>
          </div>
          ${canEject ? `<button onclick="ejectLoadedModel()" class="px-2 py-0.5 rounded bg-white/[0.06] hover:bg-red-500/20 text-[10.5px] text-zinc-300 hover:text-red-200 transition shrink-0" title="Unload model from memory">Eject</button>` : ""}
        </div>
        <div class="mt-1 pl-4 flex items-center gap-1.5 flex-wrap text-[11px] text-zinc-400">
          <span>${escapeHtml(loadedEngine)}</span>
          ${isKeel ? `<span class="px-1.5 py-0.2 rounded bg-violet-500/20 text-violet-300 text-[10px]">Keel</span>` : ""}
          ${loadedDevice ? `<span>· ${escapeHtml(loadedDevice)}</span>` : ""}
          ${loadedSize ? `<span>· ${escapeHtml(loadedSize)}</span>` : ""}
        </div>
        ${_VISION_HELPER_RE.test(String(loadedName)) ? `<div class="mt-1.5 pl-4 text-[10.5px] text-amber-200/90 leading-snug">Tip: this is a small vision helper. Pick a Chat &amp; Code model below — Xod reads screenshots automatically.</div>` : ""}
      </div>`;
  }

  // 3. Active cloud / custom model (no local RAM model needed)
  const curChoice = (r.choices || []).find((c) => c.current);
  const activeCloudModel = (curChoice && (curChoice.label || curChoice.model)) || r.current_model || brain.model || "";
  if (activeCloudModel) {
    const provLabel = brain.provider_label || brain.provider || (curChoice && curChoice.group) || "Cloud";
    return `
      <div class="mb-2.5 p-2.5 rounded-lg bg-emerald-500/[0.08] border border-emerald-500/25">
        <div class="flex items-center gap-2">
          <span class="size-2 rounded-full bg-emerald-400 shrink-0"></span>
          <span class="text-[11px] uppercase tracking-wider font-semibold text-emerald-300">Active model</span>
        </div>
        <div class="mt-1 pl-4 text-[12px] font-medium text-white truncate">${escapeHtml(activeCloudModel)}</div>
        <div class="mt-0.5 pl-4 text-[11px] text-zinc-400">${escapeHtml(provLabel)} · Ready to chat (pick a local model below to switch)</div>
      </div>`;
  }

  // 4. Empty deck — no model selected or loaded
  return `
    <div class="mb-2.5 p-2.5 rounded-lg bg-white/[0.03] border border-white/[0.08]">
      <div class="flex items-center gap-2">
        <span class="size-2 rounded-full bg-zinc-500 shrink-0"></span>
        <span class="text-[11px] uppercase tracking-wider font-semibold text-zinc-400">No model selected</span>
      </div>
      <div class="mt-1 pl-4 text-[11px] text-zinc-500">Pick a local or cloud model below to start chatting.</div>
    </div>`;
}

function renderModelSwitcher(keepFocus = false) {
  const r = modelSwitcher;
  _syncTopBrainPill(r);
  const targets = [
    document.getElementById("modelSwitcherPanel"),
  ].filter((el) => el && !el.classList.contains("hidden"));
  if (!targets.length || !r) return;
  const q = modelSwitcherQuery.trim().toLowerCase();
  const devices = (r.serving_devices || []).filter((d) => d && d.online !== false);
  const validDeviceIds = new Set(devices.map((d) => d.id));
  const selectedDevice = (modelSwitcherDevice && validDeviceIds.has(modelSwitcherDevice))
    ? modelSwitcherDevice
    : (r.active_device && validDeviceIds.has(r.active_device) ? r.active_device : "this_computer");
  const groups = {};
  const allEligible = (r.choices || []).filter((c) => c.current || !_EMBED_MODEL_RE.test(String(c.model || c.label || "")));
  const hasCloud = allEligible.some((c) => c.group === "Online");
  const hasFast = allEligible.some((c) => _classifyModel(c).cats.includes("fast"));
  const hasVision = allEligible.some((c) => _classifyModel(c).cats.includes("vision"));

  (r.choices || []).forEach((c, i) => {
    if (!c.current && _EMBED_MODEL_RE.test(String(c.model || c.label || ""))) return;
    const meta = _classifyModel(c);
    if (q) {
      const hay = `${c.label || ""} ${c.model || ""} ${c.provider || ""} ${c.group || ""} ${c.device_label || ""} ${meta.badge} ${meta.hint} ${c.group === "Online" ? "cloud" : "local"} ${(c.engines || []).map((e) => `${e.engine} ${e.model}`).join(" ")}`.toLowerCase();
      if (!hay.includes(q)) return;
    } else {
      if (modelSwitcherFilter !== "all" && !meta.cats.includes(modelSwitcherFilter)) return;
      if (devices.length > 0) {
        const cid = c.device_id || (c.group === "Online" ? "online" : "this_computer");
        if (selectedDevice === "this_computer") {
          if (cid !== "this_computer" && cid !== "online") return;
        } else if (cid !== selectedDevice) {
          return;
        }
      }
    }
    (groups[c.group] = groups[c.group] || []).push([c, i, meta]);
  });

  // One state vocabulary, driven by backend brain_state
  const stateBadge = (c) => c.state === "answering"
    ? `<span class="text-[10px] px-1.5 py-0.5 rounded bg-emerald-500/15 text-emerald-300 shrink-0">Loaded</span>`
    : c.state === "loaded"
      ? `<span class="text-[10px] px-1.5 py-0.5 rounded bg-white/[0.06] text-zinc-400 shrink-0">Loaded</span>`
      : c.state === "waiting"
        ? `<span class="text-[10px] px-1.5 py-0.5 rounded bg-amber-500/15 text-amber-300 shrink-0">Waiting</span>`
        : c.state === "blocked"
          ? `<span class="text-[10px] px-1.5 py-0.5 rounded bg-amber-500/15 text-amber-300 shrink-0">Needs memory</span>`
          : c.state === "pick"
            ? `<span class="text-[10px] px-1.5 py-0.5 rounded bg-brand-500/15 text-brand-300 shrink-0">Your pick</span>`
            : c.missing ? `<span class="text-[10px] px-1.5 py-0.5 rounded bg-amber-500/15 text-amber-300 shrink-0">Offline</span>` : "";

  const engineStrip = (c, i) => (c.engines && c.engines.length > 1) ? `
    <div class="flex items-center gap-1 pl-5 pr-2 pb-1.5">
      <span class="text-[10px] text-zinc-500">via</span>
      ${c.engines.map((e, j) => `<button onclick="useEngineChoice(${i}, ${j})" class="text-[10px] px-1.5 py-0.5 rounded ${e.provider === c.provider ? "bg-brand-500/20 text-brand-200" : "bg-white/[0.04] text-zinc-400 hover:text-white"}" title="${escapeHtml(e.model)}">${escapeHtml(e.engine)}${e.loaded ? " · loaded" : ""}</button>`).join("")}
    </div>` : "";

  // Clean model row with plain-English role badge + 1-line "what it's for" description
  const row = ([c, i, meta]) => {
    const m = meta || _classifyModel(c);
    const isLoaded = c.state === "answering" || c.loaded;
    const ukEngine = (c.engines || []).find((e) => e.provider === "underkeel");
    const primaryEngine = ukEngine ? "Underkeel" : (c.engine_label || c.group);
    const rtBadge = c.execution_path === "keel"
      ? `<span class="px-1.5 py-0.2 rounded bg-violet-500/20 text-violet-300 text-[9.5px] font-medium">Keel</span>`
      : c.runtime_label === "MLX"
        ? `<span class="px-1.5 py-0.2 rounded bg-sky-500/20 text-sky-300 text-[9.5px] font-medium">MLX</span>`
        : "";
    const quantBadge = c.quant
      ? `<span class="px-1 py-0.2 rounded bg-white/[0.06] text-zinc-400 text-[9.5px] font-mono">${escapeHtml(c.quant)}</span>`
      : "";
    const roleBadge = `<span class="px-1.5 py-0.2 rounded border text-[9.5px] font-medium shrink-0 ${m.badgeCls}">${escapeHtml(m.badge)}</span>`;
    const disabled = modelSwitcherBusy ? "opacity-60 pointer-events-none" : "";
    return `
    <div class="${disabled}">
      <button onclick="useModelChoice(${i})" class="w-full px-2.5 py-2 rounded-lg text-left transition ${c.state === "answering" ? "bg-emerald-500/[0.08] border border-emerald-400/20 text-white" : "border border-transparent text-zinc-200 hover:bg-surface-700/80"}">
        <div class="flex items-center gap-1.5">
          <span class="size-1.5 rounded-full shrink-0 ${c.state === "answering" ? "bg-emerald-400" : c.state === "waiting" || c.state === "blocked" || c.missing ? "bg-amber-400" : "bg-zinc-600"}"></span>
          <span class="flex-1 min-w-0 truncate font-medium text-[12.5px]" title="${escapeHtml(c.model)}">${escapeHtml(c.label)}</span>
          ${roleBadge}
          ${stateBadge(c)}
        </div>
        <div class="mt-0.5 pl-3 text-[11px] text-zinc-400 leading-snug">${escapeHtml(m.hint)}</div>
        ${fireworksRateLine(c)}
        <div class="mt-0.5 pl-3 flex items-center gap-1.5 flex-wrap text-[10px] text-zinc-500">
          <span>${escapeHtml(primaryEngine)}</span>
          ${rtBadge}
          ${quantBadge}
          ${c.size_gb ? `<span>· ${c.size_gb} GB</span>` : ""}
          ${c.device_label ? `<span>· ${escapeHtml(c.device_label)}</span>` : ""}
          ${!c.missing ? `<span class="ml-auto text-zinc-600">${isLoaded && c.current ? "Reload" : "Load"}</span>` : ""}
        </div>
      </button>
      ${engineStrip(c, i)}
    </div>`;
  };

  const keys = r.keys && !r.keys.readable ? `
    <div class="m-1 mb-2 p-2 rounded-lg bg-amber-500/10 text-amber-200 space-y-1.5">
      <div>Your saved API keys are safe, but macOS isn't letting Xod read them right now.</div>
      <button onclick="retryKeychain()" class="px-2 py-1 rounded-md bg-amber-500/20 hover:bg-amber-500/30 text-amber-100">Try again</button>
      <span class="text-amber-300/80">then choose <b>Always Allow</b></span>
    </div>` : "";

  const totalChoices = (r.choices || []).filter((c) => c.current || !_EMBED_MODEL_RE.test(String(c.model || c.label || ""))).length;
  const searchBox = (totalChoices > 6 || q) ? `
    <div class="pb-1.5">
      <input id="modelSwitcherSearch" type="text" value="${escapeHtml(modelSwitcherQuery)}"
             oninput="filterModelSwitcher(this.value)"
             placeholder="Filter models…"
             class="w-full bg-surface-950/70 border border-white/[0.08] rounded-lg px-2.5 py-1.5 text-[12px] text-white placeholder-zinc-500 focus:outline-none focus:border-brand-500" />
    </div>` : "";

  const deviceStrip = devices.length > 1 ? `
    <div class="pb-2 mb-1 flex items-center gap-1.5 flex-wrap border-b border-white/[0.05]">
      <span class="text-[10px] uppercase tracking-wider text-zinc-500">Serve from</span>
      ${devices.map((d) => {
        const active = d.id === selectedDevice;
        const sub = d.kind === "local" ? "local" : `${d.model_count || 0}`;
        return `<button onclick="selectModelSwitcherDevice('${escapeHtml(d.id)}')" class="text-[11px] px-2 py-0.5 rounded-md transition ${active ? "bg-brand-500/20 text-brand-200 border border-brand-400/30" : "bg-white/[0.04] text-zinc-400 hover:text-white border border-transparent"}" title="${escapeHtml(d.detail || "")}">${escapeHtml(d.label)} <span class="text-[10px] opacity-70">· ${escapeHtml(sub)}</span></button>`;
      }).join("")}
    </div>` : "";

  const fixedOrder = ["In use", "Underkeel", "Online", "Ollama", "LM Studio", "Built-in"];
  const order = [...fixedOrder, ...Object.keys(groups).filter((g) => !fixedOrder.includes(g))];
  const body = order.filter((g) => groups[g]).map((g) => `
    <div class="px-1 pt-2 pb-1 text-[10px] uppercase tracking-wider text-zinc-500">${g === "Online" ? "Cloud (API keys)" : fixedOrder.includes(g) ? g : g + " (network)"}</div>
    <div class="space-y-1">${groups[g].map(row).join("")}</div>`).join("") || `<div class="p-3 text-[12px] text-zinc-500">No models match "${escapeHtml(modelSwitcherQuery)}".</div>`;

  const filterChips = [
    ["chat", "Chat & Code"],
    ...(hasFast ? [["fast", "Fast"]] : []),
    ...(hasVision ? [["vision", "Vision"]] : []),
    ...(hasCloud ? [["cloud", "Cloud"]] : []),
    ["all", "All"],
  ];
  const filterBar = `
    <div class="pb-1.5 flex items-center gap-1 flex-wrap">
      ${filterChips.map(([id, lbl]) => {
        const on = !q && modelSwitcherFilter === id;
        return `<button type="button" onclick="selectModelSwitcherFilter('${id}')" class="text-[10.5px] px-2 py-0.5 rounded-md border transition ${on ? "bg-brand-500/20 text-brand-200 border-brand-400/35 font-medium" : "bg-white/[0.03] text-zinc-400 hover:text-zinc-200 border-white/[0.06]"}">${lbl}</button>`;
      }).join("")}
    </div>
    <div class="pb-1.5 px-0.5 text-[10.5px] text-zinc-500">Screenshots &amp; images are read automatically — just pick your main brain below.</div>`;

  const html = _renderDeckSlot(r) + deviceStrip + searchBox + filterBar + keys + `<div class="max-h-64 overflow-y-auto space-y-1">${body}</div>` + `
    <div class="mt-2 pt-2 border-t border-white/[0.05] flex flex-wrap items-center justify-between gap-2 px-1 pb-0.5 text-[11.5px] text-zinc-400">
      <button onclick="document.getElementById('topModelDeckPopover')?.classList.add('hidden'); if(window.openModelsPanel) openModelsPanel();" class="text-brand-300 hover:text-brand-200 font-medium">All models &amp; Local AI →</button>
      <button onclick="document.getElementById('topModelDeckPopover')?.classList.add('hidden'); openSettingsModal()" class="hover:text-white">Keys &amp; providers</button>
    </div>`;
  targets.forEach((p) => { p.innerHTML = html; });
  if (keepFocus) {
    const inp = targets[0] && targets[0].querySelector("#modelSwitcherSearch");
    if (inp) { inp.focus(); inp.setSelectionRange(inp.value.length, inp.value.length); }
  }
}

async function ejectLoadedModel() {
  if (modelSwitcherBusy) return;
  modelSwitcherBusy = true;
  _startDeckProgress("Unloading…", "Underkeel", true);
  if (modelSwitcherLoading) modelSwitcherLoading.stage = "Ejecting model from memory…";
  try {
    const res = await (await fetch("/api/underkeel/unload", { method: "POST" })).json();
    _finishDeckProgress("Ejected — no model loaded");
    showToast(res.message || "Model unloaded.");
    if (typeof loadConfig === "function") await loadConfig(); else await updateLMStudioUI();
    await new Promise((r) => setTimeout(r, 350));
    modelSwitcherLoading = null;
    await loadModelSwitcher();
  } catch (e) {
    _stopDeckProgress();
    modelSwitcherLoading = null;
    showToast("Couldn't unload model.");
    renderModelSwitcher(false);
  } finally {
    modelSwitcherBusy = false;
  }
}

async function _loadAndSwitch(provider, model, label, engineName, baseUrl) {
  const hadLoaded = (modelSwitcher && modelSwitcher.choices || []).some((x) => x.state === "answering" || x.loaded);
  modelSwitcherBusy = true;
  _startDeckProgress(label, engineName || provider, hadLoaded);
  try {
    const res = await (await fetch("/api/setup/choose", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ provider, model, base_url: baseUrl || undefined }),
    })).json();
    if (!res.success) {
      _stopDeckProgress();
      modelSwitcherLoading = null;
      showToast(res.error || "Couldn't switch.");
      renderModelSwitcher(false);
      return;
    }
    if (res.warning) {
      _stopDeckProgress();
      modelSwitcherLoading = null;
      showToast(res.warning);
    } else {
      _finishDeckProgress(`Loaded ${label}`);
      showToast((res.load && res.load.message) || `Loaded ${label}`);
      await new Promise((r) => setTimeout(r, 350));
      modelSwitcherLoading = null;
    }
    if (typeof loadConfig === "function") await loadConfig(); else await updateLMStudioUI();
    await loadModelSwitcher();
  } catch (e) {
    _stopDeckProgress();
    modelSwitcherLoading = null;
    showToast("Couldn't switch model.");
    renderModelSwitcher(false);
  } finally {
    modelSwitcherBusy = false;
  }
}

async function useModelChoice(i) {
  if (modelSwitcherBusy) return;
  const c = modelSwitcher && modelSwitcher.choices && modelSwitcher.choices[i];
  if (!c || c.missing) return;
  // Clicking the model name always prioritizes Underkeel when available;
  // users can still click the other engine pill ("via LM Studio" / "via Ollama") to reload on that engine.
  const uk = (c.engines || []).find((e) => e.provider === "underkeel");
  const provider = uk ? "underkeel" : c.provider;
  const model = uk ? uk.model : c.model;
  const engineName = uk ? "Underkeel" : (c.engine_label || c.group || c.provider);
  await _loadAndSwitch(provider, model, c.label, engineName, uk ? "" : c.base_url);
}

async function useEngineChoice(i, j) {
  if (modelSwitcherBusy) return;
  const c = modelSwitcher && modelSwitcher.choices && modelSwitcher.choices[i];
  const e = c && c.engines && c.engines[j];
  if (!e) return;
  await _loadAndSwitch(e.provider, e.model, c.label, e.engine || e.provider, "");
}

async function retryKeychain() {
  showToast("Asking macOS for your saved keys…");
  const r = await (await fetch("/api/secrets/retry", { method: "POST" })).json();
  if (r.readable) { showToast("Saved keys are back."); modelSwitcher = null; await loadModelSwitcher(); }
  else showToast("Still waiting — choose Always Allow on the macOS prompt.");
}

// ---------- Composer Model + Thinking Level Picker (Google-style) ----------
let composerThinkingLevel = "medium";

function _thinkingTitle(lvl) {
  return lvl === "low" ? "Low" : lvl === "high" ? "High" : "Medium";
}

function syncComposerModelPill(r) {
  const data = r || modelSwitcher;
  const lbl = document.getElementById("composerModelLabel");
  const thk = document.getElementById("composerThinkingLabel");
  if (thk) thk.textContent = _thinkingTitle(composerThinkingLevel);
  if (!lbl || !data) return;
  const choices = data.choices || [];
  const brain = data.brain || {};
  const active = choices.find((c) => c.current) || choices.find((c) => c.loaded && c.state === "answering") || choices.find((c) => c.loaded);
  const name = (active && (active.label || active.model)) || brain.loaded_model || brain.answering_model || data.current_model || brain.model || "Pick a model";
  lbl.textContent = name;
}

async function loadComposerThinkingLevel() {
  try {
    const res = await fetch("/api/thinking-level").then((x) => x.json());
    if (res && res.level) {
      composerThinkingLevel = res.level;
      syncComposerModelPill();
      renderComposerModelMenu();
    }
  } catch (_) {}
}

window.setComposerThinkingLevel = async function setComposerThinkingLevel(lvl) {
  composerThinkingLevel = lvl;
  syncComposerModelPill();
  renderComposerModelMenu();
  try {
    const res = await fetch("/api/thinking-level", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ level: lvl }),
    }).then((x) => x.json());
    if (res && res.level) composerThinkingLevel = res.level;
    syncComposerModelPill();
    renderComposerModelMenu();
    if (typeof showToast === "function") showToast(`Thinking level: ${_thinkingTitle(composerThinkingLevel)}`);
  } catch (_) {}
};

function renderComposerModelMenu() {
  const menu = document.getElementById("composerModelMenu");
  if (!menu || menu.classList.contains("hidden")) return;
  const r = modelSwitcher;
  const choices = (r && r.choices) ? r.choices.filter((c) => c.current || !_EMBED_MODEL_RE.test(String(c.model || c.label || ""))) : [];
  const thinkRow = `
    <div class="px-2 pt-1 pb-2 mb-1.5 border-b border-white/[0.08]">
      <div class="flex items-center justify-between mb-1.5">
        <span class="text-[11px] font-semibold text-zinc-400">Thinking level</span>
        <span class="text-[11px] text-zinc-500">${_thinkingTitle(composerThinkingLevel)}</span>
      </div>
      <div class="grid grid-cols-3 gap-1 p-0.5 rounded-lg bg-surface-950/80 border border-white/[0.06]">
        ${[["low", "Low"], ["medium", "Medium"], ["high", "High"]].map(([k, txt]) => `
          <button type="button" onclick="setComposerThinkingLevel('${k}')" class="px-2 py-1 rounded-md text-[11.5px] font-medium transition-colors ${
            composerThinkingLevel === k
              ? "bg-brand-500 text-surface-900 font-semibold"
              : "text-zinc-300 hover:bg-white/[0.06]"
          }">${txt}</button>
        `).join("")}
      </div>
    </div>`;

  const rows = choices.map((c) => {
    const idx = (r.choices || []).indexOf(c);
    const active = !!c.current;
    const isCloud = c.group === "Online" || c.provider === "custom" || c.provider === "openai" || c.provider === "anthropic" || c.provider === "gemini" || c.provider === "fireworks" || c.provider === "openrouter" || c.provider === "groq";
    const sub = c.runtime_label || c.engine_label || c.provider_label || c.group || "";
    const icon = isCloud ? "sparkles" : "cpu";
    const iconCol = isCloud ? "text-brand-400" : "text-cyan-400";
    return `
      <button type="button" onclick="useModelChoice(${idx});document.getElementById('composerModelMenu').classList.add('hidden');"
        class="w-full flex items-center gap-2.5 px-2.5 py-2 rounded-xl text-left transition-colors ${active ? "bg-white/[0.08]" : "hover:bg-white/[0.05]"}">
        <i data-lucide="${icon}" class="size-3.5 ${iconCol} shrink-0"></i>
        <span class="flex-1 min-w-0">
          <span class="block text-[12.5px] font-medium text-white truncate">${escapeHtml(c.label || c.model)}</span>
          ${fireworksRateLine(c)}
          ${sub ? `<span class="block text-[10.5px] text-zinc-400 truncate">${escapeHtml(sub)}${c.loaded ? " · loaded" : ""}</span>` : ""}
        </span>
        ${active ? `<i data-lucide="check" class="size-3.5 text-brand-400 shrink-0"></i>` : `<i data-lucide="chevron-right" class="size-3 text-zinc-600 shrink-0"></i>`}
      </button>`;
  }).join("");

  menu.innerHTML = `
    <div class="px-2.5 pt-1 pb-1.5 text-[11px] font-semibold text-zinc-400">Model</div>
    ${thinkRow}
    <div class="space-y-0.5 max-h-[38vh] overflow-y-auto">
      ${rows || `<div class="px-2.5 py-3 text-[11.5px] text-zinc-500">Loading models…</div>`}
    </div>
    <div class="mt-1.5 pt-1.5 border-t border-white/[0.08] space-y-0.5">
      <button type="button" onclick="document.getElementById('composerModelMenu').classList.add('hidden');if(window.openSettingsTab) openSettingsTab('models');"
        class="w-full flex items-center justify-between px-2.5 py-1.5 rounded-lg text-[11.5px] text-zinc-300 hover:bg-white/[0.06] transition-colors">
        <span class="flex items-center gap-2"><i data-lucide="sliders-horizontal" class="size-3.5 text-zinc-400"></i>Manage models &amp; keys</span>
        <i data-lucide="chevron-right" class="size-3 text-zinc-500"></i>
      </button>
    </div>`;
  if (window.lucide) lucide.createIcons();
}

window.toggleComposerModelMenu = function toggleComposerModelMenu(ev) {
  if (document.documentElement.classList.contains("xe-paused")) {
    ev?.stopPropagation();
    window.openSettingsPanel();
    return;
  }
  if (ev && ev.stopPropagation) ev.stopPropagation();
  const menu = document.getElementById("composerModelMenu");
  if (!menu) return;
  const opening = menu.classList.contains("hidden");
  menu.classList.toggle("hidden");
  if (opening) {
    renderComposerModelMenu();
    loadModelSwitcher().then(() => {
      syncComposerModelPill();
      renderComposerModelMenu();
    });
  }
};

document.addEventListener("click", (e) => {
  const wrap = document.getElementById("composerModelWrap");
  const menu = document.getElementById("composerModelMenu");
  if (wrap && menu && !wrap.contains(e.target)) menu.classList.add("hidden");
});

const _origSyncTopBrainPill = _syncTopBrainPill;
_syncTopBrainPill = function (r) {
  _origSyncTopBrainPill(r);
  connectionPicker.pill(r);
  syncComposerModelPill(r);
};

loadComposerThinkingLevel();

function fireworksRateLine(choice) {
  if (choice.provider !== "fireworks") return "";
  const terms = choice.rate_note || "Price and uncensored status unverified";
  return '<span class="block text-[11px] leading-snug whitespace-normal text-zinc-300">' +
    escapeHtml(terms) + '</span>';
}
