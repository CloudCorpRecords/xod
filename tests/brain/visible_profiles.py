"""Disposable visible Chrome profiles for Windows account routing tests."""
import json
import os
import socket
import subprocess
import tempfile
import time
from contextlib import ExitStack, contextmanager
from pathlib import Path
from urllib.request import urlopen

from websockets.sync.client import connect


class Profile:
    def __init__(self, proc, port):
        self.proc = proc
        self.port = port

    def tabs(self):
        assert self.proc.poll() is None
        with urlopen(f"http://127.0.0.1:{self.port}/json",timeout=2) as res:
            return [t for t in json.load(res) if t["type"]=="page"]

    def call(self, method, target=None, **params):
        tabs = [t for t in self.tabs() if target is None or t["id"]==target]
        assert len(tabs)==1
        with connect(tabs[0]["webSocketDebuggerUrl"],open_timeout=2,close_timeout=.5) as ws:
            ws.send(json.dumps(dict(id=1,method=method,params=params)))
            while True:
                r=json.loads(ws.recv(timeout=4))
                if r.get("id")==1:
                    return r["result"]

    @contextmanager
    def watch_pages(self):
        """Count even short-lived tabs between two CDP response barriers."""
        assert self.proc.poll() is None
        with urlopen(f"http://127.0.0.1:{self.port}/json/version", timeout=2) as response:
            url = json.load(response)["webSocketDebuggerUrl"]
        changes = {"opened": 0, "closed": 0}
        pages = set()
        with connect(url, open_timeout=2, close_timeout=.5, max_queue=None) as ws:
            def barrier(seq, discover):
                ws.send(json.dumps(dict(id=seq, method="Target.setDiscoverTargets",
                                        params=dict(discover=discover))))
                while True:
                    event = json.loads(ws.recv(timeout=4))
                    if event.get("id") == seq:
                        assert "result" in event, event
                        return
                    params = event.get("params", {})
                    info = params.get("targetInfo", {})
                    if event.get("method") == "Target.targetCreated" and info["type"] == "page":
                        pages.add(info["targetId"])
                        if seq == 2:
                            changes["opened"] += 1
                    if event.get("method") == "Target.targetDestroyed" and params["targetId"] in pages:
                        pages.remove(params["targetId"])
                        if seq == 2:
                            changes["closed"] += 1

            barrier(1, True)
            assert pages == {t["id"] for t in self.tabs()}
            yield changes
            barrier(2, False)

    def restart(self, editor_url):
        """Let a disposable Chrome profile restore its last session on the same port."""
        import psutil
        args=self.proc.args
        assert "--headless=new" in args and args[-1] in ("about:blank","--restore-last-session")
        assert any(a.startswith("--user-data-dir=") and "XodBrowserTest-" in a for a in args)
        def owns_port():
            return any(c.status=="LISTEN" and c.laddr.port==self.port and c.laddr.ip=="127.0.0.1"
                       for c in psutil.Process(self.proc.pid).net_connections(kind="tcp"))
        assert owns_port()
        with urlopen(f"http://127.0.0.1:{self.port}/json/version",timeout=2) as response:
            ws_url=json.load(response)["webSocketDebuggerUrl"]
        with connect(ws_url,open_timeout=2,close_timeout=1) as ws:
            ws.send(json.dumps(dict(id=1,method="Browser.close")))
        self.proc.wait(timeout=10)
        self.proc=subprocess.Popen(args[:-1]+["--restore-last-session"],
                                   stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
        for _ in range(150):
            assert self.proc.poll() is None
            if owns_port():
                for tab in self.tabs():
                    if tab["url"]==editor_url and self.value(tab["id"]) is not None:
                        return tab["id"]
            time.sleep(.1)
        raise AssertionError(f"Expected restored editor, got {self.tabs()}")

    def prepare(self, url, start=None):
        original = self.tabs()[0]["id"]
        result = self.call("Page.navigate",url=start or url+"/start")
        assert not result.get("errorText"),result
        for _ in range(80):
            tabs = self.tabs()
            if len(tabs)==1 and tabs[0]["id"]==original and tabs[0]["url"]==url+"/draft":
                if self.value() is not None:
                    return original
            time.sleep(.1)
        raise AssertionError("Expected redirected account draft did not load")

    def value(self,target=None):
        return self.call("Runtime.evaluate",target=target,expression="document.querySelector('#project')?.value",
                         returnByValue=True)["result"].get("value")


def prepare_note(profile, notes, board):
    """Observe the selected Chrome tab independently of foreground Edge focus."""
    def js(tab, expression):
        return profile.call("Runtime.evaluate", target=tab, expression=expression,
                            returnByValue=True)["result"]["value"]

    profile.call("Page.bringToFront", target=notes)
    assert js(notes, """(() => {
        const note = document.createElement('textarea');
        window.unsavedNote = note;
        note.value = 'unfinished draft';
        document.body.append(note);
        note.focus();
        note.setSelectionRange(2, 6);
        window.hiddenCount = 0;
        document.addEventListener('visibilitychange', () => { if (document.hidden) hiddenCount++ });
        return !document.hidden && document.activeElement === note;
    })()""")
    assert js(board, """(() => {
        window.shownCount = 0;
        document.addEventListener('visibilitychange', () => { if (!document.hidden) shownCount++ });
        return document.hidden;
    })()""")

    def check():
        return dict(
            note_selected=js(notes, "!document.hidden && hiddenCount === 0"),
            draft_intact=js(notes, "unsavedNote.value === 'unfinished draft'"),
            selection_intact=js(notes, "document.activeElement === unsavedNote && "
                                "unsavedNote.selectionStart === 2 && unsavedNote.selectionEnd === 6"),
            work_hidden=js(board, "document.hidden && shownCount === 0"))
    return check


@contextmanager
def profile(exe, port, *, downloads=None, headless=False, docs=False, shop=False, regular=False):
    with tempfile.TemporaryDirectory(prefix="XodBrowserTest-",dir=os.environ["LOCALAPPDATA"],
                                     ignore_cleanup_errors=True) as root:
        flags = ["--headless=new"] if headless else ([] if regular else ["--guest"])
        if downloads is not None:
            # Guest mode ignores persistent download preferences. This regular
            # profile is still disposable and has no external network access.
            prefs = Path(root)/"Default"/"Preferences"
            prefs.parent.mkdir()
            prefs.write_text(json.dumps({"download":{"default_directory":str(downloads),
                                                    "prompt_for_download":False}}), encoding="utf8")
            flags = ["--start-minimized"]
        proc=subprocess.Popen([exe,"--user-data-dir="+root,*flags,"--disable-sync","--no-first-run",
            "--disable-background-networking","--no-default-browser-check","--disable-background-mode",
            "--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1, EXCLUDE localhost"
            + (", EXCLUDE docs.python.org" if docs else "")
            + (", EXCLUDE www.saucedemo.com" if shop else ""),
            "--remote-debugging-address=127.0.0.1",f"--remote-debugging-port={port}",
            "--window-size=630,470","about:blank"],stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
        browser=None
        try:
            import psutil
            for _ in range(100):
                assert proc.poll() is None
                if any(c.status=="LISTEN" and c.laddr.port==port and c.laddr.ip=="127.0.0.1"
                       for c in psutil.Process(proc.pid).net_connections(kind="tcp")):
                    browser=Profile(proc,port)
                    if browser.tabs():
                        break
                time.sleep(.1)
            else:
                raise RuntimeError("Chrome did not open the dedicated test socket")
            yield browser
        finally:
            if browser is not None:
                proc=browser.proc
            if proc.poll() is None:
                try:
                    with urlopen(f"http://127.0.0.1:{port}/json/version",timeout=2) as response:
                        ws_url=json.load(response)["webSocketDebuggerUrl"]
                    if any(c.status=="LISTEN" and c.laddr.port==port
                           for c in psutil.Process(proc.pid).net_connections(kind="tcp")):
                        with connect(ws_url,open_timeout=2,close_timeout=1) as ws:
                            ws.send(json.dumps(dict(id=1,method="Browser.close")))
                        proc.wait(timeout=6)
                finally:
                    if proc.poll() is None:
                        proc.terminate()
                        proc.wait(timeout=6)


@contextmanager
def pair(exe, excluded, *, headless=False, docs=False, shop=False):
    profiles={}
    with ExitStack() as stack:
        for port in range(9299,9226,-1):
            if port==excluded:
                continue
            # Keep an independent loopback reservation while Chrome starts,
            # serves and exits. A TCP availability probe alone races other
            # simultaneous tests between close() and the Chrome child bind.
            lease = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            try:
                lease.bind(("127.0.0.1",port))
                with socket.socket() as sock:
                    sock.bind(("127.0.0.1",port))
            except OSError:
                lease.close()
                continue
            stack.enter_context(lease)
            print("Reserved guest port",port,flush=True)
            key="blue" if not profiles else "red"
            profiles[key]=stack.enter_context(profile(exe,port,headless=headless,docs=docs,shop=shop))
            if len(profiles)==2:
                break
        assert len(profiles)==2
        yield profiles

async def restart_check():
    """Hold the adopted endpoint constant while replacing the underlying browser."""
    import sys
    sys.path.insert(0,os.environ.get("XOD_BENCH_BACKEND",str(Path(__file__).resolve().parents[2])))
    from app.services.browser_sandbox import BrowserSandboxService
    sb=BrowserSandboxService()
    exe=sb._get_chrome_path()
    with socket.socket() as sock:
        sock.bind(("127.0.0.1",0))
        port=sock.getsockname()[1]
    with profile(exe, port) as first:
        attached=await sb.adopt_user_chrome(port)
        assert attached["success"],attached.get("error")
        assert attached["identity"]["pid"]==first.proc.pid
        print("Guest labeled signed in",attached["identity"]["signed_in_profile"])
        assert (await sb.manage_tabs("list"))["success"]
    with profile(exe,port) as second:
        assert second.proc.pid!=first.proc.pid
        listed=await sb.manage_tabs("list")
        assert not (await sb.manage_tabs("new",url="about:blank"))["success"]
        assert len(second.tabs())==1
        print("Replacement automatically accepted",listed["success"])
        assert not listed["success"] and "changed" in listed["error"].lower(), "stale attachment"
        assert not attached["identity"]["signed_in_profile"]
        stale = await sb.adopt_user_chrome(port,expected_instance=attached["identity"]["browser_instance"])
        assert not stale["success"]
        assert (await sb.adopt_user_chrome(port))["success"]
        assert (await sb.manage_tabs("list"))["tabs"][0]["id"]==second.tabs()[0]["id"]
        sb.detach_user_chrome()
        assert second.proc.poll() is None
        print("PASS replacement requires explicit adoption and detach leaves the browser open")


if __name__=="__main__":
    import asyncio
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        os.environ.update(XOD_DATA_DIR=tmp,XOD_SPEECH="off",XOD_NO_UPDATE_CHECK="1")
        asyncio.run(restart_check())
