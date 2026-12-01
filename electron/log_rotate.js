// Bounded log rotation for Xod Desktop (desktop-server.log, liveness.log).
// Enforces a hard size cap (default 10 MiB) and fixed backup retention (default 3 files:
// .1, .2, .3) so logs can never grow unbounded (e.g. the 514 MB desktop-server.log incident).
const fs = require("fs");
const path = require("path");

const DEFAULT_MAX_BYTES = 10 * 1024 * 1024; // 10 MiB per log file
const DEFAULT_MAX_BACKUPS = 3;              // keep .1, .2, .3 (~40 MiB max total)

function shiftBackups(logFile, maxBackups) {
  for (let i = maxBackups; i >= 1; i--) {
    const src = i === 1 ? null : `${logFile}.${i - 1}`;
    const dst = `${logFile}.${i}`;
    if (i === maxBackups && fs.existsSync(dst)) {
      try { fs.unlinkSync(dst); } catch (_) {}
    }
    if (src && fs.existsSync(src)) {
      try { fs.renameSync(src, dst); } catch (_) {}
    }
  }
}

/**
 * Rotate `logFile` by rename when its size >= maxBytes (safe before opening the file).
 * Returns true if rotation occurred.
 */
function rotateLogIfNeeded(logFile, maxBytes = DEFAULT_MAX_BYTES, maxBackups = DEFAULT_MAX_BACKUPS) {
  try {
    if (!fs.existsSync(logFile)) return false;
    const st = fs.statSync(logFile);
    if (st.size < maxBytes) return false;
    fs.mkdirSync(path.dirname(logFile), { recursive: true });
    shiftBackups(logFile, maxBackups);
    if (maxBackups >= 1) {
      fs.renameSync(logFile, `${logFile}.1`);
    } else {
      fs.unlinkSync(logFile);
    }
    return true;
  } catch (_) {
    return false;
  }
}

/**
 * Copy-truncate rotation for an already-open log file held by a detached child process.
 * Copies the current file to `.1` (shifting older backups) and truncates the active file
 * in place so existing open file descriptors continue writing cleanly from byte 0.
 * Returns true if rotation occurred.
 */
function rotateLogInPlace(logFile, maxBytes = DEFAULT_MAX_BYTES, maxBackups = DEFAULT_MAX_BACKUPS) {
  try {
    if (!fs.existsSync(logFile)) return false;
    const st = fs.statSync(logFile);
    if (st.size < maxBytes) return false;
    fs.mkdirSync(path.dirname(logFile), { recursive: true });
    shiftBackups(logFile, maxBackups);
    if (maxBackups >= 1) {
      fs.copyFileSync(logFile, `${logFile}.1`);
    }
    fs.truncateSync(logFile, 0);
    return true;
  } catch (_) {
    return false;
  }
}

module.exports = {
  DEFAULT_MAX_BYTES,
  DEFAULT_MAX_BACKUPS,
  rotateLogIfNeeded,
  rotateLogInPlace,
};
