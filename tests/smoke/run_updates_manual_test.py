"""Issue #100: a Windows copy older than 1.1.102 cannot update itself
in-app (the "Restart to update" updater bug), so /api/update must flag it
and carry the one-time hand-install guidance the update surface shows.

  .venv/bin/python tests/smoke/run_updates_manual_test.py
"""
import os
os.environ.setdefault("PYTHON_KEYRING_BACKEND", "tests.support.filekeyring.FileKeyring")
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
TMP = Path(tempfile.mkdtemp(prefix="xod-updates-manual-"))
os.environ.setdefault("XOD_SPEECH", "off")
os.environ.update({"HOME": str(TMP), "XOD_DATA_DIR": str(TMP / "data")})
(TMP / "data").mkdir()
sys.path.insert(0, str(ROOT))

results = []


def check(name, ok, detail=""):
    results.append((name, bool(ok)))
    print(f"  {'✓' if ok else '✗'} {name}" + (f"  {detail}" if detail and not ok else ""), flush=True)


def main():
    import asyncio
    import json
    import time
    from unittest.mock import patch

    from app.services import updates

    print("U1 the pure gate: platform, version floor, availability")
    check("win32 + 1.1.97 + update out -> hand update required",
          updates.manual_update_required("win32", "1.1.97", True) is True)
    check("win32 + 1.1.102 + update out -> the in-app updater works, not required",
          updates.manual_update_required("win32", "1.1.102", True) is False)
    check("win32 + 1.1.103 + update out -> not required",
          updates.manual_update_required("win32", "1.1.103", True) is False)
    check("darwin + 1.1.97 + update out -> not required (the bug is Windows-only)",
          updates.manual_update_required("darwin", "1.1.97", True) is False)
    check("win32 + 1.1.97 + nothing newer out -> not required",
          updates.manual_update_required("win32", "1.1.97", False) is False)

    print("U2 status() carries the guidance for a stranded Windows copy")
    cached = json.dumps({"version": "1.1.103", "url": "https://example.invalid/release",
                         "name": "v1.1.103", "checked_at": time.time()})

    def fake_setting(key, default=""):
        return cached if key == "update_latest" else default

    with patch.object(updates, "_setting", fake_setting), \
            patch.object(updates, "VERSION", "1.1.97"), \
            patch.object(updates.sys, "platform", "win32"):
        st = asyncio.run(updates.status())
    check("status flags manual_update_required", st.get("manual_update_required") is True, str(st))
    mu = st.get("manual_update") or {}
    check("guidance names the floor, the release page, and the steps",
          mu.get("floor") == "1.1.102" and "releases/latest" in (mu.get("url") or "")
          and any("Xod-Windows-Setup.exe" in s for s in mu.get("steps", []))
          and any("10 minutes" in s for s in mu.get("steps", [])), str(mu))

    with patch.object(updates, "_setting", fake_setting), \
            patch.object(updates, "VERSION", "1.1.103"), \
            patch.object(updates.sys, "platform", "win32"):
        st2 = asyncio.run(updates.status())
    check("a current copy is not told to hand-update",
          st2.get("manual_update_required") is False and "manual_update" not in st2, str(st2))

    failed = [n for n, ok in results if not ok]
    print(f"\n{len(results) - len(failed)} passed, {len(failed)} failed")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
