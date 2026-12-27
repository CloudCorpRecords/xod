(() => {
  "use strict";
  const root = document.getElementById("engineControl");
  if (!root) return;
  const $ = name => root.querySelector('[data-xe="' + name + '"]');
  const modes = [["underkeel","Underkeel","cpu"],["local","Local","monitor"],["cloud","Cloud","cloud"],["off","Off","power"]];
  const endpoint = "/api/inference/control";
  let state, mode, busy = false, serial = 0;
  root.innerHTML = `
    <div class="xe-heading"><strong>AI engine</strong><span data-xe="badge">Checking…</span></div>
    <p data-xe="current"></p>
    <div class="xe-modes" role="group" aria-label="Choose an inference mode">
      ${modes.map(([id, title, icon]) => '<button type="button" data-mode="'+id+'"><i data-lucide="'+icon+'"></i>'+title+'</button>').join("")}
    </div>
    <div data-xe="editor" hidden>
      <div data-xe="fields">
        <label data-xe="providers">Provider<select data-xe="provider"></select></label>
        <label data-xe="servers">Saved endpoint<select data-xe="server"></select></label>
        <label data-xe="address">Local endpoint<input data-xe="url" type="url" spellcheck="false" placeholder="http://localhost:8080/v1"></label>
        <label data-xe="models">Model<input data-xe="model" list="xeModels" placeholder="Enter a model ID" autocomplete="off" spellcheck="false"></label>
        <datalist id="xeModels"></datalist>
        <details data-xe="storage" hidden>
          <summary>Already downloaded models?</summary>
          <label>Underkeel model folder<input data-xe="folder" placeholder="Full folder path or blank for default" spellcheck="false"></label>
          <div class="xe-actions"><button type="button" data-xe="scan">Save and scan folder</button></div>
          <p data-xe="folderNote"></p>
        </details>
      </div>
      <p data-xe="hint"></p>
      <div class="xe-actions">
        <button type="button" data-xe="apply" class="xe-primary">Use model</button>
        <button type="button" data-xe="cancel">Cancel</button>
      </div>
    </div>
    <div data-xe="shortcuts" class="xe-actions">
      <button type="button" data-xe="resume" class="xe-primary" hidden>Resume</button>
      <button type="button" data-xe="test">Test connection</button>
      <button type="button" data-xe="catalog">All models</button>
    </div>
    <p data-xe="message" role="status" aria-live="polite"></p>
    <details data-xe="details">
      <summary>Engine &amp; worker details</summary>
      <dl data-xe="metrics"></dl>
      <label class="xe-check"><input type="checkbox" data-xe="fixed"> Use one model for chat and workers</label>
      <p>Quick switches turn this on. Turn it off to use tier routing and automatic fallback.</p>
      <label>During a cloud outage
        <select data-xe="backup">
          <option value="off">No backup</option>
          <option value="underkeel">Verify only · Underkeel</option>
          <option value="local">Verify only · local server</option>
          <option value="continue_underkeel">Continue work · Underkeel</option>
          <option value="continue_local">Continue work · local server</option>
        </select>
      </label>
      <label class="xe-check" data-xe="draftOption" hidden><input type="checkbox" data-xe="drafts"> Include unsubmitted browser drafts</label>
      <p data-xe="backupNote"></p>
      <label class="xe-check"><input type="checkbox" data-xe="same"> Allow workers on the same model</label>
      <p data-xe="workerNote"></p>
      <div class="xe-actions">
        <button type="button" data-xe="health">Health &amp; self-edit</button>
        <button type="button" data-xe="team">Worker settings</button>
        <button type="button" data-xe="advanced">Model settings</button>
      </div>
      <p>In chat, use /engine status, /engine check or /engine repair. Repair checks for stalled tasks and frozen media services.</p>
    </details>`;
  const buttons = [...root.querySelectorAll("[data-mode]")];
  const note = (msg="", error=false) => {
    $("message").textContent = msg;
    $("message").classList.toggle("xe-error", error);
  };
  async function request(url, body) {
    const res = await fetch(url, body ? {method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify(body)} : {cache:"no-store"});
    if (!res.ok) throw new Error("Xod could not complete this request ("+res.status+"). Try again.");
    const data = await res.json();
    if (data.success === false) throw new Error(data.error || "Check the model and server.");
    return data;
  }
  const current = () => state.providers.find(p => p.provider === state.current.provider);
  const selected = () => state.providers.find(p => p.provider === $("provider").value);
  const options = (el, entries) => el.replaceChildren(...entries.map(([text,value]) => new Option(text,value)));
  function mark() {
    buttons.forEach(b => b.setAttribute("aria-pressed", String(b.dataset.mode === mode)));
  }
  function display() {
    serial++;
    const p = current();
    mode = state.paused ? "off" : p?.mode === "server" ? "cloud" : p?.mode;
    mark();
    $("editor").hidden = true;
    $("shortcuts").hidden = false;
    $("resume").hidden = !state.paused;
    $("test").hidden = state.paused;
    $("resume").textContent = "Resume " + (p?.label || "AI");
    $("fixed").checked=state.fixed;
    const backup=state.verification_backup || {};
    $("backup").value=backup.provider ? (backup.continue_work ? "continue_" : "")+backup.provider : "off";
    $("draftOption").hidden=!backup.continue_work;
    $("drafts").checked=!!backup.drafts;
    $("backupNote").textContent=backup.active
      ? backup.continue_work
        ? "After cloud retries, "+backup.model+" can use the worker history and tools to continue locally. Approval rules still apply."+
          (backup.drafts ? " Draft recovery shares field data with this model and only fills verified blanks." : "")
        : "After cloud retries, "+backup.model+" can check the same results locally without rerunning tools."
      : (backup.provider ? "Backup inactive. " : "")+"Choose a cloud model, allow local inference and turn off single-model routing to enable this.";
    $("same").checked=state.same_model;
    $("same").disabled=state.team_enabled===false;
    $("workerNote").textContent=state.team_enabled===false ? "Enable the team in Worker settings first." :
      "Independent tasks can share one model. Extra cloud calls may cost more.";
    $("badge").textContent = state.paused ? "Approvals only" : state.automatic ? "Auto model" : "Selected";
    $("badge").classList.toggle("xe-off",state.paused);
    $("current").textContent = state.paused ? "Xod AI is off. Your approval rules still work." :
      (p?.label || state.current.provider) + " · " + state.current.model.split("/").pop();
    const rows = [
      ["Saved provider", p?.label || state.current.provider], ["Model", state.current.model],
      ["Endpoint", state.current.base_url || "Managed by Xod"],
      ["Local inference", state.local_allowed ? "Allowed" : "Off"],
      ["Underkeel", state.managed ? "Running under Xod" : state.installed ? "Installed" : "External or unavailable"],
      ["Worker limit", state.workers], ["Same-model workers",state.same_model ? "Allowed" : "Off"],
      ["Muse approvals",state.muse], ["Grokbot Turbo",state.grok_turbo ? "On" : "Off"]
    ];
    $("metrics").replaceChildren(...rows.flatMap(([name,value]) => ["dt","dd"].map((tag,i) => {
      const el=document.createElement(tag); el.textContent=i ? value : name; return el;
    })));
    document.documentElement.classList.toggle("xe-paused", state.paused);
    if (window.syncComposerModelPill) window.syncComposerModelPill();
  }
  async function refresh() {
    const token = ++serial;
    try {
      const result = await request(endpoint);
      if (token !== serial) return;
      state = result;
      display();
    } catch(e) { note(e.message,true); }
  }
  function open(target) {
    closeSettingsPanel();
    if (target === "advanced") {
      const provider = selected();
      if (provider && !$("editor").hidden && mode !== "off") {
        window.xodProviderDraft = provider.provider;
      }
      openSettingsTab("models");
    } else if (target === "health") openHealthPanel();
    else if (target === "catalog") openModelsPanel();
    else openAgentPanel("team");
  }
  async function editProvider() {
    const token = ++serial;
    const p=selected();
    if (!p) return;
    note();
    $("model").value=p.model;
    $("url").value=p.base_url;
    $("address").hidden=p.provider !== "local";
    $("storage").hidden=p.provider!=="underkeel" || !state.installed;
    $("folder").value=state.models_folder || "";
    $("folder").disabled=$("scan").disabled=!!state.folder_override;
    $("folderNote").textContent=state.folder_override ? "Set by UNDERKEEL_MODELS for this session." : "Stop Underkeel before changing the folder.";
    $("servers").hidden=p.provider !== "custom";
    $("models").hidden=false;
    $("apply").disabled=false;
    $("apply").dataset.action="select";
    $("apply").textContent="Use " + p.label;
    options(root.querySelector("datalist"),[]);
    if (p.provider === "custom") {
      options($("server"), state.servers.map(s=>[s.name,s.url]));
      if(state.servers.some(s=>s.url === p.base_url)) $("server").value=p.base_url;
      $("hint").textContent="Requests go to your saved server. Check its location before sending private data.";
      if (!state.servers.length) {
        $("models").hidden=true;
        $("hint").textContent="Add an OpenAI-compatible server, then choose its model.";
        $("apply").dataset.action="catalog";
        $("apply").textContent="Add server";
      }
    } else if (p.ready === false) {
      $("hint").textContent="Connect your " + p.label + " key in Model settings first.";
      $("apply").dataset.action="advanced";
      $("apply").textContent="Connect " + p.label;
    } else if (p.provider === "underkeel") {
      $("hint").textContent="Looking for downloaded models…";
      $("apply").disabled=true;
      try {
        const result=await request("/api/inference/underkeel/models");
        if (token!==serial) return;
        const models=result.models;
        options(root.querySelector("datalist"),models.map(id=>[id,id]));
        if(models.length) {
          $("model").value=models.includes(p.model) ? p.model : models[0];
          $("hint").textContent="Runs on this computer. Xod will load the selected model.";
          $("apply").textContent="Start Underkeel";
        } else if(state.installed) {
          $("models").hidden=true;
          $("hint").textContent="No models installed. Download Qwen3 0.6B for a lightweight first test. You can choose a larger model later.";
          $("apply").dataset.action="download";
          $("apply").textContent="Download · 0.64 GB";
        } else {
          $("hint").textContent="Start Underkeel or install it on this device, then check again.";
          $("apply").dataset.action="catalog";
          $("apply").textContent="Model options";
        }
        $("apply").disabled=false;
      } catch(e) { if(token===serial) note(e.message,true); }
    } else {
      $("hint").textContent=mode==="local" ? "Use a model installed on this computer for chat and workers." : "Use this model for chat and workers. API charges may apply.";
    }
  }
  function pick(id) {
    if (!state || busy) return;
    serial++;
    mode=id; mark(); note();
    $("editor").hidden=false;
    $("shortcuts").hidden=true;
    $("fields").hidden=id==="off";
    $("providers").hidden=id==="underkeel";
    if(id==="off") {
      $("hint").textContent="Pause new Xod AI requests. Existing work may finish. Keep your keys, saved model and approval settings.";
      $("apply").textContent="Use approvals only";
      $("apply").dataset.action="off";
      $("apply").disabled=false;
      return;
    }
    const list=state.providers.filter(p=>p.mode===mode || (mode==="cloud" && p.mode==="server"));
    options($("provider"),list.map(p=>[p.label+(p.ready===false?" · key needed":""),p.provider]));
    const best=list.find(p=>p.provider===state.current.provider) || list.find(p=>p.saved && p.ready!==false) || list.find(p=>p.ready);
    if(best) $("provider").value=best.provider;
    editProvider();
  }
  async function perform(action) {
    if (busy || !state) return;
    if (action==="advanced" || action==="catalog") return open(action);
    let body={action};
    if(action==="verification_backup") {
      body.provider=$("backup").value;
      if($("drafts").checked) body.provider=body.provider.replace(/^continue_/, "drafts_");
    }
    if(action==="select") {
      const p=selected();
      body={action, provider:p.provider, model:$("model").value.trim(),
        base_url:p.provider==="custom"?$("server").value:$("url").value.trim()};
      if(!body.model) return note("Enter a model ID.",true);
    }
    busy=true;
    root.setAttribute("aria-busy","true");
    const controls=[...root.querySelectorAll("button,input,select")].filter(el=>!el.disabled);
    controls.forEach(b=>b.disabled=true);
    note(action==="test"?"Sending a short test…":action==="download"?"Downloading Qwen3. Keep Xod open…":"Applying…");
    try {
      if(action==="folder") {
        const r=await request("/api/inference/underkeel/folder",{folder:$("folder").value});
        state.models_folder=r.folder;
        await editProvider();
      } else if(action==="test") {
        const test=await request("/api/setup/test",{});
        note("Verified " + test.provider + " · " + test.seconds + " s");
      } else if(action==="download") {
        await request("/api/inference/underkeel/starter",body);
        await editProvider();
        note("Downloaded. Select Start Underkeel when ready.");
      } else {
        const r=await request(endpoint,body);
        await refresh();
        note(r.warning || r.message, !!r.warning);
        if(action==="select") await request("/api/setup/complete",{});
        if(window.loadConfig) window.loadConfig();
      }
    } catch(e) { display(); $("fixed").checked=state.fixed; $("same").checked=state.same_model; note(e.message,true); }
    finally {
      busy=false; root.removeAttribute("aria-busy");
      controls.forEach(b=>b.disabled=false);
    }
  }
  buttons.forEach(b=>b.onclick=()=>pick(b.dataset.mode));
  $("provider").onchange=editProvider;
  $("scan").onclick=()=>perform("folder");
  $("backup").onchange=()=>{ $("drafts").checked=false; perform("verification_backup"); };
  $("drafts").onchange=()=>perform("verification_backup");
  $("same").onchange=()=>perform($("same").checked ? "allow_same_model" : "disable_same_model");
  $("fixed").onchange=()=>perform($("fixed").checked ? "fixed" : "flexible");
  $("server").onchange=()=>{$("model").value="";};
  $("apply").onclick=()=>perform($("apply").dataset.action);
  $("cancel").onclick=()=>{display();note();};
  $("resume").onclick=()=>perform("resume");
  $("test").onclick=()=>perform("test");
  $("test").title="Sends a short prompt to the selected model. Cloud charges may apply.";
  for(const dest of ["catalog","health","advanced","team"]) $(dest).onclick=()=>open(dest);
  window.XodEngine={refresh:()=>{if(!busy){ note(); return refresh(); }}};
})();
