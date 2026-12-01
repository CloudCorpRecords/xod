#!/usr/bin/env python3
"""
Regression test: Xod Partner Watchdog forward-only version floor (2026-12-01).

Proves that:
  1. A stale release feed staging an older build (e.g. 1.1.31 when 1.1.58 is installed)
     is refused, quarantined/deleted, and never swaps or reverts the installed app.
  2. A same-version staged payload (1.1.58 when 1.1.58 is installed) is also refused.
  3. Even when a newer installed build (1.1.59) fails its post-update health battery twice,
     the watchdog's hard version-floor check refuses to restore the older 1.1.58 snapshot
     and never moves the installed version backwards.
  4. Defense-in-depth: calling _restore_snapshot directly with an older snapshot refuses
     without touching the installed app bundle.
  5. A valid forward upgrade (1.1.58 -> 1.1.59) that passes health checks is accepted.
"""
import plistlib
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "partner"))

import partner_updates as pu


def _make_fake_app(path: Path, version: str, marker: str = "ok"):
    contents = path / "Contents"
    macos = contents / "MacOS"
    macos.mkdir(parents=True, exist_ok=True)
    with open(contents / "Info.plist", "wb") as fh:
        plistlib.dump(
            {
                "CFBundleIdentifier": "dev.xod.desktop",
                "CFBundleShortVersionString": version,
                "CFBundleVersion": version,
            },
            fh,
        )
    (macos / "Xod").write_text(f"#!/bin/sh\n# Xod {version} {marker}\n")


class _FakeHttp:
    def __init__(self, version: str, healthy: bool = True):
        self.version = version
        self.healthy = healthy

    def hello_version(self):
        return self.version

    def get_json(self, path):
        if not self.healthy:
            raise RuntimeError("simulated health failure")
        if path == "/api/health":
            return 200, {"status": "ok", "version": self.version}
        if path == "/api/muse/approvals":
            return 200, {"mode": "on", "partner_blocked": False}
        return 200, {"ok": True}

    def post_json(self, path, body):
        if not self.healthy:
            raise RuntimeError("simulated post failure")
        return 200, {"ok": True}


def _make_guardian(tmp: Path, app_path: Path, updates_dir: Path, http, start_token_box):
    state_dir = tmp / "partner-state"
    state_dir.mkdir(parents=True, exist_ok=True)
    logs = []
    cfg = dict(pu.DEFAULTS)
    cfg["update_updates_dir"] = str(updates_dir)
    cfg["update_app_path"] = str(app_path)
    cfg["update_disk_margin_bytes"] = 0
    cfg["update_health_timeout_s"] = 1
    cfg["update_health_poll_s"] = 0
    g = pu.UpdateGuardian(
        state_dir=state_dir,
        cfg=cfg,
        log=logs.append,
        http=http,
        quit_app=lambda: None,
        relaunch_app=lambda: None,
        app_start_token=lambda: start_token_box[0],
        free_bytes=lambda: 10 * 1024 * 1024 * 1024,
        now_fn=lambda: 1796000000.0,
    )
    return g, logs


def test_stale_release_feed_never_downgrades():
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        app_path = tmp / "Applications" / "Xod.app"
        updates_dir = tmp / "updates"
        updates_dir.mkdir(parents=True)
        _make_fake_app(app_path, "1.1.58")

        # Simulate stale release feed staging 1.1.31 + install.sh
        _make_fake_app(updates_dir / "Xod.app", "1.1.31")
        (updates_dir / "install.sh").write_text("#!/bin/sh\necho stale swap\n")

        tok = ["pid-100"]
        g, logs = _make_guardian(tmp, app_path, updates_dir, _FakeHttp("1.1.58"), tok)
        st = g.tick()

        assert pu.read_version(app_path) == "1.1.58", f"Expected 1.1.58, got {pu.read_version(app_path)}"
        assert not (updates_dir / "Xod.app").exists(), "Stale staged Xod.app should be quarantined/removed"
        assert not (updates_dir / "install.sh").exists(), "Stale install.sh should be removed"
        assert g.state.get("pending") is None, "Stale payload must not open a pending cycle"
        assert "downgrade refused" in (st.get("last_action") or "").lower(), f"Unexpected last_action: {st}"
        assert any("STALE/DOWNGRADE PAYLOAD REFUSED" in line for line in logs)

        # Also test same-version payload (1.1.58 when 1.1.58 is installed)
        _make_fake_app(updates_dir / "Xod.app", "1.1.58", marker="dup")
        g.tick()
        assert pu.read_version(app_path) == "1.1.58"
        assert not (updates_dir / "Xod.app").exists(), "Same-version payload should be refused"
        assert g.state.get("pending") is None


def test_failed_battery_never_reverts_to_older_snapshot():
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        app_path = tmp / "Applications" / "Xod.app"
        updates_dir = tmp / "updates"
        updates_dir.mkdir(parents=True)
        _make_fake_app(app_path, "1.1.58")

        # Stage a valid forward upgrade 1.1.59
        _make_fake_app(updates_dir / "Xod.app", "1.1.59")
        tok = ["pid-100"]
        http = _FakeHttp("1.1.59", healthy=False)
        g, logs = _make_guardian(tmp, app_path, updates_dir, http, tok)
        g.run_battery = lambda _v: (False, [{"name": "health", "ok": False, "verdict": "fail", "detail": "simulated fail"}])

        # Tick 1: Guardian snapshots 1.1.58 ahead of 1.1.59
        g.tick()
        assert g.state.get("pending") is not None
        assert g.state["pending"]["snapshot_version"] == "1.1.58"

        # Simulate Electron swap to 1.1.59 + restart
        import shutil
        shutil.rmtree(app_path)
        shutil.move(str(updates_dir / "Xod.app"), str(app_path))
        tok[0] = "pid-200"

        # Tick 2: Battery fails twice -> rollback MUST BE REFUSED by forward-only floor!
        g.tick()
        assert pu.read_version(app_path) == "1.1.59", f"Watchdog reverted to {pu.read_version(app_path)}!"
        assert any("ROLLBACK REFUSED (forward-only version floor)" in line for line in logs)

        # Defense-in-depth: direct _restore_snapshot call must also refuse
        ok = g._restore_snapshot(g._snapshot_path(), {"snapshot_version": "1.1.58", "payload_version": "1.1.59"})
        assert ok is False, "_restore_snapshot must refuse older snapshot"
        assert pu.read_version(app_path) == "1.1.59"


def test_forward_upgrade_passing_battery_is_accepted():
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        app_path = tmp / "Applications" / "Xod.app"
        updates_dir = tmp / "updates"
        updates_dir.mkdir(parents=True)
        _make_fake_app(app_path, "1.1.58")
        _make_fake_app(updates_dir / "Xod.app", "1.1.59")

        tok = ["pid-100"]
        g, _ = _make_guardian(tmp, app_path, updates_dir, _FakeHttp("1.1.59", healthy=True), tok)
        g.run_battery = lambda _v: (True, [{"name": "health", "ok": True, "verdict": "pass", "detail": "ok"}])

        g.tick()
        import shutil
        shutil.rmtree(app_path)
        shutil.move(str(updates_dir / "Xod.app"), str(app_path))
        tok[0] = "pid-200"
        st = g.tick()
        assert pu.read_version(app_path) == "1.1.59"
        assert g.state.get("pending") is None
        assert "accepted: 1.1.59" in (st.get("last_action") or "").lower()


if __name__ == "__main__":
    test_stale_release_feed_never_downgrades()
    test_failed_battery_never_reverts_to_older_snapshot()
    test_forward_upgrade_passing_battery_is_accepted()
    print("PASS: all forward-only watchdog version-floor tests passed!")
