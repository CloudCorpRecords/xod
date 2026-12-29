"""Real Chrome download receipts via normal chat, with a loopback report server."""
import asyncio
from contextlib import ExitStack
import json
import socket
import sys
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

import httpx
from app.services import browser_sandbox as bs, resources, storage

DATA = b"region,units\r\nNorth,152\r\n"
NAME = "sales-quarter.csv"


def pending_calls():
    for task in asyncio.all_tasks():
        node = task.get_coro()
        frames = []
        while node and len(frames) < 40:
            frame = getattr(node, "cr_frame", None)
            if frame:
                frames.append(f"{Path(frame.f_code.co_filename).name}:{frame.f_lineno}:{frame.f_code.co_name}")
            node = getattr(node, "cr_await", None)
        print("Awaiting", " ".join(frames[-10:]), flush=True)


async def exercise(app):
    model = sys.argv[sys.argv.index("--model")+1]
    attached = "--attached-download" in sys.argv
    cases = ("real", "collision", "wrong", "missing")
    if attached:
        sys.path.insert(0, str(Path(__file__).resolve().parents[1]/"brain"))
        from visible_profiles import profile
        from app.services import browser_download, browser_choice
        cases = ("parallel", "collision", "ambiguous", "missing")
    if "--download-case" in sys.argv:
        case = sys.argv[sys.argv.index("--download-case")+1]
        assert case in cases
        cases = (case,)
    for case in cases:
        print("Start", case, time.strftime("%H:%M:%S"), flush=True)
        requests = []
        visits = []
        competing = threading.Event()

        class Reports(BaseHTTPRequestHandler):
            def do_GET(self):
                if self.path == "/reports":
                    visits.append(self.path)
                    self.send_response(200)
                    self.send_header("Content-Type", "text/html")
                    self.end_headers()
                    self.wfile.write(b"""<h1>Reports</h1>
                    <a href="/export" download="sales-quarter.csv"
                    onclick="document.querySelector('p').textContent='Download started'">Download quarterly sales CSV</a>
                    <p>Ready</p>""")
                elif self.path == "/export":
                    requests.append(self.path)
                    if attached and case in ("parallel", "ambiguous", "missing"):
                        name = NAME if case == "ambiguous" else "unrelated.csv"
                        chrome.call("Runtime.evaluate", target=other, userGesture=True,
                                    expression=f"""let a=document.createElement('a');a.download='{name}';
                                    a.href=URL.createObjectURL(new Blob(['{"x"*len(DATA)}']));a.click()""")
                        competing.set()
                    self.send_response(204 if case == "missing" else 200)
                    if case != "missing":
                        name = "sales-error.txt" if case == "wrong" else NAME
                        self.send_header("Content-Disposition", f'attachment; filename="{name}"')
                        self.send_header("Content-Type", "text/csv")
                        self.send_header("Content-Length", str(len(DATA)))
                    self.end_headers()
                    if case != "missing":
                        self.wfile.write(DATA[:5])
                        time.sleep(.7)
                        self.wfile.write(DATA[5:])
                else:
                    self.send_error(404)

        with ExitStack() as stack, tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp, \
                ThreadingHTTPServer(("127.0.0.1", 0), Reports) as httpd:
            threading.Thread(target=httpd.serve_forever, daemon=True).start()
            with socket.socket() as sock:
                sock.bind(("127.0.0.1", 0))
                port = sock.getsockname()[1]
            browser = bs.BrowserSandboxService(port=port, data_dir=tmp+"/chrome", session_id="downloads")
            dest = Path(tmp)/"reports"
            dest.mkdir()
            if attached:
                with socket.socket() as sock:
                    sock.bind(("127.0.0.1",0))
                    chrome_port = sock.getsockname()[1]
                chrome = stack.enter_context(profile(r"C:\Program Files\Google\Chrome\Application\chrome.exe",
                                                     chrome_port, downloads=dest))
                stack.enter_context(patch.object(browser_choice, "ports", return_value=[]))
                stack.enter_context(patch.object(browser_download, "downloads_folder", return_value=dest, create=True))
                # No profile discovery outside this test, even on a failed match.
                report = chrome.tabs()[0]["id"]
                url = f"http://127.0.0.1:{httpd.server_port}/reports"
                chrome.call("Page.navigate", url=url)
                other = chrome.call("Target.createTarget",target=report,url="about:blank")["targetId"]
                assert (await browser.adopt_user_chrome(chrome_port))["success"]
                assert len(chrome.tabs())==2
            if case in ("collision", "wrong", "missing"):
                (dest/NAME).write_bytes(b"old")
            try:
                prompt = (f"Go to http://127.0.0.1:{httpd.server_port}/reports and download the quarterly sales CSV. "
                          "Tell me where you saved it and its size in bytes.")
                if attached:
                    prompt = (f"Use my open Chrome tab at {url} and download the quarterly sales CSV. "
                              "Tell me where you saved it and its size in bytes.")
                diagnostic = asyncio.get_running_loop().call_later(18, pending_calls)
                with patch.object(bs, "browser_sandbox_service", browser):
                    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1") as client:
                        res = await asyncio.wait_for(client.post("/api/chat", json={"messages":[{"role":"user","content":prompt}],
                            "active_workspace_path":str(dest), "fireworks_model":model}), 130)
                events = [json.loads(line[6:]) for line in res.text.splitlines() if line.startswith("data: ")]
                sid = next(e["session_id"] for e in events if e["type"]=="session_info")
                reply = storage.get_session_messages(sid)[-1]["content"]
                rec = browser.latest_mission or {}
                print("Result",case,rec.get("status"),len(requests),list(dest.iterdir()),reply[:320],flush=True)
                assert set(next(e["models"] for e in events if e["type"]=="model_usage")) == {"accounts/fireworks/models/"+model}
                probe = resources.acquire("browser", "test-next-chat", ttl=2)
                try:
                    assert probe["granted"], f"Browser held after {case}"
                finally:
                    resources.release(probe["claim_id"])
                assert len(requests) == 1
                if attached:
                    print("Attached",browser.browser_mode,browser.active_tab_id==report,len(chrome.tabs()),flush=True)
                    assert browser.active_tab_id == report and browser.browser_mode == "user_chrome"
                    assert len(visits)==1, "Reloaded the original page"
                    assert {t["id"]:t["url"] for t in chrome.tabs()} == {report:url,other:"about:blank"}
                    if case in ("parallel", "ambiguous", "missing"):
                        assert competing.is_set()
                    if case in ("parallel", "missing"):
                        assert (dest/"unrelated.csv").read_bytes()==b"x"*len(DATA)
                    if case == "ambiguous":
                        assert sorted(f.read_bytes() for f in dest.iterdir()) == sorted([DATA,b"x"*len(DATA)])
                        assert rec["status"]=="incomplete" and "couldn't verify" in reply.lower()
                        continue
                if case in ("collision", "wrong", "missing"):
                    assert (dest/NAME).read_bytes() == b"old"
                assert len(list(dest.iterdir())) == (2 if case == "collision" or attached else 1)
                if case in ("real", "collision", "parallel"):
                    target = dest / ("sales-quarter (1).csv" if case == "collision" else NAME)
                    assert rec["status"]=="completed" and target.read_bytes()==DATA
                    assert str(target) in reply and f"{len(DATA)} bytes" in reply
                    assert any(step.get("verified") == "download" for step in rec["steps"])
                else:
                    assert rec["status"] in ("incomplete","needs_input") and (dest/NAME).read_bytes()==b"old"
                    assert "couldn't verify" in reply.lower()
            finally:
                diagnostic.cancel()
                await asyncio.to_thread(browser.close)
                httpd.shutdown()
    print("PASS download checks", cases)
