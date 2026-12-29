"""Bound ephemeral browser use and reclaim abandoned Xod-owned profiles."""
import asyncio
from contextlib import asynccontextmanager
import json
from pathlib import Path
import re
import shutil
import time
import uuid
import weakref

import psutil
from app.paths import DATA_DIR

ROOT = DATA_DIR / "watch-cache"
_slots = weakref.WeakKeyDictionary()


def _safe(path):
    return path.is_dir() and not path.is_symlink() and path.resolve(strict=True) == path


def _new():
    ROOT.mkdir(mode=0o700, exist_ok=True)
    if not _safe(ROOT):
        raise ValueError("Invalid browser cache directory")
    if shutil.disk_usage(ROOT).free < 512 * 1024**2:
        raise ValueError("Less than 512 MB available for a temporary browser")
    owner = psutil.Process()
    folder = ROOT / uuid.uuid4().hex
    folder.mkdir(mode=0o700)
    (folder / "owner.json").write_text(json.dumps(dict(
        id=folder.name, pid=owner.pid, birth=owner.create_time(), at=time.time())))
    (folder / "profile").mkdir()
    return folder


def _remove(folder):
    # Leave the owner record intact if Windows still holds any files.
    if folder.parent != ROOT or not re.fullmatch("[0-9a-f]{32}", folder.name):
        return False
    if not _safe(ROOT) or not _safe(folder):
        return False
    profile = folder / "profile"
    marker = folder / "owner.json"
    if marker.is_symlink() or marker.stat().st_size > 512:
        return False
    record = json.loads(marker.read_text())
    if not isinstance(record, dict) or record.get("id") != folder.name:
        return False
    if profile.exists():
        if not _safe(profile):
            return False
        shutil.rmtree(profile)
    marker.unlink()
    folder.rmdir()
    return True


def sweep():
    """Ignore legacy, active, recent and ambiguous directories."""
    if not _safe(ROOT):
        return 0
    count = 0
    for folder in ROOT.iterdir():
        if count >= 4:
            break
        try:
            if not re.fullmatch("[0-9a-f]{32}", folder.name) or not _safe(folder):
                continue
            marker = folder / "owner.json"
            if marker.is_symlink() or marker.stat().st_size > 512:
                continue
            data = json.loads(marker.read_text())
            if data["id"] != folder.name or time.time() - data["at"] < 86400:
                continue
            try:
                if abs(psutil.Process(data["pid"]).create_time() - data["birth"]) < .01:
                    continue
            except psutil.NoSuchProcess:
                pass
            count += int(_remove(folder))
        except (OSError, psutil.Error, ValueError, RuntimeError, TypeError, KeyError, OverflowError, RecursionError):
            continue
    return count


@asynccontextmanager
async def profile():
    loop = asyncio.get_running_loop()
    slots = _slots.setdefault(loop, asyncio.Semaphore(3))
    async with slots:
        folder = await asyncio.to_thread(_new)
        try:
            yield str(folder / "profile")
        finally:
            try:
                await asyncio.to_thread(_remove, folder)
            except (OSError, ValueError, RuntimeError, AttributeError):
                pass
