"""Bind a browser report download to a single click, frame and finished file."""
import asyncio
from contextlib import contextmanager
from dataclasses import dataclass
import json
import logging
import os
from pathlib import Path
import re
import tempfile
import urllib.parse

import websockets

IDLE_SECONDS = 20
STOP = ("I couldn't verify a new download from that tab. Check the download before trying again. "
        "I won't click it again automatically.")


@dataclass(frozen=True)
class SavedFile:
    path: Path
    stamp: tuple

    @staticmethod
    def fingerprint(info):
        return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns

    @classmethod
    def verified(cls, target, size):
        info = target.lstat()
        if not target.is_symlink() and target.is_file() and info.st_size == size:
            return cls(target, cls.fingerprint(info))
        return None

    def __str__(self):
        return f"Downloaded {self.path} ({self.stamp[2]} bytes)."


class FolderUnavailable(Exception):
    """No click has occurred. The user can select a folder or profile."""


def requested(goal):
    text = re.sub(r"https?://\S+", "", goal, flags=re.I)
    if re.search(r"\b(?:don't|do not|without|never|avoid|not to)\s+download\b", text, re.I):
        return ""
    match = re.search(r"\bdownload\s+(?!link\b|button\b|page\b|url\b)[^.!?\n]{0,120}?\.?\b(csv|pdf|xlsx|zip|json|txt)\b", text, re.I)
    return match[1].lower() if match else ""


def receipt_only(goal, ext):
    # A single download with an optional location/size question needs no
    # further inference. Compound tasks stay with the planner.
    return re.fullmatch(
        r"(?:(?:go to|use (?:my |the )?(?:open )?(?:chrome |browser )?tab at) https?://\S+ and )?(?:please )?download (?:the |a )?"
        r"(?:[\w-]+ ){0,6}" + ext +
        r"(?:[.,]?\s*(?:and )?(?:tell|show) me where you saved it(?: and its size in bytes)?)?[.?!]?",
        goal.strip(), re.I) is not None and not re.search(r"\b(?:both|all|every|each|then)\b", goal, re.I)


def control(element, label, ext):
    href = urllib.parse.urlsplit((element or {}).get("href") or "").path.lower()
    return bool(re.search(r"\b(?:download|export)\b", label, re.I) or href.endswith("." + ext))


async def receive(ws, frame, href, *, browser, bound, pending=None):
    """Extend the idle deadline only for new bytes belonging to this download."""
    guid = name = None
    request_id = None
    expected = urllib.parse.urldefrag(href).url
    loop = asyncio.get_running_loop()
    idle = loop.time() + IDLE_SECONDS
    received = 0
    while bound():
        remaining = idle - loop.time()
        if remaining <= 0:
            return None
        try:
            # recv is cancellation-safe. Poll for steering and tab changes, even on stalls.
            raw = await asyncio.wait_for(ws.recv(), min(remaining, 1.0))
        except asyncio.TimeoutError:
            continue
        event = json.loads(raw)
        data = event.get("params", {})
        # A normal link may redirect through a delivery service. Only follow
        # consecutive HTTP redirects on the clicked frame's document request.
        if (not guid and href and event.get("method") == "Network.requestWillBeSent"
                and data.get("frameId") == frame and data.get("type") == "Document"):
            url = (data.get("request") or {}).get("url", "")
            previous = data.get("redirectResponse")
            if not request_id and not previous and url == expected:
                request_id = data.get("requestId")
            elif (request_id and data.get("requestId") == request_id and previous
                  and previous.get("url") == expected and previous.get("status") in (301, 302, 303, 307, 308)
                  and url.startswith(("https://", "http://"))):
                expected = url
            else:
                return None
        if event.get("method") == "Page.downloadWillBegin" and data.get("frameId") == frame:
            if guid or (href and urllib.parse.urldefrag(data.get("url", "")).url != expected):
                return None
            guid, name = data["guid"], data["suggestedFilename"]
            if pending is not None and re.fullmatch(r"[a-fA-F0-9-]{36}", guid):
                pending.append(guid)
            idle = loop.time() + IDLE_SECONDS
        if (guid and event.get("method") == "Page.downloadProgress" and data.get("guid") == guid):
            count = data.get("receivedBytes", 0)
            if data.get("state") != "inProgress":
                if data.get("state") == "completed" and count > 0:
                    return guid, name, count
                return None
            if count > received:
                received = count
                idle = loop.time() + IDLE_SECONDS
                mission = browser.latest_mission
                if mission and mission.get("status") == "running":
                    total = data.get("totalBytes", 0)
                    suffix = f" of {int(total):,}" if total > 0 else ""
                    mission["now"] = f"Downloading {int(count):,}{suffix} bytes"
    return None


@contextmanager
def staging_folder(root):
    # Download settings cover this isolated browser instance. Never recursively
    # remove an unrelated file that another tab might have started concurrently.
    folder = Path(tempfile.mkdtemp(dir=root, prefix=".xod-"))
    owned = []
    try:
        yield folder, owned
    finally:
        for path in owned:
            try:
                path.unlink(missing_ok=True)
            except OSError:
                pass
        try:
            folder.rmdir()
        except OSError:
            logging.getLogger(__name__).warning("Download staging directory still contains files")


def downloads_folder():
    return Path.home() / "Downloads"


def profile_downloads(identity):
    """Consult only a single unambiguous regular profile's local download preference."""
    base = identity.get("user_data_dir")
    if not base or identity.get("profile_mode") != "regular":
        return downloads_folder()
    root = Path(base)
    if not root.is_absolute() or str(root).startswith("\\\\"):
        return None
    candidates = [p / "Preferences" for p in root.iterdir()
                  if re.fullmatch(r"Default|Profile \d+", p.name) and not p.is_symlink()
                  and (p / "Preferences").is_file()]
    if not candidates:
        return downloads_folder()
    if len(candidates) != 1:
        return None
    prefs = candidates[0]
    if prefs.is_symlink() or prefs.stat().st_size > 16 * 1024 * 1024:
        return None
    download = json.loads(prefs.read_text(encoding="utf-8")).get("download", {})
    if download.get("prompt_for_download"):
        return None
    folder = Path(download.get("default_directory") or downloads_folder())
    if folder.is_absolute() and not str(folder).startswith("\\\\"):
        return folder
    return None


def new_file(root, before, name, size):
    """Only one newly created file can corroborate a page-scoped event."""
    path = Path(name)
    pattern = re.compile(re.escape(path.stem) + r"(?: \(\d+\))?" + re.escape(path.suffix), re.I)
    matches = [p for p in root.iterdir() if p.name not in before and pattern.fullmatch(p.name)]
    if len(matches) == 1:
        target = matches[0]
        if not target.is_symlink() and target.is_file() and target.stat().st_size == size:
            return target
    return None


async def attached_click(browser, index, ext, href, page, frame):
    # Listen only. Changing Browser.setDownloadBehavior would redirect unrelated tabs.
    port, identity = browser.active_port(), browser.attached_identity
    if not identity or identity.get("kind") != "user_chrome":
        return None
    root = await asyncio.to_thread(profile_downloads, identity)
    if not root or not root.is_dir():
        raise FolderUnavailable("I couldn't confirm one local Chrome download folder. "
                                "Check which profile is connected and its download settings. I didn't click Download.")

    def bound():
        return (browser.browser_mode == "user_chrome" and browser.active_port() == port
                and browser.attached_identity is identity and frame == browser.active_tab_id == browser.claimed_tab_id
                and not browser._mission_steers)

    before = await asyncio.to_thread(lambda: {p.name for p in root.iterdir()})
    if not bound():
        return None
    await browser.interact_by_index(index=index, action="click")
    receipt = await receive(page, frame, href, browser=browser, bound=bound)
    if not receipt or not bound():
        return None
    _, name, size = receipt
    if not re.fullmatch(r"[\w][\w .()-]{0,175}\." + ext, name, re.I):
        return None
    target = await asyncio.to_thread(new_file, root, before, name, size)
    if target and bound():
        return SavedFile.verified(target, size)
    return None


async def click(browser, index, element, ext, workspace):
    """Observe the browser process independently of the short-lived click socket."""
    tab = browser.active_tab_id
    port = browser.active_port()

    def bound():
        return (browser.browser_mode == "sandbox" and browser.active_port() == port == browser.sandbox_port
                and tab and browser.active_tab_id == tab == browser.claimed_tab_id and not browser._mission_steers)

    attached = browser.browser_mode == "user_chrome"
    if not attached and not bound():
        return None
    try:
        href = (element or {}).get("href") or ""
        href = urllib.parse.urljoin(browser.current_url, href) if href and not href.startswith("#") else ""
        page_socket = await browser._get_active_tab_ws_url()
        async with websockets.connect(page_socket, open_timeout=3, close_timeout=.3) as page:
            tree = await browser._send_cdp(page, "Page.getFrameTree")
            frame = tree["frameTree"]["frame"]["id"]
            if frame != tab or browser.active_port() != port:
                return None
            await browser._send_cdp(page, "Page.enable")
            if href:
                await browser._send_cdp(page, "Network.enable")
            if attached:
                return await attached_click(browser, index, ext, href, page, frame)
            return await sandbox_click(browser, index, ext, href, page, frame, workspace, bound)
    except FolderUnavailable:
        raise
    except Exception as exc:
        logging.getLogger(__name__).warning("Download verification failed (%s)", type(exc).__name__)
    return None


async def sandbox_click(browser, index, ext, href, page, frame, workspace, bound):
    port = browser.active_port()
    root = Path(workspace or browser.active_workspace_path or downloads_folder())
    if not root.is_absolute() or not root.is_dir():
        return None
    root = root.resolve(strict=True)
    if not bound():
        return None
    version = json.loads(await browser._devtools(f"http://127.0.0.1:{port}/json/version", 2))
    with staging_folder(root) as (staging, owned):
        async with websockets.connect(version["webSocketDebuggerUrl"], open_timeout=3, close_timeout=.3) as ws:
            await browser._send_cdp(ws, "Browser.setDownloadBehavior", {
                "behavior": "allowAndName", "downloadPath": str(staging), "eventsEnabled": False})
            pending = []
            receipt = None
            try:
                if not bound():
                    return None
                await browser.interact_by_index(index=index, action="click")
                receipt = await receive(page, frame, href, browser=browser, bound=bound, pending=pending)
            finally:
                # Cancel only our own unfinished sandbox transfer. Attached
                # personal downloads are never cancelled or redirected.
                try:
                    if pending:
                        source = staging / pending[0]
                        owned.extend((source, source.with_suffix(".crdownload")))
                        if not receipt:
                            await browser._send_cdp(ws, "Browser.cancelDownload", {"guid":pending[0]}, timeout=3)
                finally:
                    await browser._send_cdp(ws, "Browser.setDownloadBehavior",
                                            {"behavior":"default", "eventsEnabled":False}, timeout=3)
        if not receipt or not bound():
            return None
        guid, name, size = receipt
        if not re.fullmatch(r"[a-fA-F0-9-]{36}", guid):
            return None
        source = staging / guid
        if (not re.fullmatch(r"[\w][\w .()-]{0,175}\." + ext, name, re.I)
                or re.match(r"(?:CON|PRN|AUX|NUL|COM\d|LPT\d)\.", name, re.I)):
            return None
        if source.is_symlink() or not source.is_file() or source.stat().st_size != size:
            return None
        # Hard-link publication is atomic and never replaces an existing file.
        for i in range(100):
            target = root / (name if not i else f"{Path(name).stem} ({i}).{ext}")
            try:
                os.link(source, target)
            except FileExistsError:
                continue
            if source.samefile(target) and target.stat().st_size == size:
                return SavedFile.verified(target, size)
            return None
