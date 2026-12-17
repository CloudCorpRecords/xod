// Updates itself. Xod asks GitHub for the latest release when it starts, every hour, and when you come
// back to the window; the page shows where things stand (the version pill at the bottom of the sidebar)
// with an Update button. A newer version downloads in the background and is checked: SHA-256 from the
// release's SHA256SUMS.txt, the app's version, bundle id and signature. "Update" then restarts into it;
// if you don't press it, it installs when you quit. Your data is outside the app
// (~/Library/Application Support/Xod), so an update never touches it.
//
// Electron's built-in updater needs an Apple Developer ID signature; Xod's .dmg is ad-hoc signed, so this
// swaps the app bundle itself: a small script waits for Xod to quit, moves the new Xod.app into place
// (keeping the old one until the new one is in), and opens it again.
//
// On Windows the release has an installer (Xod-<version>-x64-setup.exe, a per-user NSIS installer) instead:
// it's downloaded and checked against SHA256SUMS.txt the same way, then run silently when Xod quits, and it
// replaces the installed Xod in place (data in %APPDATA%\Xod is untouched) and opens it again.
//
// Automatic checks are off when "Tell me about new versions" is off, with XOD_NO_UPDATE_CHECK=1, or from
// source; pressing "Check now" always checks.
//
// Phase 5 (simplicity redesign): the update policy defaults to AUTOMATIC
// (services/updates.py). A newer version downloads in the background and
// installs on quit - the swap below - without ever prompting; the outcome
// is reported as a result card in Work when Xod next starts
// (services/self_maintenance.py note_update_if_changed). Only when the user
// turned automatic updates off does anything ask (the menu check's
// Update/Later dialog, the page's Update button).
const { app, dialog, shell } = require("electron");
const { spawn, spawnSync } = require("child_process");
const crypto = require("crypto");
const fs = require("fs");
const os = require("os");
const path = require("path");
const { Readable, Transform } = require("stream");
const { pipeline } = require("stream/promises");

const REPO = "CloudCorpRecords/xod";
const BUNDLE_ID = "dev.xod.desktop";
const FIRST_CHECK_MS = 8 * 1000;
const CHECK_EVERY_MS = 3600 * 1000;
const ON_FOCUS_AFTER_MS = 15 * 60 * 1000;
const WIN = process.platform === "win32";
const WORK = WIN ? path.join(os.tmpdir(), "Xod", "updates") : path.join(os.homedir(), "Library", "Caches", "Xod", "updates");

// What the page sees. state: idle | checking | uptodate | available | downloading | ready | installing | manual | error
let S = { state: "idle", current: app.getVersion(), latest: null, name: null, page: null, progress: 0, stage: "", bytesDone: 0, bytesTotal: 0, error: null, checkedAt: 0, packaged: app.isPackaged };
let ready = null;          // {version, appPath} once a checked update is staged
let rel = null;            // the latest release, when it's newer
let staging = null;        // the download in flight (a promise)
let installAfterStage = false;
let installing = false;
const listeners = [];

const ver = (v) => (String(v || "").match(/\d+/g) || [0]).slice(0, 3).map(Number);
const newer = (a, b) => { const x = ver(a), y = ver(b); for (let i = 0; i < 3; i++) { if ((x[i] || 0) !== (y[i] || 0)) return (x[i] || 0) > (y[i] || 0); } return false; };
const log = (...a) => console.log("[updater]", ...a);

// Guardian coordination (AGE-72). Xod Partner's update guardian runs a
// health battery after a swap and can roll the install back while the
// battery runs. If this updater's swap lands mid-verdict, the rollback can
// restore the pre-update snapshot over the newer install (the 2026-11-14
// mixed install), so the swap defers while the guardian's
// battery-in-progress marker is fresh. The marker reader is duplicated in
// bootstrap.js on purpose: that file may not import siblings before its
// own verdict. The Partner is macOS-only, so the marker lives in its
// Application Support state dir; on other platforms the read simply
// misses and nothing defers.
const GUARDIAN_BATTERY_MAX_AGE_MS = 20 * 60 * 1000;
function guardianStateDir(home = os.homedir()) {
  return path.join(home, "Library", "Application Support", "XodPartner");
}
function guardianBatteryActive(stateDir = guardianStateDir(), now = Date.now()) {
  try {
    const raw = fs.readFileSync(path.join(stateDir, "battery-in-progress.json"), "utf8");
    const at = Date.parse(JSON.parse(raw).at || "");
    return Number.isFinite(at) && now - at >= 0 && now - at < GUARDIAN_BATTERY_MAX_AGE_MS;
  } catch (e) { return false; }
}

function set(patch) {
  S = { ...S, ...patch };
  for (const fn of listeners) { try { fn(S); } catch (e) {} }
}

function currentBundle() {
  // .../Xod.app/Contents/MacOS/Xod → .../Xod.app
  return path.resolve(path.dirname(app.getPath("exe")), "..", "..");
}

function canReplace(bundle) {
  if (WIN) return true;                 // the installer replaces it, wherever it is
  if (!bundle.endsWith(".app") || bundle.includes("/AppTranslocation/") || bundle.startsWith("/Volumes/")) return false;
  try { fs.accessSync(path.dirname(bundle), fs.constants.W_OK); fs.accessSync(bundle, fs.constants.W_OK); return true; } catch (e) { return false; }
}

let autoPolicy = true;   // Phase 5: automatic unless /api/update says the user turned it off

async function enabled(appUrl) {
  if (process.env.XOD_NO_UPDATE_CHECK) return false;
  try {
    const r = await fetch(`${appUrl}/api/update`, { signal: AbortSignal.timeout(5000) });
    const j = await r.json();
    autoPolicy = j.automatic !== false;
    return j.enabled !== false;
  } catch (e) {
    return true;
  }
}

function parseFeedYaml(yamlText) {
  const out = { version: "", path: "", sha512: "", size: 0 };
  for (const rawLine of String(yamlText || "").split(/\r?\n/)) {
    const line = rawLine.trim();
    if (!line || line.startsWith("#")) continue;
    const mVer = line.match(/^version:\s*['"]?([^'"]+)['"]?$/);
    if (mVer && !out.version) out.version = mVer[1].trim().replace(/^v/i, "");
    const mPath = line.match(/^(?:path|-\s*url|url):\s*['"]?([^'"]+)['"]?$/);
    if (mPath && !out.path) out.path = mPath[1].trim();
    const mSha = line.match(/^sha512:\s*['"]?([^'"]+)['"]?$/);
    if (mSha && !out.sha512) out.sha512 = mSha[1].trim();
    const mSize = line.match(/^size:\s*(\d+)$/);
    if (mSize && !out.size) out.size = Number(mSize[1]) || 0;
  }
  return out;
}

function releaseFromFeedYaml(yamlText, repo = REPO) {
  const parsed = parseFeedYaml(yamlText);
  if (!parsed.version || !parsed.path) return null;
  const tag = `v${parsed.version}`;
  const base = `https://github.com/${repo}/releases/download/${tag}`;
  return {
    version: parsed.version,
    name: `Xod ${parsed.version}`,
    page: `https://github.com/${repo}/releases/tag/${tag}`,
    dmg: { name: parsed.path, browser_download_url: `${base}/${parsed.path}`, sha512: parsed.sha512 },
    sums: { name: "SHA256SUMS.txt", browser_download_url: `${base}/SHA256SUMS.txt` },
    source: "feed",
  };
}

async function latest() {
  // 1. Prefer the static latest.yml / latest-mac.yml feed published with every release
  //    (no GitHub REST API 60/hr rate limit and works identically on Windows & macOS).
  const feedFile = WIN ? "latest.yml" : "latest-mac.yml";
  try {
    const rf = await fetch(`https://github.com/${REPO}/releases/latest/download/${feedFile}`, {
      headers: { "User-Agent": "Xod-updater" }, redirect: "follow", signal: AbortSignal.timeout(12000),
    });
    if (rf.ok) {
      const feedRel = releaseFromFeedYaml(await rf.text(), REPO);
      if (feedRel) return feedRel;
    }
  } catch (_) { /* fall back to GitHub Releases API */ }

  // 2. Fallback to GitHub Releases API
  const r = await fetch(`https://api.github.com/repos/${REPO}/releases/latest`, {
    headers: { Accept: "application/vnd.github+json", "User-Agent": "Xod-updater" }, signal: AbortSignal.timeout(15000),
  });
  if (!r.ok) throw new Error(r.status === 403 ? "GitHub is limiting requests right now; try again in a bit" : `GitHub said ${r.status}`);
  const d = await r.json();
  const version = String(d.tag_name || "").replace(/^v/, "");
  const arch = process.arch === "arm64" ? "arm64" : "x64";
  // "dmg" is the download for this computer: the .dmg on a Mac, the setup .exe on Windows.
  const dmg = (d.assets || []).find((a) => (WIN ? a.name.endsWith(`-${arch}-setup.exe`) : a.name.endsWith(`-${arch}.dmg`)));
  const sums = (d.assets || []).find((a) => a.name === "SHA256SUMS.txt");
  return { version, name: d.name, page: d.html_url, dmg, sums, source: "api" };
}

async function download(url, dest, onBytes, tries = 3) {
  for (let i = 1; ; i++) {
    try {
      const r = await fetch(url, { headers: { "User-Agent": "Xod-updater" }, redirect: "follow", signal: AbortSignal.timeout(30 * 60 * 1000) });
      if (!r.ok || !r.body) throw new Error(`download failed (${r.status})`);
      const total = Number(r.headers.get("content-length")) || 0;
      let got = 0;
      const count = new Transform({ transform(chunk, _e, cb) { got += chunk.length; if (onBytes) onBytes(got, total); cb(null, chunk); } });
      await pipeline(Readable.fromWeb(r.body), count, fs.createWriteStream(dest));
      return;
    } catch (e) {
      if (i >= tries) throw e;
      await new Promise((r) => setTimeout(r, 1000 * i));   // a dropped connection: try again
    }
  }
}

function sha256(file) {
  return new Promise((resolve, reject) => {
    const h = crypto.createHash("sha256");
    fs.createReadStream(file).on("data", (c) => h.update(c)).on("end", () => resolve(h.digest("hex"))).on("error", reject);
  });
}

function run(cmd, args) {
  const r = spawnSync(cmd, args, { encoding: "utf8" });
  if (r.status !== 0) throw new Error(`${path.basename(cmd)} failed: ${(r.stderr || r.stdout || "").trim().slice(0, 300)}`);
  return (r.stdout || "").trim();
}

function plist(appPath, key) {
  return run("/usr/bin/plutil", ["-extract", key, "raw", "-o", "-", path.join(appPath, "Contents", "Info.plist")]);
}

// Download, verify and unpack; returns the staged Xod.app.
async function stage(release, onProgress) {
  if (!newer(release.version, app.getVersion())) {
    throw new Error(`forward-only floor: refusing to stage ${release.version} over installed ${app.getVersion()}`);
  }
  fs.rmSync(WORK, { recursive: true, force: true });
  fs.mkdirSync(WORK, { recursive: true });
  if (!release.sums) throw new Error("the release has no SHA256SUMS.txt to check the download against");
  const dmgPath = path.join(WORK, release.dmg.name);
  log("downloading", release.dmg.name);
  let lastEmit = 0;
  await download(release.dmg.browser_download_url, dmgPath, (got, total) => {
    if (!onProgress || !total) return;
    const now = Date.now();
    if (now - lastEmit >= 150 || got >= total) {
      lastEmit = now;
      onProgress({ progress: got / total, stage: "downloading", bytesDone: got, bytesTotal: total });
    }
  });
  if (onProgress) onProgress({ progress: 1, stage: "verifying" });
  const sumsPath = path.join(WORK, "SHA256SUMS.txt");
  await download(release.sums.browser_download_url, sumsPath);
  const line = fs.readFileSync(sumsPath, "utf8").split("\n").find((l) => l.trim().endsWith(release.dmg.name));
  const want = line && line.trim().split(/\s+/)[0].toLowerCase();
  const got = await sha256(dmgPath);
  if (!want || want !== got) throw new Error("the download's checksum doesn't match the release");
  if (WIN) return dmgPath;              // the checked installer; it runs when Xod quits (swap)
  if (onProgress) onProgress({ progress: 1, stage: "unpacking" });
  const mnt = fs.mkdtempSync(path.join(os.tmpdir(), "xod-update-"));
  const staged = path.join(WORK, "Xod.app");
  run("/usr/bin/hdiutil", ["attach", "-nobrowse", "-readonly", "-noautoopen", "-mountpoint", mnt, dmgPath]);
  try {
    run("/usr/bin/ditto", [path.join(mnt, "Xod.app"), staged]);
  } finally {
    spawnSync("/usr/bin/hdiutil", ["detach", mnt, "-quiet"]);
  }
  fs.rmSync(dmgPath, { force: true });
  if (plist(staged, "CFBundleIdentifier") !== BUNDLE_ID) throw new Error("the downloaded app isn't Xod");
  const v = plist(staged, "CFBundleShortVersionString");
  if (v !== release.version) throw new Error(`the downloaded app is version ${v}, not ${release.version}`);
  run("/usr/bin/codesign", ["--verify", "--deep", "--strict", staged]);
  spawnSync("/usr/bin/xattr", ["-dr", "com.apple.quarantine", staged]);
  return staged;
}

function buildWinInstallScript(installDir, installerPath, relaunch, logPath) {
  const esc = (s) => String(s || "").replace(/'/g, "''");
  const dir = esc(installDir);
  const exe = esc(installerPath);
  const logFile = esc(logPath);
  // oneClick:true + runAfterFinish:true in package.json: when the user clicks
  // "Restart to update" (relaunch=true), run without /S so the one-click NSIS
  // progress window is visible (no clicks needed) and relaunches Xod when done.
  // Passing /S hides the 250 MB extraction for ~4-5 minutes, causing users to
  // reopen the old Xod mid-install and abort the update.
  const startCmd = relaunch
    ? `$proc = Start-Process -FilePath '${exe}' -PassThru`
    : `$proc = Start-Process -FilePath '${exe}' -ArgumentList @('/S') -PassThru`;
  return [
    `$log = '${logFile}'`,
    "New-Item -ItemType Directory -Force -Path (Split-Path -Parent $log) | Out-Null",
    `"$(Get-Date -Format o) starting windows update: $('${exe}')" | Out-File -FilePath $log -Append -Encoding utf8`,
    "$deadline = (Get-Date).AddSeconds(15)",
    "$busy = @()",
    "while ((Get-Date) -lt $deadline) {",
    `  $busy = @(Get-CimInstance Win32_Process | Where-Object { $_.ExecutablePath -and $_.ExecutablePath.StartsWith('${dir}', [System.StringComparison]::OrdinalIgnoreCase) })`,
    "  if ($busy.Count -eq 0) { break }",
    "  Start-Sleep -Milliseconds 500",
    "}",
    "if ($busy.Count -gt 0) {",
    '  "$(Get-Date -Format o) stopping lingering installDir processes: $(($busy | ForEach-Object { \"$($_.Name):$($_.ProcessId)\" }) -join \", \")" | Out-File -FilePath $log -Append -Encoding utf8',
    "  foreach ($p in $busy) { Stop-Process -Id $p.ProcessId -Force -ErrorAction SilentlyContinue }",
    "  $releaseDeadline = (Get-Date).AddSeconds(5)",
    "  while ((Get-Date) -lt $releaseDeadline) {",
    `    $left = @(Get-CimInstance Win32_Process | Where-Object { $_.ExecutablePath -and $_.ExecutablePath.StartsWith('${dir}', [System.StringComparison]::OrdinalIgnoreCase) })`,
    "    if ($left.Count -eq 0) { break }",
    "    Start-Sleep -Milliseconds 250",
    "  }",
    "}",
    startCmd,
    "$proc.WaitForExit()",
    '"$(Get-Date -Format o) installer exited with code $($proc.ExitCode)" | Out-File -FilePath $log -Append -Encoding utf8',
  ].join("\r\n");
}

// A detached script swaps the bundles after this process exits, then (optionally) opens Xod again.
function swap(relaunch) {
  if (!ready || installing) return false;
  if (!newer(ready.version, app.getVersion())) {
    log("swap refused (forward-only floor): staged", ready.version, "is not newer than installed", app.getVersion());
    ready = null;
    return false;
  }
  if (guardianBatteryActive()) {
    // AGE-72: never swap into the middle of the guardian's verdict on the
    // current install. The staged update stays ready and installs on a
    // later quit, once the verdict has landed.
    log("swap deferred: the update guardian is checking the current install; the staged update stays ready");
    return false;
  }
  installing = true;
  if (WIN) {
    // Silent per-user install over the current one; --force-run opens Xod again afterwards.
    // The installer replaces files in the install folder, so it must not start until Xod's own
    // processes (and any external MCP processes running out of installDir) are gone: NSIS /S
    // fails silently if python.exe or DLLs in the install folder are file-locked.
    const installDir = path.dirname(app.getPath("exe"));
    const logPath = path.join(path.dirname(WORK), "updater-install.log");
    const psScript = buildWinInstallScript(installDir, ready.appPath, relaunch, logPath);
    const encoded = Buffer.from(psScript, "utf16le").toString("base64");
    const child = spawn(
      "powershell",
      ["-NoProfile", "-WindowStyle", "Hidden", "-EncodedCommand", encoded],
      { detached: true, stdio: "ignore", windowsHide: true }
    );
    child.unref();
    log("installing", ready.version, relaunch ? "(then reopening)" : "(on quit)", "once Xod has exited");
    return true;
  }
  const target = currentBundle();
  const script = path.join(WORK, "install.sh");
  fs.writeFileSync(script, `#!/bin/bash
# Written by Xod's updater (electron/updater.js).
PID="$1"; NEW="$2"; OLD="$3"; RELAUNCH="$4"
for i in $(seq 1 120); do kill -0 "$PID" 2>/dev/null || break; sleep 0.5; done
BACKUP="$OLD.previous"
rm -rf "$BACKUP"
if mv "$OLD" "$BACKUP" && mv "$NEW" "$OLD"; then
  rm -rf "$BACKUP"
else
  [ -d "$OLD" ] || mv "$BACKUP" "$OLD"
fi
[ "$RELAUNCH" = "1" ] && open "$OLD"
`, { mode: 0o700 });
  const child = spawn("/bin/bash", [script, String(process.pid), ready.appPath, target, relaunch ? "1" : "0"], { detached: true, stdio: "ignore" });
  child.unref();
  log("installing", ready.version, "into", target, relaunch ? "(then reopening)" : "(on quit)");
  return true;
}

function restartInto() {
  set({ state: "installing", progress: 1, stage: "installing" });
  if (swap(true)) { setTimeout(() => app.quit(), 300); return; }
  // The swap did not start (AGE-72 deferral): do not sit in "installing"
  // and do not quit into nothing. The update stays ready and installs on
  // a later quit.
  set({ state: "ready", progress: 1, stage: "ready", error: "The update is ready, but the update guardian is checking the current install right now; it will install on a later quit." });
}

// Starts (or joins) the background download of the newer release.
function startStaging() {
  if (staging || ready || !rel) return staging;
  set({ state: "downloading", progress: 0, stage: "downloading", bytesDone: 0, bytesTotal: 0, error: null });
  staging = stage(rel, (p) => {
    if (typeof p === "number") set({ state: "downloading", progress: p, stage: "downloading" });
    else set({ state: "downloading", ...p });
  })
    .then((appPath) => {
      ready = { version: rel.version, appPath };
      set({ state: "ready", progress: 1, stage: "ready", error: null });
      if (installAfterStage) restartInto();
    })
    .catch((e) => {
      log("download failed:", e.message || e);
      installAfterStage = false;
      set({ state: "error", stage: "", error: `Couldn't download ${rel.version}: ${e.message || e}` });
    })
    .finally(() => { staging = null; });
  return staging;
}

let checking = null;
async function check({ manual = false, appUrl = "" } = {}) {
  if (!app.isPackaged) { set({ state: "idle", error: null }); return S; }
  if (installing) return S;
  if (checking) return checking;
  if (ready) { set({ state: "ready" }); return S; }
  if (staging) return S;
  checking = (async () => {
    try {
      if (!manual && !(await enabled(appUrl))) return S;
      set({ state: "checking", error: null });
      const r = await latest();
      const checkedAt = Date.now();
      if (!newer(r.version, app.getVersion())) {
        rel = null;
        set({ state: "uptodate", latest: r.version, name: r.name, page: r.page, checkedAt });
        return S;
      }
      rel = r;
      if (!r.dmg || !canReplace(currentBundle())) {
        set({ state: "manual", latest: r.version, name: r.name, page: r.page, checkedAt,
              error: WIN ? "There's no Windows installer in this release yet. Download it from the release page."
                     : "Xod can't replace itself where it's installed. Download it and drag it to Applications." });
        return S;
      }
      set({ state: "available", latest: r.version, name: r.name, page: r.page, checkedAt });
      startStaging();     // download in the background, so "Update" is one click
      return S;
    } catch (e) {
      log("check failed:", e.message || e);
      set({ state: "error", error: `Couldn't check for updates: ${e.message || e}`, checkedAt: Date.now() });
      return S;
    } finally {
      checking = null;
    }
  })();
  return checking;
}

// "Update": restart into the new version now (downloading first if it isn't ready yet).
async function install() {
  if (installing) return S;
  if (ready) { restartInto(); return S; }
  if (S.state === "manual" && S.page) { shell.openExternal(S.page); return S; }
  if (!rel) await check({ manual: true });
  if (ready) { restartInto(); return S; }
  if (!rel || S.state === "manual") return S;
  installAfterStage = true;
  startStaging();
  return S;
}

function start(getWin, getAppUrl) {
  if (!app.isPackaged) return { status: () => S, check: async () => S, install: async () => S, onState: () => {}, menuCheck: () => {} };
  setTimeout(() => check({ appUrl: getAppUrl() }), FIRST_CHECK_MS);
  setInterval(() => check({ appUrl: getAppUrl() }), CHECK_EVERY_MS).unref();
  app.on("browser-window-focus", () => { if (Date.now() - (S.checkedAt || 0) > ON_FOCUS_AFTER_MS) check({ appUrl: getAppUrl() }); });
  app.on("before-quit", () => { if (ready && !installing) swap(false); });   // not pressed: install on the way out

  // Xod → Check for Updates…: check now and say what happened.
  async function menuCheck() {
    const st = await check({ manual: true, appUrl: getAppUrl() });
    const win = getWin();
    const show = (o) => (win && !win.isDestroyed() ? dialog.showMessageBox(win, o) : dialog.showMessageBox(o));
    if (st.state === "uptodate") return show({ type: "info", message: "Xod is up to date", detail: `You have the newest version, ${S.current}.` });
    if (st.state === "error") return show({ type: "warning", message: "Couldn't check for updates", detail: st.error || "" });
    if (st.state === "manual") {
      const { response } = await show({ type: "info", buttons: ["Download", "Later"], defaultId: 0, cancelId: 1, message: `Xod ${st.latest} is out`, detail: st.error });
      if (response === 0) shell.openExternal(st.page);
      return;
    }
    if (autoPolicy) {
      // Automatic: no decision to ask for. It downloads in the background
      // and installs when Xod quits; Work reports the outcome afterwards.
      return show({ type: "info", message: `Xod ${st.latest} is out`, detail: `You have ${S.current}. Automatic updates are on, so it installs itself when Xod quits — nothing to do.` });
    }
    const { response } = await show({ type: "info", buttons: ["Update", "Later"], defaultId: 0, cancelId: 1, message: `Xod ${st.latest} is out`,
      detail: `You have ${S.current}. Update downloads it, checks it and restarts Xod. Your chats, projects and settings stay as they are.` });
    if (response === 0) install();
  }

  return {
    status: () => S,
    check: () => check({ manual: true, appUrl: getAppUrl() }),
    install,
    onState: (fn) => listeners.push(fn),
    menuCheck,
  };
}

module.exports = { start, _test: { newer, parseFeedYaml, releaseFromFeedYaml, canReplace, buildWinInstallScript, stage, swap, check, install, guardianBatteryActive, guardianStateDir, status: () => S, onState: (fn) => listeners.push(fn), setReady: (r) => { ready = r; } } };
