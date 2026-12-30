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


def trace_quiet(root, keyboard=False):
    """Real Chrome input, local HTTP, and a separate Edge foreground editor."""
    import asyncio
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
    import threading
    from app.services.browser_sandbox import BrowserSandboxService, background_chrome
    hits = []

    class Site(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_POST(self):
            hits.append((self.path,None,None))
            self.send_error(405)

        def do_GET(self):
            if self.path.startswith("/next"):
                hits.append((self.path, self.headers.get("Referer"), self.headers.get("Cookie")))
            self.send_response(200)
            self.send_header("Content-Type", "text/html")
            if self.path == "/":
                self.send_header("Set-Cookie", "trial=blue; Path=/")
            self.end_headers()
            self.wfile.write(b"""<title>Links</title><a href="/next" rel="noreferrer" target="_blank">Read</a>
                <script>window.seen=0;document.addEventListener('click',e=>{
                    if(e.isTrusted && e.ctrlKey) seen++;
                    if(window.mode==='cancel') e.preventDefault();
                    if(window.mode==='change') e.target.href='/next-other';
                    if(window.mode==='tracking') e.target.setAttribute('ping','/tracking');
                    if(window.mode==='delegate') {
                        e.target.href='/next-delegate';
                        e.stopPropagation();
                    }
                })</script>""" if self.path == "/" else b"<title>Result</title><p>Ready</p>")

    with socket.socket() as sock:
        sock.bind(("127.0.0.1",0))
        port=sock.getsockname()[1]
    chrome=Path(os.environ["ProgramFiles"])/"Google/Chrome/Application/chrome.exe"
    stats={}
    with ThreadingHTTPServer(("127.0.0.1",0),Site) as server, profile(str(chrome),port,regular=True) as browser:
        threading.Thread(target=server.serve_forever,daemon=True).start()
        url=f"http://127.0.0.1:{server.server_port}/"
        sb=BrowserSandboxService(port=port,data_dir=str(root/"test"))
        source,=browser.tabs()
        tab=source["id"]
        sb.active_tab_id=sb.claimed_tab_id=tab
        sb.claim_owner="fixture"
        sb.current_url=url
        browser.call("Page.navigate",target=tab,url=url)

        def read(script, target=tab):
            return browser.call("Runtime.evaluate",target=target,expression=script,returnByValue=True)["result"].get("value")

        async def exercise():
            token=background_chrome.set("quiet links")
            try:
                for i,mode in enumerate(("cancel","change","delegate","tracking","open"),1):
                    read(f"document.querySelector('a').removeAttribute('ping');document.querySelector('a').href='/next';window.mode='{mode}'")
                    if keyboard:
                        assert read("document.querySelector('a').focus();document.activeElement.tagName==='A'")
                    scan=await sb.observe()
                    link=next(e for e in scan["elements"] if e["tag"]=="a")
                    route={"origin":tab,"urls":[]}
                    handle=sb._popup_route.set(route)
                    try:
                        result=(await sb.press_key("Enter",observed=sb._scan_token()) if keyboard else
                                await sb.interact_by_index(link["index"]))
                    finally:
                        sb._popup_route.reset(handle)
                    await asyncio.sleep(.6)
                    print(mode,result.get("success"),route.get("child"),hits,flush=True)
                    assert read("seen")==i
                    if mode!="open":
                        assert not hits and len(browser.tabs())==1 and not route["urls"]
                        continue
                    assert result["success"] and hits==[("/next",None,"trial=blue")]
                    assert route.get("href")==url+"next"
                    assert route.get("child") and not route["urls"]
                    assert not await sb._popup_candidates({tab},tab,url+"next",native_route=True,created="unrelated")
                    matches=await sb._popup_candidates({tab},tab,url+"next",native_route=True,created=route["child"])
                    assert matches and len(matches)==1,matches
                    assert read("document.hidden && document.title==='Result'",matches[0]["id"])
                    await asyncio.sleep(1.2)
            finally:
                background_chrome.reset(token)

        try:
            with editor(stats,browser.proc.pid):
                asyncio.run(exercise())
        finally:
            server.shutdown()
    print(json.dumps(stats),flush=True)
    assert stats["ok"],stats


if __name__ == "__main__":
    sys.path.insert(0, os.environ.get("XOD_BENCH_BACKEND", str(Path(__file__).resolve().parents[2])))
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        os.environ.update(XOD_DATA_DIR=tmp, XOD_NO_UPDATE_CHECK="1", XOD_SPEECH="off")
        if "--quiet" in sys.argv:
            trace_quiet(Path(tmp),keyboard="--enter" in sys.argv)
            raise SystemExit(0)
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
