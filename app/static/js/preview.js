// The coding preview workbench: live preview for websites, dev servers (localhost:3000/5173/...),
// web apps, and games Xod builds — with Desktop/Tablet/Mobile viewports, URL bar, live file editor,
// and console + one-click "Ask Xod to fix".
// Backend: services/previews.py (sandboxed serving + headless check), agent/builder.py (the builder).
(() => {
  const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
  const store = {
    get: (k, d) => { try { return JSON.parse(localStorage.getItem(k)) ?? d; } catch (e) { return d; } },
    set: (k, v) => { try { localStorage.setItem(k, JSON.stringify(v)); } catch (e) {} },
  };
  const SANDBOX = "allow-scripts allow-pointer-lock allow-modals allow-forms allow-popups allow-downloads allow-same-origin";
  const S = {
    app: null,
    tab: "preview",
    logs: [],
    errors: 0,
    open: false,
    building: false,
    viewport: "desktop", // "desktop" | "tablet" | "phone"
    expanded: false,
    file: null,
    fileText: "",
    editing: false,
    reloadTimer: 0,
  };

  function normalizeUrl(raw) {
    const s = String(raw || "").trim();
    if (!s) return "";
    if (/^https?:\/\//i.test(s) || s.startsWith("/")) return s;
    if (/^(localhost|127\.0\.0\.1|0\.0\.0\.0)(:\d+)?(\/|$)/i.test(s)) return `http://${s}`;
    return `https://${s}`;
  }

  // ------------------------------------------------------------------ the pane
  function pane() {
    let el = document.getElementById("previewPane");
    if (el) return el;
    const host = document.querySelector("main")?.parentElement;
    if (!host) return null;
    el = document.createElement("aside");
    el.id = "previewPane";
    el.className = "preview-pane hidden";
    el.style.setProperty("--pv-w", `${store.get("xod_preview_w", 48)}%`);
    el.innerHTML = `
      <div class="pv-grip" title="Drag to resize"></div>
      <div class="pv-head">
        <div class="pv-title">
          <i data-lucide="code-2" class="size-4 text-brand-400 shrink-0"></i>
          <span data-pv="title">Workbench</span>
          <span class="pv-state" data-pv="state"></span>
        </div>
        <div class="pv-actions">
          <button data-act="reload" title="Reload preview"><i data-lucide="rotate-cw" class="size-3.5"></i></button>
          <div class="pv-more-wrap">
            <button data-act="more" title="Viewport, check &amp; options"><i data-lucide="ellipsis" class="size-3.5"></i></button>
            <div class="pv-more-menu hidden" data-pv="moremenu">
              <div class="pv-more-row">
                <span class="pv-more-lbl">Size</span>
                <div class="pv-vp-group" role="group" aria-label="Viewport size">
                  <button data-vp="desktop" class="on" title="Desktop"><i data-lucide="monitor" class="size-3.5"></i></button>
                  <button data-vp="tablet" title="Tablet (768px)"><i data-lucide="tablet" class="size-3.5"></i></button>
                  <button data-vp="phone" title="Mobile (390px)"><i data-lucide="smartphone" class="size-3.5"></i></button>
                </div>
              </div>
              <button data-act="check" class="pv-more-item"><i data-lucide="bug-play" class="size-3.5"></i><span>Check for errors</span></button>
              <button data-act="expand" class="pv-more-item"><i data-lucide="maximize-2" class="size-3.5"></i><span>Expand / split width</span></button>
              <button data-act="external" class="pv-more-item"><i data-lucide="external-link" class="size-3.5"></i><span>Open in new window</span></button>
            </div>
          </div>
          <button data-act="close" title="Close preview"><i data-lucide="x" class="size-3.5"></i></button>
        </div>
      </div>
      <div class="pv-subbar">
        <div class="pv-tabs">
          <button data-tab="preview" class="on"><i data-lucide="play" class="size-3"></i>Preview</button>
          <button data-tab="files"><i data-lucide="folder-tree" class="size-3"></i>Files</button>
          <button data-tab="console"><i data-lucide="terminal" class="size-3"></i>Console <span class="pv-badge hidden" data-pv="badge"></span></button>
        </div>
        <form class="pv-urlbar" data-pv="urlform">
          <i data-lucide="globe" class="size-3 text-zinc-500 shrink-0"></i>
          <input data-pv="url" type="text" placeholder="localhost:3000 or URL…" autocomplete="off" spellcheck="false" />
        </form>
      </div>
      <div class="pv-body">
        <div data-panel="preview" class="pv-stage">
          <div class="pv-frame-wrap" data-pv="wrap"></div>
          <div class="pv-building hidden" data-pv="building"><div class="pv-spinner"></div><p data-pv="buildmsg">Building…</p></div>
        </div>
        <div data-panel="files" class="pv-files hidden">
          <div class="pv-filelist" data-pv="files"></div>
          <div class="pv-editor-col">
            <div class="pv-code-bar hidden" data-pv="codebar">
              <span class="pv-code-name" data-pv="codename"></span>
              <div class="pv-code-acts">
                <button data-act="copycode" title="Copy file contents">Copy</button>
                <button data-act="askfile" title="Ask Xod to edit this file">Ask Xod</button>
                <button data-act="editfile" data-pv="editbtn" title="Edit file inline">Edit</button>
                <button data-act="savefile" data-pv="savebtn" class="pv-save-btn hidden" title="Save & reload (Cmd+S)">Save</button>
              </div>
            </div>
            <pre class="pv-code" data-pv="code"></pre>
            <textarea class="pv-textarea hidden" data-pv="editor" spellcheck="false"></textarea>
          </div>
        </div>
        <div data-panel="console" class="pv-console hidden">
          <div class="pv-console-bar">
            <button data-act="clear">Clear</button>
            <button data-act="fix" class="pv-fix hidden"><i data-lucide="wand-sparkles" class="size-3"></i>Ask Xod to fix these</button>
          </div>
          <div class="pv-logs" data-pv="logs"></div>
        </div>
      </div>`;
    host.appendChild(el);
    el.addEventListener("click", onClick);
    el.querySelector('[data-pv="urlform"]').addEventListener("submit", (e) => {
      e.preventDefault();
      const raw = $("url")?.value || "";
      const url = normalizeUrl(raw);
      if (!url) return;
      open({ url, title: url.replace(/^https?:\/\//, "").slice(0, 32), root: null, path: null }, { focusTab: "preview" });
      load();
    });
    el.querySelector('[data-pv="editor"]').addEventListener("keydown", (e) => {
      if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === "s") {
        e.preventDefault();
        saveCurrentFile();
      }
    });
    grip(el.querySelector(".pv-grip"), el);
    if (window.lucide) lucide.createIcons();
    return el;
  }
  const $ = (k) => pane()?.querySelector(`[data-pv="${k}"]`);

  function grip(handle, el) {
    handle.addEventListener("pointerdown", (e) => {
      e.preventDefault();
      handle.setPointerCapture(e.pointerId);
      const host = el.parentElement.getBoundingClientRect();
      el.classList.add("pv-dragging");
      const move = (ev) => {
        const pct = Math.min(78, Math.max(25, ((host.right - ev.clientX) / host.width) * 100));
        el.style.setProperty("--pv-w", `${pct}%`);
      };
      const up = () => {
        el.classList.remove("pv-dragging");
        S.expanded = false;
        store.set("xod_preview_w", parseFloat(el.style.getPropertyValue("--pv-w")));
        handle.removeEventListener("pointermove", move);
      };
      handle.addEventListener("pointermove", move);
      handle.addEventListener("pointerup", up, { once: true });
    });
  }

  function setViewport(vp) {
    S.viewport = vp;
    const el = pane();
    if (!el) return;
    el.classList.toggle("pv-phone", vp === "phone");
    el.classList.toggle("pv-tablet", vp === "tablet");
    el.querySelectorAll("[data-vp]").forEach((b) => b.classList.toggle("on", b.dataset.vp === vp));
  }

  function onClick(e) {
    const vp = e.target.closest("[data-vp]");
    if (vp) return setViewport(vp.dataset.vp);
    const t = e.target.closest("[data-tab]");
    if (t) return tab(t.dataset.tab);
    const f = e.target.closest("[data-file]");
    if (f) return showFile(f.dataset.file);
    const quick = e.target.closest("[data-quick-url]");
    if (quick) {
      const url = normalizeUrl(quick.dataset.quickUrl);
      if (url) {
        open({ url, title: url.replace(/^https?:\/\//, ""), root: null, path: null }, { focusTab: "preview" });
        load();
      }
      return;
    }
    const a = e.target.closest("[data-act]")?.dataset.act;
    const mm = $("moremenu");
    if (a === "more") {
      e.stopPropagation();
      mm?.classList.toggle("hidden");
      return;
    }
    if (mm && !e.target.closest(".pv-more-wrap")) mm.classList.add("hidden");
    if (a === "reload") reload();
    else if (a === "close") close();
    else if (a === "external" && S.app?.url) { mm?.classList.add("hidden"); launch(S.app); }
    else if (a === "expand") {
      mm?.classList.add("hidden");
      S.expanded = !S.expanded;
      pane().style.setProperty("--pv-w", S.expanded ? "72%" : `${store.get("xod_preview_w", 48)}%`);
    }
    else if (a === "check") { mm?.classList.add("hidden"); check(); }
    else if (a === "clear") { S.logs = []; S.errors = 0; renderLogs(); }
    else if (a === "fix") askToFix();
    else if (a === "copycode") {
      navigator.clipboard?.writeText(S.editing ? ($("editor")?.value || "") : (S.fileText || "")).then(() => {
        if (window.showToast) showToast("Copied file to clipboard");
      }).catch(() => {});
    }
    else if (a === "askfile" && S.file) {
      const inp = document.getElementById("chatInput");
      if (inp) {
        inp.value = `In ${S.file} (${S.app?.title || "current project"}): `;
        inp.focus();
      }
    }
    else if (a === "editfile") toggleEditFile();
    else if (a === "savefile") saveCurrentFile();
  }

  function tab(name) {
    S.tab = name;
    pane().querySelectorAll("[data-tab]").forEach((b) => b.classList.toggle("on", b.dataset.tab === name));
    pane().querySelectorAll("[data-panel]").forEach((p) => p.classList.toggle("hidden", p.dataset.panel !== name));
    if (name === "files") loadFiles();
  }

  function renderEmptyStage() {
    const wrap = $("wrap");
    if (!wrap) return;
    wrap.innerHTML = `
      <div class="pv-welcome">
        <p class="pv-welcome-title">Coding &amp; Web Preview</p>
        <p class="pv-welcome-sub">Preview any website, local dev server, web app, or project Xod builds — across desktop, iPad, and mobile.</p>
        <div class="pv-quick-links">
          <button type="button" data-quick-url="http://localhost:3000">localhost:3000</button>
          <button type="button" data-quick-url="http://localhost:5173">localhost:5173</button>
          <button type="button" data-quick-url="http://localhost:8080">localhost:8080</button>
        </div>
      </div>`;
  }

  // ------------------------------------------------------------------ open / close
  function openWorkbench(url) {
    const el = pane();
    if (!el) return;
    if (url) {
      const norm = normalizeUrl(url);
      open({ url: norm, title: norm.replace(/^https?:\/\//, "").slice(0, 32), root: null, path: null }, { focusTab: "preview" });
      load();
      return;
    }
    if (S.app?.url || S.recent?.url) {
      open(S.app || S.recent, { focusTab: "preview" });
      return;
    }
    S.open = true;
    el.classList.remove("hidden");
    document.body.classList.add("xod-previewing");
    $("title").textContent = "Workbench";
    if ($("url")) $("url").value = "";
    renderEmptyStage();
    tab("preview");
    edgeButton();
  }

  function open(app, { focusTab } = {}) {
    if (!app?.url) return openWorkbench();
    const el = pane();
    if (!el) return;
    const changed = !S.app || S.app.url !== app.url;
    S.app = { ...(S.app || {}), ...app };
    S.open = true;
    el.classList.remove("hidden");
    document.body.classList.add("xod-previewing");
    $("title").textContent = app.title || "Preview";
    if ($("url")) {
      const isInternal = (S.app.url || "").startsWith("/preview/") || (S.app.url || "").includes("/api/preview/");
      $("url").value = isInternal ? "" : (S.app.url || "");
      $("url").placeholder = isInternal ? `local · ${app.title || "preview"}` : "localhost:3000 or URL…";
    }
    if (changed) { S.logs = []; S.errors = 0; renderLogs(); load(); }
    tab(focusTab || S.tab || "preview");
    edgeButton();
    store.set("xod_preview_last", { url: S.app.url, root: S.app.root, title: S.app.title, path: S.app.path });
  }

  function close() {
    pane()?.classList.add("hidden");
    document.body.classList.remove("xod-previewing");
    S.open = false;
    const wrap = $("wrap");
    if (wrap) wrap.innerHTML = "";
    edgeButton();
  }

  function load() {
    const wrap = $("wrap");
    if (!wrap) return;
    if (!S.app?.url) { renderEmptyStage(); return; }
    wrap.innerHTML = "";
    const f = document.createElement("iframe");
    f.setAttribute("sandbox", SANDBOX);
    f.setAttribute("allow", "fullscreen; gamepad; autoplay; clipboard-read; clipboard-write");
    f.setAttribute("title", S.app.title || "Preview");
    const isLocalPreview = S.app.url.startsWith("/") || S.app.url.includes("/api/preview/");
    f.src = isLocalPreview ? `${S.app.url}${S.app.url.includes("?") ? "&" : "?"}t=${Date.now()}` : S.app.url;
    wrap.appendChild(f);
    f.addEventListener("load", () => setTimeout(() => { try { f.focus(); } catch (e) {} }, 50));
    $("state").textContent = "";
  }
  function reload() { S.logs = []; S.errors = 0; renderLogs(); load(); }

  window.addEventListener("message", (e) => {
    const f = $("wrap")?.querySelector("iframe");
    if (!f || e.source !== f.contentWindow || !e.data || !e.data.__xodPreview) return;
    if (e.data.storage && S.app?.root) {
      fetch("/api/preview/storage", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ root: S.app.root, data: e.data.storage }) }).catch(() => {});
      return;
    }
    const entry = e.data.entry || {};
    if (entry.level === "ready") return;
    S.logs.push(entry);
    if (S.logs.length > 400) S.logs.shift();
    if (entry.level === "error") S.errors++;
    renderLogs();
  });

  function renderLogs() {
    const box = $("logs");
    if (!box) return;
    box.innerHTML = S.logs.length ? S.logs.map((l) => `<div class="pv-log pv-${esc(l.level)}"><span>${l.level === "error" ? "✕" : l.level === "warn" ? "!" : "›"}</span><code>${esc(l.text)}</code></div>`).join("")
      : `<p class="pv-empty">Nothing logged yet. Errors and console.log output from the app show up here.</p>`;
    box.scrollTop = box.scrollHeight;
    const badge = $("badge");
    badge.textContent = S.errors;
    badge.classList.toggle("hidden", !S.errors);
    pane().querySelector(".pv-fix").classList.toggle("hidden", !S.errors);
  }

  async function check() {
    if (!S.app?.url) return;
    $("state").textContent = "Checking…";
    try {
      const r = await (await fetch("/api/preview/check", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ url: S.app.url }) })).json();
      const probs = [...(r.errors || []), ...(r.failed || []).map((x) => `Couldn't load ${x}`), ...(r.blank ? ["The page is blank."] : [])];
      if (!r.ran) S.logs.push({ level: "warn", text: r.note || "Couldn't run the check." });
      else if (!probs.length) S.logs.push({ level: "log", text: "Xod's check: loaded and tested cleanly, no errors." });
      probs.forEach((p) => { S.logs.push({ level: "error", text: p }); S.errors++; });
      renderLogs();
      tab("console");
    } finally { $("state").textContent = ""; }
  }

  function askToFix() {
    const errs = S.logs.filter((l) => l.level === "error").slice(-8).map((l) => `- ${l.text.slice(0, 300)}`).join("\n");
    if (typeof quickSendPrompt === "function") quickSendPrompt(`Fix the errors in the preview of ${S.app?.title || "the app"}:\n${errs}`);
  }

  function launch(app) {
    if (!app?.url) return;
    if (window.xodDesktop?.openApp) { window.xodDesktop.openApp(app.url, app.title || "App"); return; }
    const w = window.open(app.url, "_blank", "noopener");
    if (!w) fetch("/api/preview/launch", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ url: app.url }) }).catch(() => {});
  }
  function onLaunch(ev) {
    S.recent = { url: ev.url, root: ev.root, title: ev.title, path: ev.path };
    launch(ev);
    edgeButton();
    window.dispatchEvent(new CustomEvent("xod:build", { detail: { phase: "launch", title: ev.title } }));
  }

  // ------------------------------------------------------------------ files & inline editor
  function setEditing(on) {
    S.editing = !!on;
    $("code")?.classList.toggle("hidden", S.editing);
    $("editor")?.classList.toggle("hidden", !S.editing);
    $("savebtn")?.classList.toggle("hidden", !S.editing);
    const eb = $("editbtn");
    if (eb) eb.textContent = S.editing ? "Cancel" : "Edit";
    if (S.editing && $("editor")) {
      $("editor").value = S.fileText || "";
      $("editor").focus();
    }
  }

  function toggleEditFile() {
    if (!S.app?.root || !S.file) return;
    setEditing(!S.editing);
  }

  async function saveCurrentFile() {
    if (!S.app?.root || !S.file || !S.editing) return;
    const text = $("editor")?.value ?? "";
    $("state").textContent = "Saving…";
    try {
      const r = await (await fetch("/api/preview/file", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ root: S.app.root, path: S.file, text }),
      })).json();
      if (!r.ok) throw new Error(r.detail || "Save failed");
      S.fileText = text;
      setEditing(false);
      renderCodeLines(text);
      reload();
      if (window.showToast) showToast(`Saved ${S.file} & reloaded preview`);
    } catch (e) {
      if (window.showToast) showToast(`Couldn't save: ${e.message || e}`);
    } finally {
      $("state").textContent = "";
    }
  }

  function renderCodeLines(text) {
    const lines = String(text || "").split("\n");
    $("code").innerHTML = lines.map((l, i) => `<span class="ln">${i + 1}</span>${esc(l)}`).join("\n");
  }

  async function loadFiles() {
    const list = $("files");
    if (!list) return;
    if (!S.app?.root) {
      list.innerHTML = `<p class="pv-empty">Previewing an external URL. Open a Xod project or ask Xod to build a website/app to browse &amp; edit its files here.</p>`;
      $("codebar")?.classList.add("hidden");
      $("code").textContent = "";
      setEditing(false);
      return;
    }
    try {
      const r = await (await fetch(`/api/preview/files?root=${encodeURIComponent(S.app.root)}`)).json();
      const files = r.files || [];
      list.innerHTML = `<p class="pv-where" title="${esc(r.path)}">${esc((r.path || "").replace(/^\/Users\/[^/]+/, "~"))}</p>` +
        (files.map((f) => `<button data-file="${esc(f.path)}" class="${S.file === f.path ? "on" : ""}" ${f.text ? "" : "disabled"}>
          <i data-lucide="${fileIcon(f.path)}" class="size-3.5"></i><span>${esc(f.path)}</span><em>${f.bytes < 1024 ? f.bytes + " B" : Math.round(f.bytes / 1024) + " KB"}</em></button>`).join("")
          || `<p class="pv-empty">No files yet.</p>`);
      if (window.lucide) lucide.createIcons();
      if (!S.file && files.length) showFile((files.find((f) => /\.(html|tsx|jsx|ts|js|mjs|css|py)$/.test(f.path)) || files[0]).path);
      else if (S.file) showFile(S.file);
    } catch (e) { list.innerHTML = `<p class="pv-empty">Couldn't list the files.</p>`; }
  }
  const fileIcon = (p) => /\.html?$/.test(p) ? "file-code-2" : /\.css$/.test(p) ? "palette" : /\.(m?js|tsx?|jsx)$/.test(p) ? "braces" : /\.json$/.test(p) ? "file-json" : "file";

  async function showFile(path) {
    S.file = path;
    setEditing(false);
    pane().querySelectorAll("[data-file]").forEach((b) => b.classList.toggle("on", b.dataset.file === path));
    $("codebar")?.classList.remove("hidden");
    if ($("codename")) $("codename").textContent = path;
    try {
      const r = await (await fetch(`/api/preview/file?root=${encodeURIComponent(S.app.root)}&path=${encodeURIComponent(path)}`)).json();
      S.fileText = String(r.text || "");
      renderCodeLines(S.fileText);
    } catch (e) { $("code").textContent = "Couldn't open it."; }
  }

  // ------------------------------------------------------------------ the builder's events
  function onBuildStarted(ev) {
    S.building = true;
    open({ url: ev.url, root: ev.root, title: ev.title, path: ev.path });
    const b = $("building");
    b.classList.remove("hidden");
    $("buildmsg").textContent = `Building ${ev.title || "it"}…`;
    window.dispatchEvent(new CustomEvent("xod:build", { detail: { phase: "start", title: ev.title } }));
  }

  function onStatus(text) {
    if (S.building && $("buildmsg")) $("buildmsg").textContent = text;
  }

  function onToolResult(ev) {
    if (!S.app || ev.name !== "computer_write_file" || !ev.data?.path || !S.app.path || !ev.data.path.startsWith(S.app.path)) return;
    if (S.tab === "files" && !S.editing) loadFiles();
    clearTimeout(S.reloadTimer);
    if (!S.building) S.reloadTimer = setTimeout(reload, 400);
  }

  function onBuildFailed(ev) {
    S.building = false;
    $("building")?.classList.add("hidden");
    const msg = (ev && ev.error) ? `Build failed: ${ev.error}` : "Build failed.";
    if ($("buildmsg")) $("buildmsg").textContent = msg;
    if (typeof showToast === "function") showToast(msg);
    window.dispatchEvent(new CustomEvent("xod:build", { detail: { phase: "failed", error: msg } }));
  }

  function onBuildDone(ev, bubble) {
    S.building = false;
    $("building")?.classList.add("hidden");
    open({ url: ev.url, root: ev.root, title: ev.title, path: ev.path });
    reload();
    if (S.tab === "files") loadFiles();
    if (bubble?.wrapper) bubble.wrapper.lastElementChild?.appendChild(card(ev));
    window.dispatchEvent(new CustomEvent("xod:build", { detail: { phase: "done", title: ev.title, ok: ev.check?.ok } }));
    if (ev.project && typeof loadProjects === "function") loadProjects();
    else if (ev.project && typeof renderProjectsSidebar === "function") renderProjectsSidebar();
  }

  function card(ev) {
    const n = (ev.check?.errors?.length || 0) + (ev.check?.failed?.length || 0) + (ev.check?.dom_issues?.length || 0) + (ev.check?.visual_issues?.length || 0) + (ev.check?.blank ? 1 : 0);
    const el = document.createElement("div");
    el.className = "pv-card";
    el.innerHTML = `<div class="pv-card-icon"><i data-lucide="app-window" class="size-5"></i></div>
      <div class="min-w-0"><p class="pv-card-title">${esc(ev.title || "App")}</p>
        <p class="pv-card-sub">${(ev.files || []).length} file${(ev.files || []).length === 1 ? "" : "s"} · ${ev.check?.ran ? (n ? `${n} error${n === 1 ? "" : "s"} left` : "ran with no errors") : "not checked"}</p></div>
      <button class="pv-card-open"><i data-lucide="play" class="size-3.5"></i>Open preview</button>`;
    el.querySelector("button").addEventListener("click", () => open({ url: ev.url, root: ev.root, title: ev.title, path: ev.path }));
    setTimeout(() => window.lucide && lucide.createIcons(), 0);
    return el;
  }

  function fromHistory(m, wrapper) {
    const ev = (m.tool_events || []).filter((t) => t.type === "build_done").pop();
    if (!ev) return;
    fetch(`/api/preview/apps?folder=${encodeURIComponent(ev.path)}`).then((r) => r.json()).then(({ apps }) => {
      const app = (apps || [])[0];
      if (!app) return;
      const fresh = { ...ev, url: app.url, root: app.root };
      wrapper?.lastElementChild?.appendChild(card(fresh));
      S.recent = fresh;
      edgeButton();
    }).catch(() => {});
  }

  function edgeButton() {
    let b = document.getElementById("previewEdgeBtn");
    if (!b) {
      b = document.createElement("button");
      b.id = "previewEdgeBtn";
      b.className = "pv-edge";
      b.innerHTML = `<i data-lucide="code-2" class="size-3.5"></i><span>Preview</span>`;
      b.addEventListener("click", () => openWorkbench());
      document.querySelector("main")?.appendChild(b);
      if (window.lucide) lucide.createIcons();
    }
    b.classList.toggle("hidden", S.open);
  }
  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", () => edgeButton());
  } else {
    setTimeout(() => edgeButton(), 200);
  }

  async function refreshForScope(path) {
    const btn = document.getElementById("scopePreviewBtn");
    if (!btn) return;
    if (!path) { btn.classList.add("hidden"); return; }
    try {
      const { apps } = await (await fetch(`/api/preview/apps?folder=${encodeURIComponent(path)}`)).json();
      btn.classList.toggle("hidden", !apps?.length);
      btn.onclick = () => apps?.length && open({ url: apps[0].url, root: apps[0].root, title: apps[0].title, path: apps[0].path });
    } catch (e) { btn.classList.add("hidden"); }
  }

  function reset() { S.recent = null; if (!S.open) S.app = null; edgeButton(); }

  window.XodPreview = {
    open, openWorkbench, close, reload, check, launch, onLaunch, onBuildStarted, onBuildDone, onBuildFailed, onToolResult, onStatus, fromHistory, refreshForScope, reset,
    state: () => ({ open: S.open, app: S.app, tab: S.tab, viewport: S.viewport, errors: S.errors, logs: S.logs.slice(-50), building: S.building }),
  };
})();
