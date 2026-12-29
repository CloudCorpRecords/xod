"""Bind a browser report download to a single click, frame and finished file."""
import asyncio
from contextlib import contextmanager
import json
import logging
import os
from pathlib import Path
import re
import tempfile
import urllib.parse

import websockets

STOP = ("I couldn't verify a new download from that tab. Check the download before trying again. "
        "I won't click it again automatically.")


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


async def receive(ws, frame, href, domain="Browser"):
    guid = name = None
    async for raw in ws:
        event = json.loads(raw)
        data = event.get("params", {})
        if event.get("method") == f"{domain}.downloadWillBegin" and data.get("frameId") == frame:
            if guid or (href and data.get("url") != href):
                return None
            guid, name = data["guid"], data["suggestedFilename"]
        if (guid and event.get("method") == f"{domain}.downloadProgress" and data.get("guid") == guid
                and data.get("state") != "inProgress"):
            if data["state"] == "completed" and data["receivedBytes"] > 0:
                return guid, name, data["receivedBytes"]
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
    root = downloads_folder()
    if not root.is_dir() or not identity or identity.get("kind") != "user_chrome":
        return None

    def bound():
        return (browser.browser_mode == "user_chrome" and browser.active_port() == port
                and browser.attached_identity is identity and frame == browser.active_tab_id == browser.claimed_tab_id
                and not browser._mission_steers)

    before = await asyncio.to_thread(lambda: {p.name for p in root.iterdir()})
    await browser._send_cdp(page, "Page.enable")
    if not bound():
        return None
    await browser.interact_by_index(index=index, action="click")
    receipt = await asyncio.wait_for(receive(page, frame, href, "Page"), 30)
    if not receipt or not bound():
        return None
    _, name, size = receipt
    if not re.fullmatch(r"[\w][\w .()-]{0,175}\." + ext, name, re.I):
        return None
    target = await asyncio.to_thread(new_file, root, before, name, size)
    if target and bound():
        return f"Downloaded {target} ({int(size)} bytes)."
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
            if attached:
                if frame != tab or browser.active_port() != port:
                    return None
                return await attached_click(browser, index, ext, href, page, frame)
        root = Path(workspace or browser.active_workspace_path or downloads_folder())
        if not root.is_absolute() or not root.is_dir():
            return None
        root = root.resolve(strict=True)
        if frame != tab or not bound():
            return None
        version = json.loads(await browser._devtools(f"http://127.0.0.1:{port}/json/version", 2))
        with staging_folder(root) as (staging, owned):
            async with websockets.connect(version["webSocketDebuggerUrl"], open_timeout=3, close_timeout=.3) as ws:
                await browser._send_cdp(ws, "Browser.setDownloadBehavior", {
                    "behavior": "allowAndName", "downloadPath": str(staging), "eventsEnabled": True})
                try:
                    if not bound():
                        return None
                    await browser.interact_by_index(index=index, action="click")
                    receipt = await asyncio.wait_for(receive(ws, frame, href), 15)
                finally:
                    await browser._send_cdp(ws, "Browser.setDownloadBehavior", {"behavior":"default", "eventsEnabled":False})
            if not receipt or not bound():
                return None
            guid, name, size = receipt
            if not re.fullmatch(r"[a-fA-F0-9-]{36}", guid):
                return None
            source = staging / guid
            owned.append(source)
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
                    return f"Downloaded {target} ({int(size)} bytes)."
                return None
    except Exception as exc:
        logging.getLogger(__name__).warning("Download verification failed (%s)", type(exc).__name__)
    return None
