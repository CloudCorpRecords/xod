"""
The 2026-12-10 leak fix: autorelease pools around every macOS call batch, paced
card watchers, circuit breakers on failing polls, a coalesced engine status, a
kept-open settings read connection, bounded logs, and the footprint guardrail.

The regression that matters most is at the end, on a real Mac: the same
NSWorkspace + CGWindowList + accessibility-tree work the watchers do, run the
way the watchers now run it (inside a pool), must leave the physical footprint
flat. Without the pool that batch grew about 2 MB a round, every round, which
at watcher cadence was 52 MB a minute and 40.3 GB in 17.6 hours. Off macOS the
pool is a no-op and that section says so instead of pretending.

  .venv/bin/python tests/smoke/run_leak_fix_test.py
"""
import os
os.environ.setdefault("PYTHON_KEYRING_BACKEND", "tests.support.filekeyring.FileKeyring")
import asyncio
import gc
import json
import sys
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
TMP = Path(tempfile.mkdtemp(prefix="xod-leakfix-"))
os.environ.setdefault("XOD_SPEECH", "off")
os.environ.update({"HOME": str(TMP), "XOD_DATA_DIR": str(TMP / "data"), "XOD_NO_UPDATE_CHECK": "1"})
(TMP / "data").mkdir()
sys.path.insert(0, str(ROOT))
results = []


def check(name, ok, detail=""):
    results.append((name, bool(ok)))
    print(f"  {'✓' if ok else '✗'} {name}" + (f"  {detail}" if detail and not ok else ""), flush=True)


print("L1 the pool itself")
from app.services.objc_pool import autorelease_pool, pooled

@pooled
def _answer(x):
    return x + 1

check("pooled functions return their value on every platform", _answer(41) == 42)
with autorelease_pool():
    pass
check("the context manager opens and closes anywhere", True)
try:
    with autorelease_pool():
        raise ValueError("boom")
except ValueError:
    check("exceptions pass through the pool", True)

print("L2 watcher pacing: events, coalescing, backstop")
from app.services.watcher_pacing import Pacer

p = Pacer(backstop_sec=45, min_interval_sec=5)
check("never looked: due at once", p.due(now=1000.0))
p.mark(now=1000.0)
check("just looked, nothing changed: not due", not p.due(now=1010.0))
p.note_event(now=1002.0)
check("an event inside the minimum interval waits", not p.due(now=1004.0))
check("the same event is due at the interval boundary", p.due(now=1005.0))
p.mark(now=1005.0)
check("the walk answered the event", not p.due(now=1020.0))
check("the backstop covers an event that never came", p.due(now=1050.0))

q = Pacer(backstop_sec=45, min_interval_sec=10, settle_sec=3, max_event_delay_sec=45)
q.mark(now=1000.0); q.note_event(now=1005.0)
q.note_event(now=1010.0)
check("settle: events inside the quiet beat keep holding the walk", not q.due(now=1012.0))
check("settle: a quiet beat after the last event releases it", q.due(now=1013.0))
r = Pacer(backstop_sec=300, min_interval_sec=10, settle_sec=3, max_event_delay_sec=45)
r.mark(now=1000.0)
for t in range(1001, 1047):
    r.note_event(now=float(t))
check("settle: still holding while the first change is inside its allowance",
      not r.due(now=1045.0))
check("settle: a tree that never goes quiet still gets looked at in bounds",
      r.due(now=1046.0))

from app.services import muse_app
check("muse burst delay: settle beat when idle", muse_app._burst_delay(100.0, None) == muse_app.BURST_SETTLE)
check("muse burst delay: the rest of the interval right after a scan",
      abs(muse_app._burst_delay(101.0, 100.0) - (muse_app.MIN_SCAN_INTERVAL - 1.0)) < 1e-9)
from app.services import grokbot_app, muse_options
check("no watcher walks a tree every 5 seconds any more",
      grokbot_app.BACKSTOP_SEC >= 30 and muse_options.BACKSTOP_SEC >= 30
      and muse_app.MIN_SCAN_INTERVAL >= 5)

print("L3 the queue log says each thing once")
import logging
lines = []
class _Grab(logging.Handler):
    def emit(self, record):
        lines.append(record.getMessage())
muse_app.logger.addHandler(_Grab())
muse_app.logger.setLevel(logging.INFO)
muse_app._state["queue_logged"] = {}
card = {"title": "Approval request for Gmail", "what": "send a letter", "type": "Gmail",
        "button": "Allow", "pressed": False, "reason": "already pressed: not pressing again",
        "queue_class": "actionable"}
for _ in range(20):
    muse_app._queue_log([dict(card)], set())
check("the same already-pressed card twenty passes running logs once", len(lines) == 1, f"lines={len(lines)}")
muse_app._queue_log([], set())
muse_app._queue_log([dict(card)], set())
check("a card that left and returned logs again", len(lines) == 2, f"lines={len(lines)}")

print("L4 inbox circuit breaker")
from app.services import inbox_status as inbox

inbox.CACHE_DIR = TMP / "inbox"
calls = {"n": 0}
def _missing(src, days):
    calls["n"] += 1
    raise inbox.RouteError("route unavailable: /opt/hatch/bin/hatch_gws_cli not found on this host")
inbox._FETCHERS["gmail"] = _missing
src = {"key": "t-missing", "kind": "gmail", "account_id": "x"}
inbox.refresh_source(src, skip_if_younger_than=180)
for _ in range(5):
    inbox.refresh_source(src, skip_if_younger_than=180)
check("a missing binary is tried once, then disabled", calls["n"] == 1, f"calls={calls['n']}")
inbox.refresh_source(src, skip_if_younger_than=0)
check("an explicit refresh always tries", calls["n"] == 2, f"calls={calls['n']}")
def _flaky(src, days):
    calls["n"] += 1
    raise inbox.RouteError("exit 5: route slow")
inbox._FETCHERS["gmail"] = _flaky
src2 = {"key": "t-flaky", "kind": "gmail", "account_id": "x"}
d = inbox.refresh_source(src2, skip_if_younger_than=180)
n0 = calls["n"]
inbox.refresh_source(src2, skip_if_younger_than=180)
check("a failing route backs off instead of retrying every minute",
      calls["n"] == n0 and d.get("next_attempt_at", 0) > time.time() + 60)
check("the breaker opens again when the backoff runs out",
      not inbox._breaker_open(d, now=d["next_attempt_at"] + 1))
check("a missing route that appears re-enables its source",
      not inbox._breaker_open({"route_missing": str(TMP)}))

print("L5 mail pickup backoff")
from app.services import agent_mail
check("healthy mail checks at the normal poll", agent_mail._check_wait(0) == agent_mail.POLL_SECONDS)
check("failures back off exponentially to a cap",
      agent_mail._check_wait(1) == agent_mail.POLL_SECONDS * 2
      and agent_mail._check_wait(3) == agent_mail.POLL_SECONDS * 8
      and agent_mail._check_wait(50) == 1800)

print("L6 engine status coalescing, with a fresh read-back on force")
hits = {"n": 0}
STATUS = {"engine": "underkeel", "loaded_model": "phi4:mini", "busy": False,
          "weight_bytes": 2_480_000_000, "max_ctx": 8192}
class _H(BaseHTTPRequestHandler):
    def do_GET(self):
        hits["n"] += 1
        body = json.dumps(STATUS if self.path == "/api/status" else {"models": []}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)
    def log_message(self, *a):
        pass
server = ThreadingHTTPServer(("127.0.0.1", 0), _H)
threading.Thread(target=server.serve_forever, daemon=True).start()
os.environ["XOD_UNDERKEEL_URL"] = f"http://127.0.0.1:{server.server_address[1]}"
from app.services.llm import llm_service

async def _status_checks():
    llm_service._uk_status_cache = None
    a = await llm_service.get_underkeel_status(with_models=False)
    n1 = hits["n"]
    for _ in range(6):
        await llm_service.get_underkeel_status(with_models=False)
    check("seven idle polls ask the engine once", a["online"] and hits["n"] == n1,
          f"hits={hits['n']} first={n1}")
    STATUS["loaded_model"] = "gemma3:4b"
    b = await llm_service.get_underkeel_status(with_models=False, force=True)
    check("force=True is the server's word now (the load read-back)",
          (b.get("loaded_model") or {}).get("key") == "gemma3:4b")
asyncio.run(_status_checks())
server.shutdown()

print("L7 settings reads: one kept connection, always fresh")
from app.services import storage
storage.init_db()
storage.set_setting("leak_probe", "one")
check("a setting reads back", storage.get_setting("leak_probe") == "one")
conn1 = storage._read_local.conn
storage.set_setting("leak_probe", "two")          # written on another connection
check("a write from another connection is seen at once", storage.get_setting("leak_probe") == "two")
check("the read connection is kept, not reopened", storage._read_local.conn is conn1)
check("has_setting and get_all_settings ride the same connection",
      storage.has_setting("leak_probe") and storage.get_all_settings().get("leak_probe") == "two")

print("L8 the health log is bounded")
from app.services import computer_health as health
health.LOG_PATH = TMP / "computer-health-log.jsonl"
health.LOG_MAX_BYTES = 2048
for i in range(60):
    health._append_log({"at": i, "note": "x" * 120})
check("the log rotated and stayed small",
      (TMP / "computer-health-log.jsonl.1").exists() and health.LOG_PATH.stat().st_size < 8192,
      f"size={health.LOG_PATH.stat().st_size}")

print("L9 the footprint guardrail")
from app.services import footprint as fp
fp._state.update(baseline=None, current=None, warned=False, shed=set())
GB = 1024 ** 3
fp.evaluate(2 * GB, now=100.0)
check("the first reading is the baseline, however large startup was",
      fp.status()["baseline_bytes"] == 2 * GB and not fp.status()["shed"])
fp.evaluate(2 * GB + 400 * 1024 ** 2, now=200.0)
check("ordinary growth sheds nothing", not fp.status()["shed"] and not fp.status()["warned"])
fp.evaluate(2 * GB + 1 * GB, now=300.0)
check("a gigabyte of growth warns", fp.status()["warned"] and not fp.status()["shed"])
fp.evaluate(2 * GB + 2 * GB, now=400.0)
check("more growth sheds Grok Bot AND chat options (round 2: options was the "
      "biggest leaker and was never shed)",
      fp.shed("grokbot") and fp.shed("muse_options") and not fp.shed("muse_bursts"))
check("shed state carries plain labels for the UI, not just log names",
      "Muse chat options" in fp.status()["shed_labels"])
fp.evaluate(2 * GB + 3 * GB, now=500.0)
check("still growing also sheds Muse bursts (the backstop stays)",
      fp.shed("grokbot") and fp.shed("muse_bursts"))
fp.evaluate(2 * GB + 100 * 1024 ** 2, now=600.0)
check("back inside budget restores the watchers", not fp.status()["shed"] and not fp.status()["warned"])
fp.evaluate(9 * GB, now=700.0)
check("an absolute ceiling sheds everything whatever the baseline",
      fp.shed("grokbot") and fp.shed("muse_options") and fp.shed("muse_bursts"))
check("this process has a readable footprint", (fp.phys_footprint() or 0) > 0)

print("L9b round 2: one walk, one snapshot, real-tree slope")
class _El:
    def __init__(self, role, label="", children=()):
        self.role, self.label, self.children, self.parent = role, label, list(children), None
        for c in self.children:
            c.parent = self
class _CountingAX:
    def __init__(self, root): self.root, self.calls = root, 0
    def trusted(self): return True
    def create_app(self, pid): return self.root
    def attr(self, el, name):
        self.calls += 1
        return {"AXParent": el.parent, "AXRole": el.role, "AXChildren": el.children}.get(
            name, el.label if name in ("AXTitle", "AXDescription", "AXValue") else None)
    def perform(self, el, action): return 0
def _widget(q, *opts):
    return _El("AXGroup", "", [_El("AXStaticText", q), *[_El("AXButton", o) for o in opts]])
# A big chat: hundreds of message groups, two real widgets buried in it, one
# wrapped in extra containers that see the same buttons (innermost must win).
_msgs = [_El("AXGroup", "", [_El("AXStaticText", f"message number {i} with some words"),
                             _El("AXButton", "Copy"), _El("AXButton", "Retry")])
         for i in range(300)]
_w1 = _widget("Want me to send those 7 queued DMs now?",
              "Send the 7 queued DMs via the standing tab", "Keep building the list first")
_w2 = _El("AXGroup", "", [_El("AXGroup", "", [_widget(
    "Should I publish every finished tool today?",
    "Publish every finished tool today", "Wait until tomorrow instead")])])
_root = _El("AXApplication", "", [_El("AXWindow", "", _msgs[:150] + [_w1] + _msgs[150:] + [_w2])])
_ax = _CountingAX(_root)
_found = muse_options.find_widgets(_ax, _root)
check("one walk finds both buried widgets, innermost only",
      len(_found) == 2 and "queued DMs" in _found[0]["question"]
      and "publish every" in _found[1]["question"]
      and len(_found[0]["buttons"]) == 2, f"found={[f['question'] for f in _found]}")
_els = 1 + 1 + 300 * 4 + 12
check("the tree is asked about each element a few times, not once per ancestor",
      _ax.calls < _els * 6, f"calls={_ax.calls} elements~{_els}")
# Depth rule kept: buttons more than 12 levels below a container are not its.
_deep = _widget("Want the deep one found at its own level?",
                "Yes find the deep widget here", "No leave the deep widget alone")
_nest = _deep
for _ in range(20):
    _nest = _El("AXGroup", "", [_nest])
check("a widget 20 containers down is found once, at its own level",
      len(muse_options.find_widgets(_CountingAX(_nest), _nest)) == 1)
# Grok Bot snapshot: repeated finders cost one read; a press throws it away.
_groot = _El("AXApplication", "", [_El("AXWindow", "", [
    _El("AXGroup", "", [_El("AXStaticText", f"chat line {i}"), _El("AXStaticText", "some draft words here"), _El("AXButton", "Copy")])
    for i in range(200)])])
_gax = _CountingAX(_groot); _cached = grokbot_app._cached(_gax)
for _ in range(3):
    grokbot_app._find_prompts(_cached, _groot); grokbot_app._find_flips(_cached, _groot)
    grokbot_app._find_shells(_cached, _groot, [])
check("three rounds of Grok Bot finders read the tree about once",
      _gax.calls < 802 * 8, f"calls={_gax.calls}")
_groot.children[0].children[0].children[0].label = "Posted"
check("the snapshot is a snapshot until an action", not grokbot_app._find_flips(_cached, _groot))
_cached.perform(_groot, "AXPress")
check("any press throws the snapshot away, so read-back is always real",
      bool(grokbot_app._find_flips(_cached, _groot)))
if sys.platform == "darwin":
    # The regression the Finder tree was too small to catch: the ACTUAL scan
    # paths on the ACTUAL large trees, slope per scan. Round 1 measured
    # about 1.65 MB a scan (options) and 0.9 (Grok Bot) here.
    from app.services.objc_pool import autorelease_pool as _pool
    def _slope(fn, n=12):
        for _ in range(2):
            with _pool(): fn()
        gc.collect(); a = fp.phys_footprint()
        for _ in range(n):
            with _pool(): fn()
            gc.collect()
        return (fp.phys_footprint() - a) / (1024 ** 2) / n
    try:
        _rax = muse_options._ax_api(); _pid = muse_app._muse_pid()
    except Exception:
        _rax, _pid = None, None
    if _rax is not None and _pid and _rax.trusted():
        with _pool():
            _n = len(list(muse_options._walk(_rax, _rax.create_app(_pid))))
        _s = _slope(lambda: muse_options.find_widgets(_rax, _rax.create_app(_pid)))
        print(f"    real Muse tree {_n} elements, find_widgets {_s:+.3f} MB a scan")
        check("find_widgets on the real large tree stays near flat",
              _n < 300 or _s < 0.35, f"slope={_s:.3f} MB/scan elements={_n}")
    else:
        print("    (Muse app not running or not trusted here: real-tree options slope unmeasured)")
    _gpid = grokbot_app._grokbot_pid() if _rax is not None else None
    if _gpid and _rax.trusted():
        def _gfind():
            a = grokbot_app._cached(_rax); r = a.create_app(_gpid)
            nodes = grokbot_app._find_card_nodes(a, r)
            pr = grokbot_app._find_prompts(a, r); grokbot_app._find_secrets(a, r)
            grokbot_app._find_flips(a, r); grokbot_app._find_shells(a, r, nodes)
            grokbot_app._find_unpressables(a, r, nodes, pr)
        _s = _slope(_gfind)
        print(f"    real Grok Bot finders {_s:+.3f} MB a scan")
        check("Grok Bot finders on the real tree stay near flat", _s < 0.25,
              f"slope={_s:.3f} MB/scan")
    else:
        print("    (Grok Bot not running here: real-tree Grok Bot slope unmeasured)")


print("L9c round 3: an AX string copy is released, not leaked")
if sys.platform != "darwin":
    check("off macOS there are no CoreFoundation string copies", True)
else:
    # The root cause rounds 1 and 2 were pacing around: through PyObjC,
    # AXUIElementCopyAttributeValue returns a CFString as Python unicode
    # and never releases the +1 original, so every label a watcher read
    # stayed in the process (measured: 500 copies of one 2,079-character
    # AXValue leaked 2.515 MB through PyObjC, 2.515 MB through ctypes with
    # the release omitted, flat with CFRelease). Copy the longest real
    # label in the tree enough times to leak megabytes the old way.
    from app.services.objc_pool import autorelease_pool as _pool3
    try:
        _ax3 = muse_options._ax_api(); _pid3 = muse_app._muse_pid()
    except Exception:
        _ax3, _pid3 = None, None
    _long = None
    if _ax3 is not None and _pid3 and _ax3.trusted():
        with _pool3():
            for _el, _d in muse_options._walk(_ax3, _ax3.create_app(_pid3)):
                for _name in ("AXTitle", "AXDescription", "AXValue"):
                    _v = _ax3.attr(_el, _name)
                    if isinstance(_v, str) and (_long is None or len(_v) > _long[0]):
                        _long = (len(_v), _el, _name)
                    if _v:
                        break
    if _long and _long[0] >= 100:
        _n_chars, _el, _name = _long
        _copies = min(20000, max(500, 2000000 // _n_chars))
        with _pool3():
            for _ in range(50):
                _ax3.attr(_el, _name)
        gc.collect(); _a = fp.phys_footprint()
        with _pool3():
            for _ in range(_copies):
                _ax3.attr(_el, _name)
        gc.collect(); _growth = (fp.phys_footprint() - _a) / (1024 ** 2)
        print(f"    {_copies} copies of a {_n_chars}-character {_name}: {_growth:+.2f} MB")
        check("thousands of AX string copies leave the footprint flat",
              _growth < 1.5, f"growth={_growth:.2f} MB copies={_copies} chars={_n_chars}")
        # The released route answers exactly what PyObjC answered.
        import ApplicationServices as _AS
        _err, _old = _AS.AXUIElementCopyAttributeValue(_el, _name, None)
        check("the released text route returns the same string PyObjC did",
              _err == 0 and _ax3.attr(_el, _name) == str(_old))
    else:
        print("    (no long real label here: string-copy slope unmeasured)")


print("L10 the leak regression: watcher work, pooled, flat footprint")
if sys.platform != "darwin":
    check("off macOS there is no PyObjC to leak (the pool is a no-op)", True)
else:
    try:
        import AppKit, Quartz
        from app.services.muse_backends import MacAX
        ax = MacAX()
        have_ax = ax.trusted()
    except Exception as e:
        have_ax, ax = False, None
        print(f"    (PyObjC unavailable here: {e})")
    import subprocess
    finder = subprocess.run(["pgrep", "-x", "Finder"], capture_output=True, text=True).stdout.split()
    def _walk(el, depth, budget):
        if depth > 8 or budget[0] <= 0:
            return
        budget[0] -= 1
        for name in ("AXRole", "AXTitle", "AXDescription", "AXValue"):
            _ = str(ax.attr(el, name) or "")
        for kid in (ax.attr(el, "AXChildren") or []):
            _walk(kid, depth + 1, budget)
    def _batch():
        for _ in range(60):
            for a in AppKit.NSWorkspace.sharedWorkspace().runningApplications():
                _ = a.localizedName(); _ = a.bundleIdentifier(); _ = a.executableURL()
            for w in (Quartz.CGWindowListCopyWindowInfo(
                    Quartz.kCGWindowListOptionOnScreenOnly, Quartz.kCGNullWindowID) or []):
                _ = dict(w)
        if have_ax and finder:
            for _ in range(12):
                _walk(ax.create_app(int(finder[0])), 0, [400])
    readings = {}
    def _run():
        with autorelease_pool():
            _batch()                       # warm: frameworks load, caches fill
        gc.collect()
        readings["start"] = fp.phys_footprint()
        for _ in range(8):
            with autorelease_pool():
                _batch()
            gc.collect()
        readings["pooled"] = fp.phys_footprint()
        # Eight rounds, not four (round 3): the AX text in the batch no
        # longer leaks pooled OR unpooled -- the copy is released outright
        # -- so the unpooled signal is NSWorkspace/Quartz alone and needs
        # the rounds to clear the same threshold honestly.
        for _ in range(8):
            _batch()                       # the old way, to prove the batch can leak
            gc.collect()
        readings["unpooled"] = fp.phys_footprint()
    t = threading.Thread(target=_run, name="leak-regression")
    t.start(); t.join(timeout=300)
    MB = 1024 ** 2
    pooled_growth = (readings["pooled"] - readings["start"]) / MB
    unpooled_growth = (readings["unpooled"] - readings["pooled"]) / MB
    print(f"    real AX walk included: {bool(have_ax and finder)}; "
          f"8 pooled rounds {pooled_growth:+.1f} MB, 8 unpooled rounds {unpooled_growth:+.1f} MB")
    check("eight pooled rounds of watcher work leave the footprint flat",
          pooled_growth < 6.0, f"growth={pooled_growth:.1f} MB")
    check("the same work unpooled leaks, so the flat line means something",
          unpooled_growth > 3.0 and unpooled_growth > pooled_growth,
          f"unpooled={unpooled_growth:.1f} MB pooled={pooled_growth:.1f} MB")

failed = [n for n, ok in results if not ok]
print(f"\n{len(results) - len(failed)}/{len(results)} checks passed")
if failed:
    print("FAILED:", *failed, sep="\n  ")
    sys.exit(1)
print("SUMMARY: PASS")
