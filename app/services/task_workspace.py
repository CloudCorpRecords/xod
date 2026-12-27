"""Keep a background job tied to the directory selected at submission."""
import json
import os
from pathlib import Path
import stat


def capture(path):
    if path is None:
        return None
    try:
        folder = Path(path)
        if not folder.is_absolute() or (os.name == "nt" and folder.drive.startswith("\\\\")):
            raise ValueError
        folder = folder.resolve(strict=True)
        info = folder.stat()
        if not stat.S_ISDIR(info.st_mode) or not info.st_ino:
            raise ValueError
        return json.dumps([str(folder), info.st_dev, info.st_ino])
    except (OSError, TypeError, RuntimeError, ValueError) as exc:
        raise ValueError("Select an accessible local project folder for this task.") from exc


def restore(binding):
    if binding is None:
        return None
    try:
        path, device, inode = json.loads(binding)
        if capture(path) == binding:
            return path
    except (TypeError, ValueError):
        pass
    raise ValueError("The original project folder is unavailable or has changed. "
                     "Restore it or start a new task in the intended folder.")
