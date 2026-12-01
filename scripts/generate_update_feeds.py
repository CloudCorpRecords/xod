#!/usr/bin/env python3
"""Generate electron-updater compatible latest-mac.yml and latest.yml feeds.

Every GitHub release must publish:
  - latest-mac.yml  (macOS arm64 DMG)
  - latest.yml      (Windows x64 NSIS setup EXE)

so installed copies of Xod (both custom electron/updater.js and standard
electron-updater clients) can detect and apply updates without hitting
GitHub REST API rate limits.
"""
import argparse
import base64
import hashlib
from datetime import datetime, timezone
from pathlib import Path


def sha512_b64(path: Path) -> str:
    h = hashlib.sha512()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            h.update(chunk)
    return base64.b64encode(h.digest()).decode("ascii")


def build_feed_yaml(version: str, installer: Path, release_date: str | None = None) -> str:
    ver = version.strip().lstrip("vV")
    digest = sha512_b64(installer)
    size = installer.stat().st_size
    name = installer.name
    ts = release_date or datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")
    return (
        f"version: {ver}\n"
        f"files:\n"
        f"  - url: {name}\n"
        f"    sha512: {digest}\n"
        f"    size: {size}\n"
        f"path: {name}\n"
        f"sha512: {digest}\n"
        f"releaseDate: '{ts}'\n"
    )


def main() -> int:
    ap = argparse.ArgumentParser(description="Generate latest-mac.yml and/or latest.yml")
    ap.add_argument("--version", required=True, help="Release version (e.g. 1.1.59)")
    ap.add_argument("--mac", type=Path, default=None, help="Path to Xod-<ver>-arm64.dmg")
    ap.add_argument("--win", type=Path, default=None, help="Path to Xod-<ver>-x64-setup.exe")
    ap.add_argument("--out-dir", type=Path, required=True, help="Output directory")
    args = ap.parse_args()

    args.out_dir.mkdir(parents=True, exist_ok=True)
    wrote = []
    if args.mac:
        if not args.mac.is_file():
            raise SystemExit(f"Mac installer not found: {args.mac}")
        out = args.out_dir / "latest-mac.yml"
        out.write_text(build_feed_yaml(args.version, args.mac), encoding="utf-8")
        wrote.append(out)
    if args.win:
        if not args.win.is_file():
            raise SystemExit(f"Windows installer not found: {args.win}")
        out = args.out_dir / "latest.yml"
        out.write_text(build_feed_yaml(args.version, args.win), encoding="utf-8")
        wrote.append(out)
    if not wrote:
        raise SystemExit("Provide at least --mac or --win")
    for p in wrote:
        print(f"Wrote {p} ({p.stat().st_size} bytes)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
