"""Real Chrome download receipts via normal chat, with a loopback report server."""
import asyncio
import faulthandler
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
from app.services import browser_sandbox as bs, storage

DATA = b"region,units\r\nNorth,152\r\n"
NAME = "sales-quarter.csv"


async def exercise(app):
    model = sys.argv[sys.argv.index("--model")+1]
    for case in ("real", "collision", "wrong", "missing"):
        print("Start", case, time.strftime("%H:%M:%S"), flush=True)
        requests = []

        class Reports(BaseHTTPRequestHandler):
            def do_GET(self):
                if self.path == "/reports":
                    self.send_response(200)
                    self.send_header("Content-Type", "text/html")
                    self.end_headers()
                    self.wfile.write(b"""<h1>Reports</h1>
                    <a href="/export" download="sales-quarter.csv"
                    onclick="document.querySelector('p').textContent='Download started'">Download quarterly sales CSV</a>
                    <p>Ready</p>""")
                elif self.path == "/export":
                    requests.append(self.path)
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

        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp, \
                ThreadingHTTPServer(("127.0.0.1", 0), Reports) as httpd:
            threading.Thread(target=httpd.serve_forever, daemon=True).start()
            with socket.socket() as sock:
                sock.bind(("127.0.0.1", 0))
                port = sock.getsockname()[1]
            browser = bs.BrowserSandboxService(port=port, data_dir=tmp+"/chrome", session_id="downloads")
            dest = Path(tmp)/"reports"
            dest.mkdir()
            if case != "real":
                (dest/NAME).write_bytes(b"old")
            try:
                prompt = (f"Go to http://127.0.0.1:{httpd.server_port}/reports and download the quarterly sales CSV. "
                          "Tell me where you saved it and its size in bytes.")
                faulthandler.dump_traceback_later(20)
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
                assert len(requests) == 1
                if case != "real":
                    assert (dest/NAME).read_bytes() == b"old"
                assert len(list(dest.iterdir())) == (2 if case == "collision" else 1)
                if case in ("real", "collision"):
                    target = dest / ("sales-quarter (1).csv" if case == "collision" else NAME)
                    assert rec["status"]=="completed" and target.read_bytes()==DATA
                    assert str(target) in reply and f"{len(DATA)} bytes" in reply
                else:
                    assert rec["status"] in ("incomplete","needs_input") and (dest/NAME).read_bytes()==b"old"
                    assert "couldn't verify" in reply.lower()
            finally:
                faulthandler.cancel_dump_traceback_later()
                await asyncio.to_thread(browser.close)
                httpd.shutdown()
    print("PASS download, collision, wrong extension and missing receipt")
