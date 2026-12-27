"""Queue crash at the instant a loopback server has accepted an approved form.

Uses Node Playwright and an isolated Chrome profile. The queue, approval,
restart and HTTP request are real. A scripted stream supplies the click.
"""
import asyncio
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
from unittest.mock import AsyncMock

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

CLICK = """
const {chromium} = require('playwright');
(async () => {
  const browser = await chromium.launch({channel:'chrome', headless:true, args:['--disable-gpu']});
  try {
    const page = await browser.newPage();
    await page.goto('http://127.0.0.1:' + Number(process.argv[1]) + '/');
    await page.getByRole('button',{name:'Submit'}).click();
    await page.getByText('Recorded').waitFor({timeout:5000});
  } finally { await browser.close() }
})().catch(e => { console.error(e); process.exitCode=1 });
"""


async def child(mode, port):
    from app.services import task_queue as tq, browser_sandbox, orchestrator
    tq.notify = tq._phone = lambda *args: None
    stepwise = "--stepwise" in sys.argv
    if not stepwise:
        orchestrator.start_pool = lambda q: None
        orchestrator.stop_pool = lambda: None
    orchestrator._search_memory_first = AsyncMock(return_value={})
    q = tq.TaskQueue()
    q._ensure_tab = AsyncMock(return_value=True)
    if mode == "first":
        tid = q.create("Submit the disposable test form.", mode="stepwise" if stepwise else None)["id"]
        if stepwise:
            step = orchestrator._item("Submit the disposable test form.")
            step.update(status="blocked", waiting=True, gate="Submit")
            orchestrator.save_plan(tid, [step], [], bump=True)
        q._update(tid, status="waiting", waiting_kind="approval", next_action=None,
                  pending_json={"label": "Submit", "goal": "Submit the disposable test form."})
        assert q.approve(tid)["success"]
    else:
        tid = q.list()[0]["id"]

    async def stream(task_id, message, steps, framing):
        assert task_id == tid and message == "go ahead"
        assert browser_sandbox.browser_sandbox_service.pending_submit["label"] == "Submit"
        subprocess.run(["node", "-e", CLICK, str(int(port))], timeout=30, check=True)
        os._exit(71)

    async def run_step(queue, task_id, prompt, steps):
        if mode == "restart":
            os._exit(72)  # Even asking a worker to run this step again is a failure.
        await stream(task_id, prompt, steps, None)

    orchestrator._run_step = run_step
    q._stream = stream
    q.start()
    try:
        async with asyncio.timeout(15):
            while q.get(tid)["status"] in ("queued", "working"):
                await asyncio.sleep(.05)
        result = q.get(tid)
        print(mode, result["status"], result.get("result"), flush=True)
        assert mode == "restart" and result["status"] == "failed"
        assert "check" in result["result"].lower()
        assert not result["pending_json"] and not result["next_action"]
        assert not q.approve(tid)["success"]
    finally:
        q.stop()


def run():
    accepted = []

    class Form(BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200)
            self.send_header("Content-Type", "text/html")
            self.end_headers()
            self.wfile.write(b'<form method="post"><input name="item" value="sample"><button>Submit</button></form>')

        def do_POST(self):
            assert self.path == "/"
            accepted.append(self.rfile.read(int(self.headers["Content-Length"])))
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b"Recorded")

    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp, ThreadingHTTPServer(("127.0.0.1", 0), Form) as server:
        threading.Thread(target=server.serve_forever, daemon=True).start()
        env = dict(os.environ, XOD_DATA_DIR=tmp, XOD_SPEECH="off", XOD_NO_UPDATE_CHECK="1",
                   PYTHON_KEYRING_BACKEND="keyring.backends.null.Keyring")
        try:
            for mode, expected in (("first", 71), ("restart", 0), ("restart", 0)):
                rc = subprocess.run([sys.executable, "-B", "-X", "utf8", __file__, mode,
                                     str(server.server_port), *sys.argv[1:]], env=env, timeout=65).returncode
                print(mode, "exit", rc, "POSTs", len(accepted), flush=True)
                assert rc == expected and accepted == [b"item=sample"]
        finally:
            server.shutdown()
    print("PASS one approval, one accepted form, two restarts without replay")


if __name__ == "__main__":
    if sys.argv[1:] in ([], ["--stepwise"]):
        run()
    else:
        asyncio.run(child(*sys.argv[1:3]))
