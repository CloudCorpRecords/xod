// Optional CPU distribution. Set XOD_CPU_BUNDLE_DIR to the directory with
// the pinned Windows executable and the Underkeel MIT LICENSE, then run
// electron-builder --config scripts/windows-cpu.cjs --win nsis --x64 --publish never
const fs = require("node:fs");
const path = require("node:path");
const crypto = require("node:crypto");
const base = require("../package.json").build;

const folder = process.env.XOD_CPU_BUNDLE_DIR;
if (!folder || !path.isAbsolute(folder)) throw new Error("Set an absolute XOD_CPU_BUNDLE_DIR");
const source = fs.readFileSync(path.join(__dirname, "../../app/services/underkeel_engine.py"), "utf8");
const name = /^BUNDLED_CPU = "(underkeel-[\w.-]+-cpu\.exe)"/m.exec(source)?.[1];
const checksum = /^BUNDLED_CPU_SHA256 = "([0-9a-f]{64})"/m.exec(source)?.[1];
if (!name || !checksum) throw new Error("Missing pinned CPU engine metadata");
const binary = path.join(folder, name);
if (crypto.createHash("sha256").update(fs.readFileSync(binary)).digest("hex") !== checksum)
  throw new Error("Underkeel binary checksum mismatch");
const license = fs.readFileSync(path.join(folder, "LICENSE"), "utf8");
if (!license.includes("MIT License") || !license.includes("Underkeel Contributors"))
  throw new Error("Underkeel license missing");
module.exports = {
  ...base,
  extraResources: [...base.extraResources, { from: folder, to: "underkeel", filter: [name, "LICENSE"] }],
};
