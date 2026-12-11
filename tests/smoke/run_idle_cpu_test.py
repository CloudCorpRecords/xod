"""
Idle CPU, 2026-12-11: live 1.1.91 unfocused burned ~60% of a core forever
(GPU 24%, renderer 18%, backend 11%, audio+main the rest, clean 60 s delta).
Three unconditional requestAnimationFrame loops kept the compositor at
display rate, calm mode's animation allowlist missed Tailwind pulses and
work spinners, the watcher's 1 s tick spawned ioreg twice and pgrep once,
and the status line pulled the full mission list every few seconds to count
three states. This pins the backend caches and the counts query, and checks
the renderer loops still gate their vsync.

  .venv/bin/python tests/smoke/run_idle_cpu_test.py
"""
import os
os.environ.setdefault("PYTHON_KEYRING_BACKEND", "tests.support.filekeyring.FileKeyring")
import sqlite3
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
TMP = Path(tempfile.mkdtemp(prefix="xod-idlecpu-"))
os.environ.update({"HOME": str(TMP), "XOD_DATA_DIR": str(TMP / "data"), "XOD_NO_UPDATE_CHECK": "1"})
(TMP / "data").mkdir()
sys.path.insert(0, str(ROOT))
results = []


def check(name, ok, detail=""):
    results.append((name, bool(ok)))
    print(f"  {'ok' if ok else 'FAIL'} {name}" + (f"  {detail}" if detail and not ok else ""), flush=True)


# --- lock state: ioreg once per cache window, not twice a second
from app.services import power
calls = []
power._mac_locked = lambda: calls.append(1) or False
power._win_locked = lambda: calls.append(1) or False
power._lock_cache.update(at=0.0, value=None)
if sys.platform in ("darwin", "win32"):
    vals = [power.is_locked() for _ in range(50)]
    check("is_locked caches (50 asks, 1 OS read)", len(calls) == 1 and vals == [False] * 50, f"calls={len(calls)}")
    power._lock_cache["at"] = time.monotonic() - power.LOCK_CACHE_SEC - 1
    power.is_locked()
    check("is_locked re-reads after the window", len(calls) == 2, f"calls={len(calls)}")
else:
    check("is_locked is None off Mac/Windows", power.is_locked() is None)

# --- Muse pid: pgrep once per cache window
from app.services import muse_backends as mb
spawns = []
class _R: stdout = "4242\n"
mb.subprocess.run = lambda *a, **k: spawns.append(1) or _R()
mb._mac_pid_cache.update(at=0.0, pid=None)
pids = [mb._mac_pid() for _ in range(50)]
check("_mac_pid caches (50 asks, 1 pgrep)", len(spawns) == 1 and pids == [4242] * 50, f"spawns={len(spawns)}")
mb._mac_pid_cache["at"] = time.monotonic() - mb.PID_CACHE_SEC - 1
mb._mac_pid()
check("_mac_pid re-reads after the window", len(spawns) == 2)

# --- mission counts: three states, scratch excluded, no subtasks loaded
from app.services import missions
db = sqlite3.connect(":memory:"); db.row_factory = sqlite3.Row
db.execute("CREATE TABLE missions (id TEXT, state TEXT, goal TEXT, origin TEXT)")
db.executemany("INSERT INTO missions VALUES (?,?,?,?)", [
    ("1", "running", "ship the thing", "user"), ("2", "running", "another", "user"),
    ("3", "paused", "needs you", "user"), ("4", "planning", "thinking", "user"),
    ("5", "running", "proving run", "smoke"), ("6", "done", "old", "user"),
    ("7", "paused", "eval one", "eval")])
db.commit()
class _NoClose:
    def __init__(self, c): self._c = c
    def execute(self, *a): return self._c.execute(*a)
    def close(self): pass
missions._conn = lambda: _NoClose(db)
got = missions.mission_counts()
check("mission_counts counts real states only", got == {"planning": 1, "running": 2, "paused": 1}, str(got))

# --- renderer: vsync is gated, calm pauses everything, polls are light
def src(p): return (ROOT / p).read_text()
check("mascot frame drops vsync when calm/hidden",
      'setTimeout(frame, 500)' in src("app/static/js/mascot.js") and 'setTimeout(frame, 250)' in src("app/static/js/mascot.js"))
check("powers tick drops vsync when not out", "if (F.out && !document.hidden" in src("app/static/js/powers.js"))
check("voice rings drop vsync when idle", "if (live && !document.hidden) requestAnimationFrame" in src("app/static/js/conversation.js"))
check("calm pauses every animation", "html.xod-calm *::after" in src("app/static/css/style.css"))
check("status line polls counts, not the mission list",
      "/api/missions/counts" in src("app/static/js/work.js") and 'api("/api/missions")' not in src("app/static/js/work.js"))
check("crew chip polls waiting only", "/api/crew?waiting=1" in src("app/static/js/crew.js"))
check("counts route registered before {mission_id}",
      src("app/main.py").index('"/api/missions/counts"') < src("app/main.py").index('"/api/missions/{mission_id}")'))

bad = [n for n, ok in results if not ok]
print(f"\n{len(results) - len(bad)}/{len(results)} passed" + (f"  FAILED: {bad}" if bad else ""))
sys.exit(1 if bad else 0)
