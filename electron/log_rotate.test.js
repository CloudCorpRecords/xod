const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");
const { rotateLogIfNeeded, rotateLogInPlace } = require("./log_rotate");

test("rotateLogIfNeeded rotates on byte cap and enforces maxBackups retention", () => {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), "xod-logrot-"));
  const logFile = path.join(dir, "desktop-server.log");

  // Below cap: no rotation
  fs.writeFileSync(logFile, "a".repeat(500));
  assert.equal(rotateLogIfNeeded(logFile, 1024, 3), false);
  assert.equal(fs.existsSync(`${logFile}.1`), false);

  // Trigger 5 consecutive rotations -> only .1, .2, .3 should exist (never .4)
  for (let i = 1; i <= 5; i++) {
    fs.writeFileSync(logFile, String(i).repeat(1200));
    assert.equal(rotateLogIfNeeded(logFile, 1024, 3), true);
  }
  assert.equal(fs.existsSync(logFile), false);
  assert.equal(fs.existsSync(`${logFile}.1`), true);
  assert.equal(fs.existsSync(`${logFile}.2`), true);
  assert.equal(fs.existsSync(`${logFile}.3`), true);
  assert.equal(fs.existsSync(`${logFile}.4`), false);
  assert.ok(fs.readFileSync(`${logFile}.1`, "utf8").startsWith("5"));
  assert.ok(fs.readFileSync(`${logFile}.3`, "utf8").startsWith("3"));

  fs.rmSync(dir, { recursive: true, force: true });
});

test("rotateLogInPlace truncates active open file at cap and preserves backup", () => {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), "xod-logrot-live-"));
  const logFile = path.join(dir, "desktop-server.log");
  fs.writeFileSync(logFile, "x".repeat(2048));

  assert.equal(rotateLogInPlace(logFile, 1024, 2), true);
  assert.equal(fs.statSync(logFile).size, 0);
  assert.equal(fs.statSync(`${logFile}.1`).size, 2048);

  // Appending after copy-truncate continues cleanly
  fs.appendFileSync(logFile, "after-rotate\n");
  assert.equal(fs.readFileSync(logFile, "utf8"), "after-rotate\n");

  fs.rmSync(dir, { recursive: true, force: true });
});
