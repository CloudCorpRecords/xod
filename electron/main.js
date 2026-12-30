// Xod desktop shell: starts the Python server on a free local port, shows a loading screen,
// then opens the app. The window can only show Xod itself; links to other sites open in the
// normal browser. Closing the window leaves Xod running in the tray (the menu bar on a Mac), so tasks,
// routines and the phone link keep working; the server is stopped when the app quits.
const { app, BrowserWindow, Menu, Tray, Notification, nativeImage, shell, session, dialog, systemPreferences, globalShortcut, ipcMain } = require("electron");
const { spawn, spawnSync, execFile } = require("child_process");
const { isOwnServer } = require("./own_server");
const { LivenessReview } = require("./liveness");
const fs = require("fs");
const http = require("http");
const net = require("net");
const path = require("path");
const updater = require("./updater");
const { resolveMode, shouldShedOnClose, showReadyWindow } = require("./mode");
const { startCaptureBridge } = require("./capture_bridge");
const { rotateLogIfNeeded, rotateLogInPlace } = require("./log_rotate");
const mem = require("./memory");

// Electron's own cache goes in a subfolder; Xod's data (xod.db, projects, models…) is next to it.
// A run from source with its own data folder (XOD_DATA_DIR) keeps its cache there too, so a dev
// launch never shares the installed app's cache or its single-instance lock.
const DATA_DIR = process.env.XOD_DATA_DIR || path.join(app.getPath("appData"), "Xod");
app.setPath("userData", !app.isPackaged && process.env.XOD_DATA_DIR
  ? path.join(DATA_DIR, "Electron") : path.join(app.getPath("appData"), "Xod", "Electron"));

// Bound Chromium's disk cache: unbounded it had passed 400 MB on a 16 GB M1 (Cache +
// Code Cache in the profile). The watchdog (memory.js) clears it on a soft shed too.
try { app.commandLine.appendSwitch("disk-cache-size", String(256 * 1024 * 1024)); } catch (e) { /* the watchdog still bounds it */ }

// From source: the repository and its .venv. Installed (Xod.app): the Python code and a Python
// with every package already installed are both inside the app (electron/scripts/bundle-python.js),
// so nothing is installed on first launch.
const PACKAGED = app.isPackaged;
const ROOT = PACKAGED ? path.join(process.resourcesPath, "backend") : path.resolve(__dirname, "..");
const VENV_DIR = path.join(ROOT, ".venv");
const WIN = process.platform === "win32";
// The bundled Python's layout differs by system: bin/python3.12 on a Mac, python.exe at the top on Windows.
const PY = PACKAGED
  ? (WIN ? path.join(process.resourcesPath, "python", "python.exe") : path.join(process.resourcesPath, "python", "bin", "python3.12"))
  : (WIN ? path.join(VENV_DIR, "Scripts", "python.exe") : path.join(VENV_DIR, "bin", "python"));
const PREFERRED_PORT = Number(process.env.XOD_PORT || 8000);

let server = null;          // the Python process we started (null if we attached to a running one)
let adoptedPid = null;      // the pid of a server we attached to (its hello names it), for the liveness review
let livenessRestarting = false;   // a review-ordered restart is in flight: the exit it causes is expected, not an error
let appUrl = "";
let splash = null;
let mainWindow = null;
let quitting = false;
let tray = null;

// The desktop app's own choices (not the AI settings): stay running when the window closes, and whether the
// person has been told that it does.
const PREFS_FILE = path.join(DATA_DIR, "desktop.json");
function loadPrefs() {
  try { return { background: true, lightBackground: false, ...JSON.parse(fs.readFileSync(PREFS_FILE, "utf8")) }; } catch (e) { return { background: true, lightBackground: false }; }
}
// The backend merges patches with desktop.json. Never write a stale copy over Settings.
async function updatePrefs(patch) {
  const r = await post(appUrl + "/api/mode", patch);
  if (!r || r.status !== 200) {
    dialog.showErrorBox("Xod settings", "Could not save the change. Check that the Xod server is running.");
  }
  if (tray && !tray.isDestroyed()) tray.setContextMenu(trayMenu(lastCounts));
}

let quietDesktop = false;
let activitySent = Promise.resolve();
function setQuietDesktop(sleeping) {
  quietDesktop = sleeping;
  activitySent = activitySent.catch(() => {}).then(() =>
    post(appUrl + "/api/mode/activity", { sleeping: quietDesktop }));
}

// Xod's Accessibility grant belongs to this process, the app's GUI main. The Python backend is a
// child this process spawns, and macOS does not attribute the app's grant to it, so the backend's
// own trust check read false against a provably good grant (2026-11-02). The GUI therefore
// evaluates its own trust here and leaves the verdict in the data dir, rewritten on an interval;
// the backend (app/services/permissions.py) surfaces this reading and never its own.
// Screen Recording is the same story (AGE-71): the backend child's own preflight answers for the
// child, not the app, so the GUI leaves its own screen verdict beside the trust one and
// app/services/desktop.py surfaces it the same way.
const AX_TRUST_FILE = path.join(DATA_DIR, "ax_trust.json");
const SCREEN_TRUST_FILE = path.join(DATA_DIR, "screen_trust.json");
const MIC_TRUST_FILE = path.join(DATA_DIR, "mic_trust.json");
let captureBridge = null;
function writeAxTrust() {
  if (process.platform !== "darwin" || !PACKAGED) return;
  try {
    fs.mkdirSync(DATA_DIR, { recursive: true });
    const tmp = AX_TRUST_FILE + ".tmp";
    fs.writeFileSync(tmp, JSON.stringify({ trusted: !!systemPreferences.isTrustedAccessibilityClient(false), checked_at: Date.now() / 1000, app_version: app.getVersion() }));
    fs.renameSync(tmp, AX_TRUST_FILE);
  } catch (e) { /* a missing verdict reads as unknown in the backend, never as false */ }
  try {
    const sTmp = SCREEN_TRUST_FILE + ".tmp";
    const sStatus = systemPreferences.getMediaAccessStatus("screen");
    fs.writeFileSync(sTmp, JSON.stringify({ granted: sStatus === "granted", status: sStatus, checked_at: Date.now() / 1000, app_version: app.getVersion() }));
    fs.renameSync(sTmp, SCREEN_TRUST_FILE);
  } catch (e) { /* a missing verdict reads as unknown in the backend, never as false */ }
  // The microphone verdict too (AGE-98): a dead wake listener used to leave no
  // evidence anywhere. The backend surfaces this beside the other two, so a
  // blocked mic is diagnosable from the data dir without opening the app.
  try {
    const mTmp = MIC_TRUST_FILE + ".tmp";
    const mStatus = systemPreferences.getMediaAccessStatus("microphone");
    fs.writeFileSync(mTmp, JSON.stringify({ granted: mStatus === "granted", status: mStatus, checked_at: Date.now() / 1000, app_version: app.getVersion() }));
    fs.renameSync(mTmp, MIC_TRUST_FILE);
  } catch (e) { /* a missing verdict reads as unknown in the backend, never as false */ }
}
// Started by "Start Xod when I log in": stay in the tray, don't open the window.
const startedHidden = process.argv.includes("--hidden") ||
  (process.platform === "darwin" && (() => { try { return app.getLoginItemSettings().wasOpenedAtLogin; } catch (e) { return false; } })());
let hiddenStartPending = startedHidden;

// Headless launch (--headless or XOD_HEADLESS=1): no splash, no window, no renderer at
// all; the server, tray, shortcut and updater still run, and opening Xod again attaches
// the window to the server this launch started (see mode.js). "Quit Xod, keep the server
// running" sets detachServer: this shell then leaves without stopping the server it
// started, and the next launch (window or headless) attaches to it the usual way.
const HEADLESS = resolveMode(process.argv, process.env, loadPrefs()).headless;
const QUIET_LOGIN = startedHidden && shouldShedOnClose(loadPrefs()) && !process.argv.includes("--window");
let detachServer = false;

if (!app.requestSingleInstanceLock()) app.quit();
app.on("second-instance", () => showWindow());

function showWindow() {
  if (!appUrl) return;
  if (process.platform === "darwin" && app.dock) app.dock.show();
  if (!mainWindow) { showMain(); return; }
  if (mainWindow.isMinimized()) mainWindow.restore();
  mainWindow.show();
  mainWindow.focus();
}

// ------------------------------------------------------------------ helpers

function status(text) {
  if (splash && !splash.isDestroyed()) {
    splash.webContents.executeJavaScript(`setStatus(${JSON.stringify(text)})`).catch(() => {});
  }
}

function get(url, timeoutMs = 1500) {
  return new Promise((resolve) => {
    const req = http.get(url, { timeout: timeoutMs }, (res) => {
      let body = "";
      res.on("data", (c) => { if (body.length < 16384) body += c; });
      res.on("end", () => resolve({ status: res.statusCode, body }));
    });
    req.on("error", () => resolve(null));
    req.on("timeout", () => { req.destroy(); resolve(null); });
  });
}

function post(url, data, timeoutMs = 3000) {
  return new Promise((resolve) => {
    const body = JSON.stringify(data);
    const req = http.request(url, { method: "POST", timeout: timeoutMs,
      headers: { "Content-Type": "application/json", "Content-Length": Buffer.byteLength(body) } }, (res) => {
      let out = "";
      res.on("data", (c) => { if (out.length < 8192) out += c; });
      res.on("end", () => resolve({ status: res.statusCode, body: out }));
    });
    req.on("error", () => resolve(null));
    req.on("timeout", () => { req.destroy(); resolve(null); });
    req.end(body);
  });
}

function portFree(port) {
  return new Promise((resolve) => {
    const s = net.createServer();
    s.once("error", () => resolve(false));
    s.once("listening", () => s.close(() => resolve(true)));
    s.listen(port, "127.0.0.1");
  });
}

async function pickPort() {
  if (await portFree(PREFERRED_PORT)) return PREFERRED_PORT;
  return new Promise((resolve) => {
    const s = net.createServer();
    s.listen(0, "127.0.0.1", () => { const p = s.address().port; s.close(() => resolve(p)); });
  });
}

function findPython() {
  for (const cmd of WIN ? ["py", "python"] : ["python3.12", "python3.13", "python3.11", "python3.10", "python3"]) {
    const r = spawnSync(cmd, ["-c", "import sys; print(sys.version_info[:2] >= (3, 10))"], { encoding: "utf8", env: { ...process.env, PYTHONDONTWRITEBYTECODE: "1" } });
    if (r.status === 0 && r.stdout.trim() === "True") return cmd;
  }
  return null;
}

function run(cmd, args, label) {
  return new Promise((resolve, reject) => {
    const p = spawn(cmd, args, { cwd: ROOT, env: { ...process.env, PYTHONUNBUFFERED: "1", PYTHONDONTWRITEBYTECODE: "1" } });
    const onData = (d) => {
      const line = d.toString().trim().split("\n").pop();
      if (line) status(`${label}… ${line.slice(0, 90)}`);
    };
    p.stdout.on("data", onData);
    p.stderr.on("data", onData);
    p.on("close", (code) => (code === 0 ? resolve() : reject(new Error(`${label} failed (exit ${code})`))));
  });
}

async function ensurePythonEnv() {
  if (PACKAGED) {
    if (!fs.existsSync(PY)) throw new Error("This copy of Xod is incomplete. Download it again from the Releases page.");
    // Earlier test builds installed packages into the data folder on first launch; that copy is no longer used.
    fs.rmSync(path.join(DATA_DIR, "python"), { recursive: true, force: true });
    return;
  }
  // From source: make .venv the first time (a few GB of packages).
  if (fs.existsSync(PY) && spawnSync(PY, ["-c", "import sys"], { env: { ...process.env, PYTHONDONTWRITEBYTECODE: "1" } }).status === 0) return;
  const py = findPython();
  if (!py) throw new Error("Xod needs Python 3.10 or newer (3.12 recommended). Install it from python.org, then open Xod again.");
  status("First run: creating Xod's Python environment…");
  fs.rmSync(VENV_DIR, { recursive: true, force: true });
  await run(py, ["-m", "venv", VENV_DIR], "Creating environment");
  status("Installing Xod's packages (a few GB, one time)…");
  await run(PY, ["-m", "pip", "install", "-r", path.join(ROOT, "requirements.txt")], "Installing packages");
}

function serverEnv() {
  // PYTHONUTF8: on Windows Python would otherwise read and write text as cp1252 and fail on emoji, accents, etc.
  const env = { ...process.env, PYTHONUNBUFFERED: "1", PYTHONUTF8: "1", PYTHONDONTWRITEBYTECODE: "1", XOD_DATA_DIR: DATA_DIR };
  if (process.platform === "darwin") {
    const home = app.getPath("home") || process.env.HOME || "";
    const extraPaths = [
      "/opt/homebrew/bin",
      "/opt/homebrew/sbin",
      "/usr/local/bin",
      home ? path.join(home, ".local", "bin") : "",
      home ? path.join(home, ".cargo", "bin") : "",
      "/Applications/Tailscale.app/Contents/MacOS",
    ].filter(Boolean);
    const cur = (env.PATH || "/usr/bin:/bin:/usr/sbin:/sbin").split(":");
    env.PATH = [...new Set([...extraPaths, ...cur])].join(":");
    if (home && !env.HOME) env.HOME = home;
  }
  if (PACKAGED) Object.assign(env, { XOD_PACKAGED: "1", PYTHONDONTWRITEBYTECODE: "1", PYTHONNOUSERSITE: "1" });
  return env;
}

async function startServer() {
  // A Xod server already running on the usual port (./run.sh, or `xod start`): use it only when it's this Xod, with
  // the same data folder and version. Any other one (an older version left running, or one a test started with a
  // throwaway folder) would show someone else's settings and none of your keys, so Xod starts its own on a free port.
  const existing = await get(`http://127.0.0.1:${PREFERRED_PORT}/api/cli/hello`);
  if (existing && existing.status === 200 && isOwnServer(existing.body, DATA_DIR, app.getVersion())) {
    try { adoptedPid = JSON.parse(existing.body).pid || null; } catch (e) { adoptedPid = null; }
    return `http://127.0.0.1:${PREFERRED_PORT}`;
  }
  await ensurePythonEnv();
  const port = await pickPort();
  status("Starting Xod…");
  // The server runs detached (its own session, output to a log file rather than a pipe to
  // this shell): it can then outlive the shell when the person picks "Quit Xod, keep the
  // server running", and a hard crash of the shell no longer takes the server, and the
  // tasks it is running, down with it. While the shell lives it still holds the process
  // handle, so an unexpected exit is reported exactly as before.
  const logDir = path.join(DATA_DIR, "logs");
  try { fs.mkdirSync(logDir, { recursive: true }); } catch (e) { /* the spawn below surfaces it */ }
  const logFile = path.join(logDir, "desktop-server.log");
  rotateLogIfNeeded(logFile);
  const logTail = () => { try { return tailFile(logFile, 1500); } catch (e) { return ""; } };
  const logFd = fs.openSync(logFile, "a");
  if (!global.__xodLogRotateTimer) {
    global.__xodLogRotateTimer = setInterval(() => {
      rotateLogInPlace(logFile);
    }, 60 * 1000);
    if (global.__xodLogRotateTimer.unref) global.__xodLogRotateTimer.unref();
  }
  server = spawn(PY, ["-B", "-m", "uvicorn", "app.main:app", "--host", "127.0.0.1", "--port", String(port)], {
    cwd: ROOT,
    env: serverEnv(),
    detached: true,
    windowsHide: true,
    stdio: ["ignore", logFd, logFd],
  });
  try { fs.closeSync(logFd); } catch (e) { /* the child holds its own copy */ }
  server.on("exit", (code) => {
    server = null;
    if (!quitting && !livenessRestarting) {
      dialog.showErrorBox("Xod stopped", `The Xod server exited (code ${code}).\n\n${logTail()}`);
      app.quit();
    }
  });
  const url = `http://127.0.0.1:${port}`;
  for (let i = 0; i < 240; i++) {               // up to 2 minutes (first start loads a lot)
    const r = await get(`${url}/`);
    if (r && r.status === 200) return url;
    if (!server) throw new Error(`The server didn't start.\n\n${logTail()}`);
    await new Promise((r2) => setTimeout(r2, 500));
  }
  throw new Error(`The server didn't answer in time.\n\n${logTail()}`);
}

function stopServer() {
  // Returns a promise that settles once the server this shell started is gone (or left running on purpose).
  if (!server) return Promise.resolve();
  const p = server;
  server = null;
  if (detachServer) return Promise.resolve();     // "keep the server running": it is detached, with its own session; leave it up
  if (WIN) {     // no signals on Windows: end the server and anything it started (browser, workers)
    spawnSync("taskkill", ["/pid", String(p.pid), "/T", "/F"]);
    return Promise.resolve();
  }
  // The server leads its own session (detached spawn). SIGTERM goes to the server alone
  // first, so its own shutdown stops what it started, in order; then, once it has exited or
  // after 5 s, the whole group is force-killed so nothing it started is left behind. The quit
  // waits for this (before-quit below): a timer left to fire after the shell exited never did,
  // and a server slow to shut down was orphaned, still serving.
  return new Promise((resolve) => {
    const done = () => { try { process.kill(-p.pid, "SIGKILL"); } catch (e) { /* the group is gone */ } resolve(); };
    if (p.exitCode !== null || p.signalCode !== null) return done();
    const t = setTimeout(done, 5000);
    p.once("exit", () => { clearTimeout(t); done(); });
    try { p.kill("SIGTERM"); } catch (e) { clearTimeout(t); done(); }
  });
}

// ---- The activity timer's review (the timer itself is services/liveness.py) ----
// The backend resets the timer with its own activity and keeps the ledger at
// DATA_DIR/activity.json. This supervisor reads the ledger every few seconds;
// when it has been stale past the window with work in flight, LivenessReview
// (electron/liveness.js) diagnoses before it decides: evidence into
// DATA_DIR/liveness-incidents/, a restart only for a backend the review finds
// dead or wedged, through the stop/start above, under a budget with backoff
// and a hold. It runs here, in the shell, because the wedge it exists for
// parks the backend's own process (AGE-7: main thread in open(), workers on
// locks); the shell is the part of Xod that survives that and already owns
// the backend's lifecycle.
let livenessTimer = null;
let livenessBusy = false;

function livenessLog(msg) {
  try {
    const livenessPath = path.join(DATA_DIR, "logs", "liveness.log");
    rotateLogIfNeeded(livenessPath);
    const line = `${new Date().toISOString()} ${msg}\n`;
    fs.appendFileSync(livenessPath, line);
  } catch (e) { /* the incident records carry the same facts; logging never blocks supervision */ }
  console.log(msg);
}

function tailFile(p, bytes = 65536) {
  try {
    const st = fs.statSync(p);
    const fd = fs.openSync(p, "r");
    const buf = Buffer.alloc(Math.min(bytes, st.size));
    fs.readSync(fd, buf, 0, buf.length, st.size - buf.length);
    fs.closeSync(fd);
    return buf.toString("utf8");
  } catch (e) { return ""; }
}

const livenessIo = {
  now: () => Date.now() / 1000,
  readLedger: () => {
    try { return JSON.parse(fs.readFileSync(path.join(DATA_DIR, "activity.json"), "utf8")); }
    catch (e) { return null; }
  },
  expectedPid: () => (server && server.pid) || adoptedPid || null,
  processAlive: (pid) => {
    try { process.kill(pid, 0); return true; } catch (e) { return e.code === "EPERM"; }
  },
  helloAnswers: async () => {
    if (!appUrl) return false;
    const r = await get(`${appUrl}/api/cli/hello`, 5000);
    return !!r && r.status === 200 && isOwnServer(r.body, DATA_DIR, app.getVersion());
  },
  captureEvidence: async (ctx) => {
    const stamp = new Date().toISOString().replace(/[:.]/g, "-");
    const dir = path.join(DATA_DIR, "liveness-incidents", `${stamp}-${ctx.pid || "nopid"}`);
    try {
      fs.mkdirSync(dir, { recursive: true });
      fs.writeFileSync(path.join(dir, "incident.json"), JSON.stringify(ctx, null, 2));
      try { fs.copyFileSync(path.join(DATA_DIR, "activity.json"), path.join(dir, "ledger.json")); } catch (e) {}
      const serverLog = tailFile(path.join(DATA_DIR, "logs", "desktop-server.log"));
      if (serverLog) fs.writeFileSync(path.join(dir, "server-log-tail.txt"), serverLog);
      const events = tailFile(path.join(DATA_DIR, "event_log.jsonl"));
      if (events) fs.writeFileSync(path.join(dir, "event-log-tail.txt"), events);
      if (ctx.pid && ctx.process_alive) {
        const stackPath = path.join(dir, "stack.txt");
        if (process.platform === "darwin") {
          // The same tool the AGE-7 re-grade sampled the wedge with.
          await new Promise((resolve) => {
            execFile("/usr/bin/sample", [String(ctx.pid), "3", "-file", stackPath],
                     { timeout: 20000 }, () => resolve());
          });
        } else if (process.platform === "win32") {
          try {
            const out = spawnSync("powershell", ["-NoProfile", "-Command",
              `Get-Process -Id ${Number(ctx.pid)} | Format-List *`], { timeout: 15000 });
            fs.writeFileSync(stackPath, String(out.stdout || "") + String(out.stderr || ""));
          } catch (e) { fs.writeFileSync(stackPath, `process info unavailable: ${e}`); }
        } else {
          try { fs.writeFileSync(stackPath, fs.readFileSync(`/proc/${ctx.pid}/status`, "utf8")); }
          catch (e) { fs.writeFileSync(stackPath, `stack capture unavailable on this platform: ${e}`); }
        }
      }
      return dir;
    } catch (e) {
      livenessLog(`liveness: evidence capture failed (${e}); the restart decision is unaffected`);
      return null;
    }
  },
  recordIncident: (dir, rec) => {
    if (!dir) return;
    try {
      const p = path.join(dir, "incident.json");
      const cur = JSON.parse(fs.readFileSync(p, "utf8"));
      fs.writeFileSync(p, JSON.stringify({ ...cur, ...rec }, null, 2));
    } catch (e) { /* the incident record is evidence, never a blocker */ }
  },
  restart: async (ctx) => {
    livenessRestarting = true;
    try {
      if (server) {
        await stopServer();          // SIGTERM, then the whole group is force-killed: a wedged server cannot linger
      } else if (ctx.pid) {
        // A server we attached to leads its own session (detached spawn), so
        // the group kill takes the wedged process and anything it started.
        try { process.kill(-ctx.pid, "SIGKILL"); }
        catch (e) { try { process.kill(ctx.pid, "SIGKILL"); } catch (e2) { /* already gone */ } }
        await new Promise((r) => setTimeout(r, 500));
      }
      const url = await startServer();
      if (url && url !== appUrl) {
        appUrl = url;
        if (typeof mainWindow !== "undefined" && mainWindow && !mainWindow.isDestroyed()) mainWindow.loadURL(appUrl);
      }
      return !!url;
    } catch (e) {
      livenessLog(`liveness: restart action failed: ${e && e.message || e}`);
      return false;
    } finally {
      livenessRestarting = false;
    }
  },
  log: (msg) => livenessLog(msg),
  loadState: () => {
    try { return JSON.parse(fs.readFileSync(path.join(DATA_DIR, "liveness_state.json"), "utf8")); }
    catch (e) { return {}; }
  },
  saveState: (state) => {
    try { fs.writeFileSync(path.join(DATA_DIR, "liveness_state.json"), JSON.stringify(state, null, 2)); }
    catch (e) { /* a lost budget record restarts the count, never the machine */ }
  },
};

function startLiveness() {
  if (livenessTimer) return;
  const review = new LivenessReview(livenessIo);
  livenessTimer = setInterval(async () => {
    if (livenessBusy || quitting) return;
    livenessBusy = true;
    try { await review.tick(); } catch (e) { livenessLog(`liveness: review tick failed: ${e && e.message || e}`); }
    livenessBusy = false;
  }, 5000);
  livenessTimer.unref();
}

function stopLiveness() {
  if (livenessTimer) { clearInterval(livenessTimer); livenessTimer = null; }
}

// ------------------------------------------------------------------ security

function isAppUrl(u) {
  try { return appUrl && new URL(u).origin === new URL(appUrl).origin; } catch (e) { return false; }
}
// Apps Xod builds are served from Xod's address too, under /preview/. They're untrusted pages:
// no permissions, no preload, never treated as Xod itself.
function isPreviewUrl(u) {
  try { return isAppUrl(u) && new URL(u).pathname.startsWith("/preview/"); } catch (e) { return false; }
}
const isXodPage = (u) => isAppUrl(u) && !isPreviewUrl(u);

function lockDown() {
  // Only the microphone (voice input), clipboard writes and notifications, and only for Xod itself.
  const allowed = new Set(["media", "clipboard-sanitized-write", "notifications", "fullscreen"]);
  session.defaultSession.setPermissionRequestHandler(async (wc, permission, cb) => {
    if (!allowed.has(permission) || !isXodPage(wc.getURL())) return cb(false);
    // Voice input: macOS asks the user once, then remembers (System Settings → Privacy → Microphone).
    if (permission === "media" && process.platform === "darwin") {
      try { return cb(await systemPreferences.askForMediaAccess("microphone")); } catch (e) { return cb(false); }
    }
    cb(true);
  });
  session.defaultSession.setPermissionCheckHandler((wc, permission) => allowed.has(permission) && !!wc && isXodPage(wc.getURL()));

  app.on("web-contents-created", (_e, contents) => {
    contents.setWindowOpenHandler(({ url }) => {
      // Previews of apps Xod built are untrusted pages: they open in the user's browser, not in an app window.
      const preview = isAppUrl(url) && new URL(url).pathname.startsWith("/preview/");
      if (/^https?:\/\//.test(url) && (!isAppUrl(url) || preview)) shell.openExternal(url);
      return { action: isAppUrl(url) && !preview ? "allow" : "deny" };
    });
    contents.on("will-navigate", (e, url) => {
      if (url.startsWith("file://") && contents === (splash && splash.webContents)) return;
      if (!isAppUrl(url)) {
        e.preventDefault();
        if (/^https?:\/\//.test(url)) shell.openExternal(url);
      }
    });
    contents.on("will-attach-webview", (e) => e.preventDefault());
  });
}

const SECURE_PREFS = { contextIsolation: true, nodeIntegration: false, sandbox: true, webSecurity: true };

// Every window this launch creates, so a startup audit can tell ours from any window
// the OS restored after a crash or force quit: a relaunch reopens the main window
// (the active chat) only, never a restored window set.
const ourWindows = new Set();
function trackWindow(w) {
  ourWindows.add(w);
  w.on("closed", () => ourWindows.delete(w));
  return w;
}

// ------------------------------------------------------------------ windows

function showSplash() {
  splash = trackWindow(new BrowserWindow({
    width: 420, height: 300, frame: false, resizable: false, show: false,
    backgroundColor: "#0f1222", webPreferences: SECURE_PREFS,
  }));
  splash.loadFile(path.join(__dirname, "splash.html"));
  splash.once("ready-to-show", () => splash.show());
}

let keepHiddenOnce = false;     // the memory watchdog recreated a hidden window: it stays hidden

function showMain() {
  if (quietDesktop) setQuietDesktop(false);
  mainWindow = trackWindow(new BrowserWindow({
    width: 1440, height: 920, minWidth: 900, minHeight: 600, show: false,
    title: "Xod", backgroundColor: "#0f1222", autoHideMenuBar: WIN,
    webPreferences: { ...SECURE_PREFS, preload: path.join(__dirname, "preload.js") },
  }));
  mainWindow.loadURL(appUrl);
  mainWindow.once("ready-to-show", () => {
    if (keepHiddenOnce) keepHiddenOnce = false;             // watchdog reset: rebuilt, still hidden
    else if (hiddenStartPending) hiddenStartPending = false;     // opened at login: only the first window stays hidden
    else showReadyWindow(mainWindow, splash, WIN);
    if (splash && !splash.isDestroyed()) splash.close();
  });
  // Closing the window keeps Xod running in the tray (tasks, routines and the phone link keep going), unless
  // the person turned that off. "Quit Xod" in the tray, or the app menu, really quits.
  // With the lightweight background choice on, the window really closes instead of hiding:
  // a hidden window keeps its renderer (and its polling) alive, a closed one does not.
  // Everything the page showed lives in the server, so "Open Xod" rebuilds it as it was.
  mainWindow.on("close", (e) => {
    const prefs = loadPrefs();
    if (quitting || !prefs.background || !tray) return;
    if (process.platform === "darwin" && app.dock) app.dock.hide();
    if (!prefs.toldBackground) {
      void updatePrefs({ told_background: true });
      if (Notification.isSupported()) {
        new Notification({ title: "Xod is still running",
          body: `It keeps working on your tasks in the ${process.platform === "darwin" ? "menu bar" : "tray"}. Quit it from there.` }).show();
      }
    }
    if (shouldShedOnClose(prefs)) return;
    e.preventDefault();
    mainWindow.hide();
  });
  mainWindow.on("closed", () => {
    mainWindow = null;
    if (!quitting && tray && shouldShedOnClose(loadPrefs())) setQuietDesktop(true);
  });
}

// ------------------------------------------------------------------ tray (menu bar on a Mac)

const loginItemsWork = () => PACKAGED;      // from source it would register Electron itself, not Xod
let museState = null;     // the Muse approvals switch, as /api/crew/settings/auto-approve last said
async function setMuse(body) {
  const r = await post(`${appUrl}/api/crew/settings/auto-approve`, body);
  try { if (r && r.status === 200) museState = JSON.parse(r.body); } catch (e) { /* keep the last one */ }
  if (tray && !tray.isDestroyed()) tray.setContextMenu(trayMenu(lastCounts));
}
function museMenu() {
  const m = museState;
  if (!m || !m.backend) return [];
  const mode = m.mode || "off", paused = !!m.paused_until;
  const pick = (value, label) => ({ label, type: "radio", checked: mode === value, click: () => setMuse({ mode: value }) });
  const head = paused ? "Muse approvals: paused" : mode === "off" ? "Muse approvals: off"
    : mode === "away" ? (m.pressing_now ? "Muse approvals: on (you're away)" : "Muse approvals: when you're away") : "Muse approvals: always";
  return [{ label: head, submenu: [
    pick("off", "Off (every card waits for me)"),
    pick("away", "Only when I'm away"),
    pick("always", "Always"),
    { type: "separator" },
    paused ? { label: "Resume", click: () => setMuse({ mode: "resume" }) }
      : { label: "Pause for 1 hour", enabled: mode !== "off", click: () => setMuse({ mode: "pause", pause_minutes: 60 }) },
  ] }];
}

let lastCounts = null;
function trayMenu(counts) {
  const prefs = loadPrefs();
  const waiting = (counts && counts.waiting) || 0, working = ((counts && counts.working) || 0) + ((counts && counts.queued) || 0);
  let atLogin = false;
  try { atLogin = app.getLoginItemSettings().openAtLogin; } catch (e) { /* unsupported */ }
  return Menu.buildFromTemplate([
    { label: "Open Xod", click: showWindow },
    ...(waiting ? [{ label: `${waiting} waiting for you`, click: showWindow }] : []),
    ...(working ? [{ label: `${working} task${working === 1 ? "" : "s"} running`, enabled: false }] : []),
    { type: "separator" },
    ...museMenu(),
    { label: "Run in background on close", type: "checkbox", checked: !!prefs.background,
      click: async (item) => {
        await updatePrefs({ background: item.checked, light_background: item.checked });
        if (!item.checked) showWindow();
        else if (shouldShedOnClose(loadPrefs()) && mainWindow && !mainWindow.isVisible()) mainWindow.close();
        else if (!mainWindow && shouldShedOnClose(loadPrefs())) setQuietDesktop(true);
      } },
    { label: "Release window memory in background", type: "checkbox", checked: !!prefs.lightBackground,
      enabled: !!prefs.background, click: async (item) => {
        await updatePrefs({ light_background: item.checked });
        if (shouldShedOnClose(loadPrefs()) && mainWindow && !mainWindow.isVisible()) mainWindow.close();
        if (!mainWindow) setQuietDesktop(shouldShedOnClose(loadPrefs()));
      } },
    // The same switch as Settings and `xod mode` (app/services/run_mode.py): saved in desktop.json.
    { label: "Start headless next time (no window; use the terminal or Open Xod)", type: "checkbox", checked: !!loadPrefs().headless,
      click: (item) => updatePrefs({ headless: item.checked }) },
    { label: "Lightweight server (applies when Xod restarts)", type: "checkbox", checked: !!loadPrefs().lightweight,
      click: (item) => updatePrefs({ lightweight: item.checked }) },
    { label: "Start Xod when I log in", type: "checkbox", checked: atLogin, enabled: loginItemsWork(),
      click: (item) => app.setLoginItemSettings({ openAtLogin: item.checked, args: ["--hidden"] }) },
    { type: "separator" },
    { label: "Quit Xod, keep the server running", click: () => { detachServer = true; quitting = true; app.quit(); } },
    { label: "Quit Xod", click: () => { quitting = true; app.quit(); } },
  ]);
}

function createTray() {
  try {
    const file = path.join(__dirname, "build", "icon.png");
    let img = nativeImage.createFromPath(file).resize({ width: process.platform === "darwin" ? 18 : 16 });
    tray = new Tray(img);
    tray.setToolTip("Xod");
    tray.setContextMenu(trayMenu());
    tray.on("click", () => { if (process.platform !== "darwin") showWindow(); });
    // What's going on, at a glance: tasks waiting for an OK, or running.
    const refresh = async () => {
      if (quietDesktop) setQuietDesktop(true);
      const r = await get(`${appUrl}/api/tasks/counts`, 3000);
      let counts = null;
      try { counts = r && r.status === 200 ? JSON.parse(r.body) : null; } catch (e) { /* not answering: skip */ }
      const m = await get(`${appUrl}/api/crew/settings/auto-approve`, 3000);
      try { if (m && m.status === 200) museState = JSON.parse(m.body); } catch (e) { /* keep the last one */ }
      if (!tray || tray.isDestroyed()) return;
      lastCounts = counts;
      tray.setContextMenu(trayMenu(counts));
      const waiting = (counts && counts.waiting) || 0;
      tray.setToolTip(waiting ? `Xod: ${waiting} waiting for you` : "Xod");
    };
    setTimeout(refresh, 5000).unref();     // the menu's Muse approvals item shows once Xod answers, not 20s later
    setInterval(refresh, 20000).unref();
  } catch (e) {
    tray = null;     // no tray on this desktop: closing the window quits, as before
  }
}

// ------------------------------------------------------------------ talking to Xod

// While Xod is listening (a conversation, or waiting for "Hey Xod"), keep the page running at full
// speed in the background: macOS would otherwise slow its timers once the window isn't in front.
ipcMain.on("xod:listening", (e, on) => {
  if (!mainWindow || e.sender !== mainWindow.webContents) return;
  e.sender.setBackgroundThrottling(!on);
});

// "Launch it": an app Xod built opens in its own window, sandboxed, with no bridge to Xod.
// Each one is a full Chromium window (~150-300 MB), so they are capped (memory.js):
// opening one past the cap closes the least recently used, and the memory watchdog
// closes excess ones on a soft shed. Reopening an app whose window closed is one click.
const appWindows = new Map();     // key -> { win, lastUsedAt }
function closeAppWindow(key) {
  const ent = appWindows.get(key);
  appWindows.delete(key);
  if (ent && !ent.win.isDestroyed()) ent.win.destroy();
}
function closeExcessAppWindows() {
  const entries = [...appWindows].map(([key, v]) => ({ key, lastUsedAt: v.lastUsedAt }));
  for (const key of mem.lruExcess(entries, mem.APP_WINDOW_CAP)) closeAppWindow(key);
}
ipcMain.on("xod:open-app", (e, url, title) => {
  if (!mainWindow || e.sender !== mainWindow.webContents || typeof url !== "string") return;
  const full = new URL(url, appUrl).toString();
  if (!isPreviewUrl(full)) return;
  const key = new URL(full).pathname.split("/").slice(0, 4).join("/");      // one window per app
  const existing = appWindows.get(key);
  if (existing && !existing.win.isDestroyed()) { existing.lastUsedAt = Date.now(); existing.win.loadURL(full); existing.win.focus(); return; }
  appWindows.delete(key);
  for (const k of mem.lruExcess([...appWindows].map(([key2, v]) => ({ key: key2, lastUsedAt: v.lastUsedAt })), mem.APP_WINDOW_CAP - 1)) closeAppWindow(k);
  const w = trackWindow(new BrowserWindow({
    width: 1100, height: 760, minWidth: 360, minHeight: 300, title: String(title || "App").slice(0, 80),
    backgroundColor: "#000000", webPreferences: { ...SECURE_PREFS },
  }));
  w.on("page-title-updated", (ev) => ev.preventDefault());
  w.loadURL(full);
  appWindows.set(key, { win: w, lastUsedAt: Date.now() });
  w.on("focus", () => { const ent = appWindows.get(key); if (ent) ent.lastUsedAt = Date.now(); });
  w.on("closed", () => appWindows.delete(key));
});

// ------------------------------------------------------------------ memory watchdog
//
// The 2026-12-06 blow-up (docs/MEMORY-DIAGNOSIS-2026-12-06.md): the page never
// reloads in background mode, its DOM and decoded images grew for days, and the app
// reached 8.92 GB before macOS paused it. The policy lives in memory.js; this is
// the wiring. Sheds and resets are logged to logs/memory.log in the data dir, so
// the next growth curve is attributable instead of anecdotal.
const MEMORY_LOG = path.join(DATA_DIR, "logs", "memory.log");
function memoryLog(line) {
  try {
    fs.mkdirSync(path.dirname(MEMORY_LOG), { recursive: true });
    fs.appendFileSync(MEMORY_LOG, `${new Date().toISOString()} ${line}\n`);
  } catch (e) { /* logging must never break the app */ }
}
let lastSoftShedAt = 0, lastResetAt = 0;
function resetMainWindow() {
  if (!mainWindow || mainWindow.isDestroyed()) return;
  keepHiddenOnce = true;               // only ever called while hidden (memory.js decides)
  mainWindow.destroy();                // 'closed' clears mainWindow; the page's state lives in the server
  showMain();
}
function startMemoryWatchdog() {
  memoryLog(`watchdog on: soft shed at ${mem.SOFT_LIMIT_MB} MB, renderer reset at ${mem.HARD_LIMIT_MB} MB (hidden window only), preview windows capped at ${mem.APP_WINDOW_CAP}`);
  const tick = () => {
    let total = 0;
    try { total = mem.totalMB(app.getAppMetrics()); } catch (e) { return; }
    const win = mainWindow && !mainWindow.isDestroyed() ? mainWindow : null;
    const action = mem.decideShed({ totalMB: total, windowVisible: !!(win && win.isVisible()) });
    if (action === "none") return;
    const now = Date.now();
    if (action === "reset" && mem.due(lastResetAt, now, mem.RESET_COOLDOWN_MS)) {
      lastResetAt = now; lastSoftShedAt = now;
      memoryLog(`renderer reset: footprint ${Math.round(total)} MB with the window hidden`);
      resetMainWindow();
      return;
    }
    if (mem.due(lastSoftShedAt, now, mem.SOFT_COOLDOWN_MS)) {
      lastSoftShedAt = now;
      memoryLog(`soft shed: footprint ${Math.round(total)} MB`);
      session.defaultSession.clearCache().catch(() => {});
      if (win) win.webContents.send("xod:memory-shed", { level: "soft", totalMB: Math.round(total) });
      closeExcessAppWindows();
    }
  };
  setInterval(tick, mem.CHECK_MS).unref();
}

// After a crash or force quit, macOS offers to reopen the app's windows. The shell
// only ever wants its own: anything open at startup that this launch did not create
// is closed, so a relaunch comes back with the main window (the active chat) only.
function auditWindows() {
  for (const w of BrowserWindow.getAllWindows()) {
    if (!ourWindows.has(w)) {
      memoryLog("closing a window this launch did not open (crash restore)");
      try { w.destroy(); } catch (e) { /* already gone */ }
    }
  }
}

// ⌃⌥Space from any app starts (or ends) a conversation. Xod answers out loud, so the window
// doesn't need to come forward; it's only shown (without taking focus) if it was minimized.
const TALK_SHORTCUT = "Control+Alt+Space";
function registerTalkShortcut() {
  try {
    globalShortcut.register(TALK_SHORTCUT, () => {
      if (!mainWindow) { showWindow(); return; }     // headless, or the window was shed: the shortcut brings Xod back
      if (mainWindow.isMinimized()) mainWindow.showInactive();
      mainWindow.webContents.send("xod:talk");
    });
  } catch (e) { /* taken by another app: the in-app button and "Hey Xod" still work */ }
}

// Opened straight from the download (the disk image or Downloads)? Offer to install it properly.
function offerMoveToApplications() {
  if (!PACKAGED || process.platform !== "darwin" || app.isInApplicationsFolder()) return false;
  const choice = dialog.showMessageBoxSync({
    type: "question",
    buttons: ["Move to Applications", "Not now"],
    defaultId: 0, cancelId: 1,
    message: "Install Xod in your Applications folder?",
    detail: "Then you can open it from Launchpad, Spotlight or the Dock like any other app.",
  });
  if (choice !== 0) return false;
  try {
    return app.moveToApplicationsFolder({
      conflictHandler: (type) => type === "exists"
        ? dialog.showMessageBoxSync({ type: "question", buttons: ["Replace", "Cancel"], defaultId: 0, cancelId: 1,
            message: "An older Xod is already in Applications. Replace it?" }) === 0
        : true,
    });
  } catch (e) {
    dialog.showErrorBox("Couldn't move Xod", String(e.message || e));
    return false;
  }
}

// The standard Mac menus, plus "Check for Updates…" (electron/updater.js). Windows gets a plain File menu
// (the Mac-only items like Services and Hide don't exist there); the bar stays hidden until Alt is pressed.
function setMenu(checkForUpdates) {
  if (WIN) {
    Menu.setApplicationMenu(Menu.buildFromTemplate([
      { label: "File", submenu: [{ label: "Check for Updates…", click: checkForUpdates, enabled: app.isPackaged }, { type: "separator" }, { role: "quit" }] },
      { role: "editMenu" }, { role: "viewMenu" }, { role: "windowMenu" },
    ]));
    return;
  }
  Menu.setApplicationMenu(Menu.buildFromTemplate([
    { label: app.name, submenu: [
      { role: "about" },
      { label: "Check for Updates…", click: checkForUpdates, enabled: app.isPackaged },
      { type: "separator" }, { role: "services" }, { type: "separator" },
      { role: "hide" }, { role: "hideOthers" }, { role: "unhide" }, { type: "separator" }, { role: "quit" },
    ] },
    { role: "editMenu" },
    { role: "viewMenu" },
    { role: "windowMenu" },
  ]));
}

app.whenReady().then(async () => {
  if (offerMoveToApplications()) return;    // macOS relaunches it from Applications
  lockDown();
  writeAxTrust();
  setInterval(writeAxTrust, 15000).unref();
  // Screen capture belongs to this process: it is the identity macOS credits
  // with the app's Screen Recording grant. The backend asks this bridge for
  // captures instead of capturing on its own (AGE-98).
  if (process.platform === "darwin") {
    captureBridge = startCaptureBridge({ dataDir: DATA_DIR, appVersion: app.getVersion() });
  }
  if (!HEADLESS && !QUIET_LOGIN) showSplash();
  try {
    appUrl = await startServer();
    startLiveness();          // the activity timer's review supervises the backend from here (see LivenessReview)
    createTray();
    if (HEADLESS || (QUIET_LOGIN && tray)) {
      if (shouldShedOnClose(loadPrefs())) setQuietDesktop(true);
      // No window was ever made, so there is nothing to show or to keep hidden: the
      // window arrives when the person asks for it (tray, dock, a second launch).
      hiddenStartPending = false;
      if (process.platform === "darwin" && app.dock) app.dock.hide();
    } else {
      if (!tray) hiddenStartPending = false;
      showMain();
      if (startedHidden && splash && !splash.isDestroyed()) splash.close();
      if (startedHidden && tray && process.platform === "darwin" && app.dock) app.dock.hide();
    }
    registerTalkShortcut();
    startMemoryWatchdog();
    setTimeout(auditWindows, 5000).unref();
    const updates = updater.start(() => mainWindow, () => appUrl);
    setMenu(() => updates.menuCheck());
    // The page's version pill (app/static/js/updates.js): status, "Check now", "Update". Only Xod's own page.
    const fromXod = (ev) => isXodPage(ev.senderFrame ? ev.senderFrame.url : ev.sender.getURL());
    ipcMain.handle("xod:update-status", (ev) => (fromXod(ev) ? updates.status() : null));
    ipcMain.handle("xod:update-check", (ev) => (fromXod(ev) ? updates.check() : null));
    ipcMain.handle("xod:update-install", (ev) => (fromXod(ev) ? updates.install() : null));
    updates.onState((st) => { if (mainWindow && !mainWindow.isDestroyed()) mainWindow.webContents.send("xod:update-state", st); });
  } catch (err) {
    dialog.showErrorBox("Xod couldn't start", String(err.message || err));
    app.quit();
  }
});

app.on("activate", () => showWindow());
// Hiding to the tray doesn't close the window, so this only happens with the tray off (or missing).
app.on("window-all-closed", () => { if (!loadPrefs().background || !tray) app.quit(); });
app.on("before-quit", (e) => {
  quitting = true;
  stopLiveness();
  if (!server) return;
  e.preventDefault();               // quit once the server is down (stopServer), then for real
  stopServer().then(() => app.quit());
});
// Asked to stop by a signal (kill, logout, a terminal's Ctrl+C): quit the usual way, so the
// server this shell started stops with it, instead of the shell vanishing and the server staying.
for (const sig of ["SIGTERM", "SIGINT", "SIGHUP"]) process.on(sig, () => app.quit());
app.on("will-quit", () => { globalShortcut.unregisterAll(); if (captureBridge) { captureBridge.stop(); captureBridge = null; } });
