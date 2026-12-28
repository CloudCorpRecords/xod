const test = require("node:test");
const assert = require("node:assert/strict");
const { execFileSync } = require("node:child_process");
const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");
const Module = require("node:module");

// Stub electron so updater.js loads cleanly in plain Node test runs
const origLoad = Module._load;
let fakeVersion = "1.1.12";
Module._load = function (req, parent, isMain) {
  if (req === "electron") {
    return {
      app: { getVersion: () => fakeVersion, isPackaged: true, getPath: () => "/Applications/Xod.app/Contents/MacOS/Xod" },
      dialog: { showMessageBox: async () => ({ response: 1 }) },
      shell: { openExternal: () => {} },
    };
  }
  return origLoad.apply(this, arguments);
};

const updater = require("./updater")._test;
const GEN_SCRIPT = path.resolve(__dirname, "..", "scripts", "generate_update_feeds.py");

test("generate_update_feeds.py emits valid latest-mac.yml and latest.yml and updater detects 1.1.59 from 1.1.12", () => {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), "xod-feed-"));
  const macDmg = path.join(dir, "Xod-1.1.59-arm64.dmg");
  const winExe = path.join(dir, "Xod-1.1.59-x64-setup.exe");
  fs.writeFileSync(macDmg, "fake-mac-dmg-bytes-1.1.59");
  fs.writeFileSync(winExe, "fake-win-exe-bytes-1.1.59");

  const py = process.platform === "win32" ? "python" : "python3";
  execFileSync(py, [GEN_SCRIPT, "--version", "1.1.59", "--mac", macDmg, "--win", winExe, "--out-dir", dir]);

  const macYaml = fs.readFileSync(path.join(dir, "latest-mac.yml"), "utf8");
  const winYaml = fs.readFileSync(path.join(dir, "latest.yml"), "utf8");

  const macRel = updater.releaseFromFeedYaml(macYaml, "CloudCorpRecords/xod");
  const winRel = updater.releaseFromFeedYaml(winYaml, "CloudCorpRecords/xod");

  assert.equal(macRel.version, "1.1.59");
  assert.equal(macRel.dmg.name, "Xod-1.1.59-arm64.dmg");
  assert.match(macRel.dmg.browser_download_url, /releases\/download\/v1\.1\.59\/Xod-1\.1\.59-arm64\.dmg$/);
  assert.ok(macRel.dmg.sha512.length > 40);

  assert.equal(winRel.version, "1.1.59");
  assert.equal(winRel.dmg.name, "Xod-1.1.59-x64-setup.exe");
  assert.match(winRel.dmg.browser_download_url, /releases\/download\/v1\.1\.59\/Xod-1\.1\.59-x64-setup\.exe$/);

  // Older Razer build (1.1.12) and Mac build (1.1.58) detect 1.1.59 as newer
  assert.equal(updater.newer(winRel.version, "1.1.12"), true);
  assert.equal(updater.newer(macRel.version, "1.1.58"), true);

  // Stale feed (1.1.31) is NEVER newer than 1.1.58, and stage() refuses it
  assert.equal(updater.newer("1.1.31", "1.1.58"), false);
  fakeVersion = "1.1.58";
  assert.rejects(() => updater.stage({ version: "1.1.31", dmg: macRel.dmg, sums: macRel.sums }), /forward-only floor/);

  // swap() refuses a stale ready payload
  updater.setReady({ version: "1.1.31", appPath: "/tmp/fake" });
  assert.equal(updater.swap(false), false);

  fs.rmSync(dir, { recursive: true, force: true });
});

test("buildWinInstallScript stops lingering installDir processes, waits for installer exit, relaunches, and logs", () => {
  const relaunchScript = updater.buildWinInstallScript(
    "C:\\Users\\test\\AppData\\Local\\Programs\\xod-desktop",
    "C:\\Users\\test\\AppData\\Local\\Xod\\updates\\Xod-1.1.102-x64-setup.exe",
    true,
    "C:\\Users\\test\\AppData\\Local\\Xod\\updater-install.log"
  );
  assert.match(relaunchScript, /busy\[j\]\.Terminate\(\)/);
  assert.match(relaunchScript, /sh\.Run\('"' \+ installer \+ '"', 1, true\)/);
  assert.match(relaunchScript, /installer exited with code/);
  assert.match(relaunchScript, /sh\.Run\('"' \+ xodExe \+ '"', 1, false\)/);

  const silentScript = updater.buildWinInstallScript(
    "C:\\Users\\test\\AppData\\Local\\Programs\\xod-desktop",
    "C:\\Users\\test\\AppData\\Local\\Xod\\updates\\Xod-1.1.102-x64-setup.exe",
    false,
    "C:\\Users\\test\\AppData\\Local\\Xod\\updater-install.log"
  );
  assert.match(silentScript, /sh\.Run\('"' \+ installer \+ '" \/S', 0, true\)/);
});

test("Windows checks the installed file and only counts Xod.exe as relaunched", () => {
  const vm = require("node:vm");
  function simulate({ version = "1.1.104.0", background = "python.exe", relaunch = true, rc = 0, missing = false } = {}) {
    const dir = "C:\\Programs\\Xod";
    const script = updater.buildWinInstallScript(dir, "setup.exe", relaunch, "update.log", "1.1.104");
    const calls = [], notices = [], log = [];
    const fso = {
      FileExists: p => p === "setup.exe" || !missing,
      GetFileVersion: () => version,
      GetParentFolderName: () => "",
      OpenTextFile: () => ({ WriteLine: s => log.push(s), Close() {} })
    };
    const shell = { Run(cmd) { calls.push(cmd); return rc; }, Popup(msg) { notices.push(msg); } };
    const context = {
      ActiveXObject: function(name) { return name === "WScript.Shell" ? shell : fso; },
      GetObject: () => ({ ExecQuery() { return calls.length ? [{ExecutablePath: path.win32.join(dir, background)}] : []; } }),
      Enumerator: function(items) {
        let i = 0;
        this.atEnd = () => i >= items.length;
        this.moveNext = () => i++;
        this.item = () => items[i];
      },
      WScript: { Sleep() {}, Quit(code) { throw new Error("exit " + code); } }
    };
    let exit = "";
    try { vm.runInNewContext(script, context, { timeout: 1000 }); }
    catch (e) { exit = e.message; }
    assert.ok(log.some(line => line.includes("installer exited")));
    return { calls, notices, exit };
  }
  const ok = simulate();
  assert.equal(ok.exit, "");
  assert.deepEqual(ok.calls, ['"setup.exe"', '"C:\\Programs\\Xod\\Xod.exe"']);
  assert.equal(simulate({ background: "XOD.EXE" }).calls.length, 1);
  for (const [opts, code] of [[{ rc: 1 },4], [{ missing: true },5], [{ version: "1.1.103.0" },6]]) {
    const failed = simulate(opts);
    assert.equal(failed.exit, "exit " + code);
    assert.equal(failed.calls.length, 1);
    assert.equal(failed.notices.length, 1);
    assert.equal(simulate({ ...opts, relaunch: false }).notices.length, 0);
  }
});
