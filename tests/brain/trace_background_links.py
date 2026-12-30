"""Isolate Windows foreground signals from Chrome background links in disposable profiles."""
import json
import os
from pathlib import Path
import socket
import sys
import tempfile
import time

from websockets.sync.client import connect

from visible_profiles import profile
from windows_focus import editor


def trace_new_tabs(root):
    """Exercise the actual explicit-open action with an independent Edge editor."""
    import asyncio
    from app.services.browser_sandbox import BrowserSandboxService, background_chrome
    with socket.socket() as sock:
        sock.bind(("127.0.0.1",0))
        port=sock.getsockname()[1]
    chrome=Path(os.environ["ProgramFiles"])/"Google/Chrome/Application/chrome.exe"
    page=root/"destination.html"
    page.write_text("<title>Background destination</title><input>")
    stats={}
    with profile(str(chrome),port,downloads=root) as browser:
        sb=BrowserSandboxService(port=port,data_dir=str(root/"test"))
        source,=browser.tabs()
        sb.active_tab_id=sb.claimed_tab_id=source["id"]
        sb.claim_owner="fixture"

        async def exercise():
            token=background_chrome.set("background tab check")
            try:
                for i in range(3):
                    url=page.as_uri()+f"?trial={i}"
                    opened=await sb.manage_tabs("new",url=url)
                    assert opened["success"],opened
                    child=opened["tab"]["id"]
                    assert child==sb.claimed_tab_id==sb.active_tab_id
                    for _ in range(40):
                        result=browser.call("Runtime.evaluate",target=child,expression=
                            "document.title==='Background destination' && document.hidden && location.href==="+json.dumps(url))
                        if result["result"].get("value"):
                            break
                        await asyncio.sleep(.1)
                    else:
                        raise AssertionError("Expected a hidden destination")
                    await asyncio.sleep(.6)
            finally:
                background_chrome.reset(token)

        with editor(stats,browser.proc.pid):
            asyncio.run(exercise())
        assert len(browser.tabs())==4
    print(json.dumps(stats),flush=True)
    assert stats["ok"],stats


def trace(root, first):
    page, destination = root / "a.html", root / "b.html"
    page.write_text('<a href="b.html" target="_blank" style="display:block;height:80px">Open</a>')
    destination.write_text('<title>Background destination</title><input>')
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    chrome = Path(os.environ["ProgramFiles"]) / "Google/Chrome/Application/chrome.exe"
    stats = {"first": first, "stages": []}
    with profile(str(chrome), port) as browser:
        source, = browser.tabs()
        tab = source["id"]
        browser.call("Page.navigate", target=tab, url=page.as_uri())
        for _ in range(80):
            if browser.call("Runtime.evaluate", target=tab,
                            expression="!!document.querySelector('a')")["result"].get("value"):
                break
            time.sleep(.05)
        else:
            raise AssertionError("Missing test link")

        def record(stage):
            time.sleep(.35)
            stats["stages"].append([stage, stats["departures"]])

        with editor(stats, browser.proc.pid):
            record("idle")
            for mode in [first, "middle" if first == "ctrl" else "ctrl", first]:
                with connect(source["webSocketDebuggerUrl"], open_timeout=3, close_timeout=1) as ws:
                    for i, kind in enumerate(("mouseMoved", "mousePressed", "mouseReleased"), 1):
                        params = dict(type=kind, x=20, y=20, button="middle" if mode=="middle" else "left",
                                      clickCount=1, modifiers=2 if mode=="ctrl" else 0)
                        ws.send(json.dumps(dict(id=i, method="Input.dispatchMouseEvent", params=params)))
                        assert "result" in json.loads(ws.recv(timeout=4))
                        record(mode + "/" + kind)
                child, = [t for t in browser.tabs() if t["id"] != tab]
                assert child["url"] == destination.as_uri()
                data = browser.call("Runtime.evaluate", target=child["id"],
                                    expression="document.querySelector('input').focus();document.hidden")
                assert data["result"].get("value") is True
                record("focus background field")
                browser.call("Target.closeTarget", target=tab, targetId=child["id"])
                record("close")
    return stats


if __name__ == "__main__":
    sys.path.insert(0, os.environ.get("XOD_BENCH_BACKEND", str(Path(__file__).resolve().parents[2])))
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        os.environ.update(XOD_DATA_DIR=tmp, XOD_NO_UPDATE_CHECK="1", XOD_SPEECH="off")
        if "--explicit" in sys.argv:
            trace_new_tabs(Path(tmp))
            raise SystemExit(0)
        results = []
        for first in ("ctrl", "middle"):
            result = trace(Path(tmp), first)
            results.append(result)
            print(json.dumps(result), flush=True)
        if not all(result["ok"] for result in results):
            raise SystemExit("Strict foreground check failed. See stages for cumulative event counts.")
