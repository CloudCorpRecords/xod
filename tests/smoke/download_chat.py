"""Real Chrome download receipts via normal chat, with a loopback report server."""
import asyncio
from contextlib import ExitStack
import json
import os
import socket
import secrets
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
        from app.services import browser_choice
        cases = ("parallel", "collision", "ambiguous", "missing")
    if "--long-download" in sys.argv:
        cases = ("slow", "stalled")
    if "--redirect-download" in sys.argv:
        cases = ("redirect", "substituted") if attached else ("redirect",)
    if "--analyze-download" in sys.argv:
        cases = ("sales", "returns", "incomplete-data")
    if "--csv-follow" in sys.argv:
        cases = ("sales", "returns")
    if "--download-case" in sys.argv:
        case = sys.argv[sys.argv.index("--download-case")+1]
        assert case in cases
        cases = (case,)
    for case in cases:
        print("Start", case, time.strftime("%H:%M:%S"), flush=True)
        requests = []
        visits = []
        hops = []
        competing = threading.Event()
        stop = threading.Event()
        started = []
        payload = (DATA + b"West,234\r\n" * 1_600_000) if case in ("slow", "stalled") else DATA

        analyze = "--analyze-download" in sys.argv
        if analyze:
            a = 1100 + secrets.randbelow(800)
            b = 900 + secrets.randbelow(200)
            c = a + 50
            if case == "returns":
                question = "What's the total refund amount by store, and which store had the lowest total?"
                payload = (f'\ufeffstore,amount,ref\r\n"Ash, East",{a}.25,X\r\nBay,{c}.10,Y\r\n'
                           f'"Ash, East",{b}.05,Z\r\n').encode()
            else:
                question = "Which region sold the most units? Give me the winning region's total and the overall total."
                payload = (f"region,units,notes\r\nNorth,{a},private-test-note\r\nSouth,{c},ok\r\n"
                           f"North,{b if case == 'sales' else 'N/A'},ok\r\n").encode()

        class Reports(BaseHTTPRequestHandler):
            def do_GET(self):
                if self.path == "/reports":
                    visits.append(self.path)
                    self.send_response(200)
                    self.send_header("Content-Type", "text/html")
                    self.end_headers()
                    if case in ("redirect", "substituted", "sales"):
                        extra = b' onclick="event.preventDefault();location.href=\'/other\'"' if case == "substituted" else b""
                        self.wfile.write(b'<h1>Reports</h1><a href="/link"' + extra + b'>Download quarterly sales CSV</a>')
                        return
                    self.wfile.write(b"""<h1>Reports</h1>
                    <a href="/export" download="sales-quarter.csv"
                    onclick="document.querySelector('p').textContent='Download started'">Download quarterly sales CSV</a>
                    <p>Ready</p>""")
                elif self.path in ("/link", "/other", "/delivery"):
                    hops.append(self.path)
                    self.send_response(307 if self.path == "/delivery" else 302)
                    self.send_header("Location", f"http://localhost:{httpd.server_port}/export" if self.path == "/delivery" else "/delivery")
                    self.end_headers()
                elif self.path == "/export":
                    requests.append(self.path)
                    started.append(time.monotonic())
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
                        self.send_header("Content-Length", str(len(payload)))
                    self.end_headers()
                    if case in ("slow", "stalled"):
                        for offset in range(0, len(payload), 400000):
                            if offset and stop.wait(90 if case == "stalled" else .9):
                                return
                            self.wfile.write(payload[offset:offset+400000])
                            self.wfile.flush()
                    elif case != "missing":
                        self.wfile.write(payload[:5])
                        time.sleep(.7)
                        self.wfile.write(payload[5:])
                else:
                    self.send_error(404)

        with ExitStack() as stack, tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp, \
                ThreadingHTTPServer(("127.0.0.1", 0), Reports) as httpd:
            threading.Thread(target=httpd.serve_forever, daemon=True).start()
            with socket.socket() as sock:
                sock.bind(("127.0.0.1", 0))
                port = sock.getsockname()[1]
            browser = bs.BrowserSandboxService(port=port, data_dir=tmp+"/chrome", session_id="downloads")
            dest = Path(tmp)/"Custom reports"
            dest.mkdir()
            if attached:
                with socket.socket() as sock:
                    sock.bind(("127.0.0.1",0))
                    chrome_port = sock.getsockname()[1]
                chrome = stack.enter_context(profile(r"C:\Program Files\Google\Chrome\Application\chrome.exe",
                                                     chrome_port, downloads=dest))
                stack.enter_context(patch.object(browser_choice, "ports", return_value=[]))
                # No profile discovery outside this test, even on a failed match.
                report = chrome.tabs()[0]["id"]
                url = f"http://127.0.0.1:{httpd.server_port}/reports"
                chrome.call("Page.navigate", url=url)
                other = chrome.call("Target.createTarget",target=report,url="about:blank")["targetId"]
                assert (await browser.adopt_user_chrome(chrome_port))["success"]
                assert len(chrome.tabs())==2
            if case in ("collision", "wrong", "missing", "returns"):
                (dest/NAME).write_bytes(b"old")
            try:
                prompt = (f"Go to http://127.0.0.1:{httpd.server_port}/reports and download the quarterly sales CSV. "
                          "Tell me where you saved it and its size in bytes.")
                if attached:
                    prompt = (f"Use my open Chrome tab at {url} and download the quarterly sales CSV. "
                              "Tell me where you saved it and its size in bytes.")
                if analyze:
                    prompt = prompt.split("Tell me where")[0] + question
                if analyze:
                    from app.services import llm
                    original = llm.llm_service.chat_completion
                    prompts = []
                    async def audit(*args, **kwargs):
                        prompts.append(("private-test-note" in str((args, kwargs)), kwargs.get("task")))
                        return await original(*args, **kwargs)
                    stack.enter_context(patch.object(llm.llm_service, "chat_completion", audit))
                diagnostic = asyncio.get_running_loop().call_later(70 if case in ("slow", "stalled") else 18, pending_calls)
                with patch.object(bs, "browser_sandbox_service", browser):
                    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1") as client:
                        res = await asyncio.wait_for(client.post("/api/chat", json={"messages":[{"role":"user","content":prompt}],
                            "active_workspace_path":tmp if attached else str(dest), "fireworks_model":model}), 130)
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
                elapsed = time.monotonic()-started[0]
                print("Transfer seconds",round(elapsed,1),flush=True)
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
                if analyze:
                    target = dest / ("sales-quarter (1).csv" if case=="returns" else NAME)
                    assert target.read_bytes() == payload and str(target) in reply
                    if case == "returns":
                        assert (dest/NAME).read_bytes() == b"old"
                    if case == "sales":
                        assert hops == ["/link", "/delivery"]
                    assert any(st.get("verified")=="download" for st in rec["steps"])
                    assert rec["steps"][-1]["action"] == "analyze_csv"
                    answer = reply.split("<details>")[0].lower().replace(",","")
                    assert "private-test-note" not in reply
                    assert any(task == "browser_step" for _,task in prompts) and not any(leak for leak,_ in prompts)
                    print("Audited model calls",len(prompts),flush=True)
                    if case == "incomplete-data":
                        assert rec["status"] == "incomplete" and "units" in answer
                    else:
                        assert rec["status"] == "completed"
                        if case == "sales":
                            assert all(x in answer for x in ("highest total for units — **north**",str(a+b),str(a+b+c))), answer
                        else:
                            assert all(x in answer for x in ("ash", "bay",f"{a+b}.30",f"{c}.10","lowest total for amount — **bay**")), answer
                    if "--csv-follow" in sys.argv:
                        calls = len(prompts)
                        async def ask(text, restart=False):
                            if restart:
                                process = await asyncio.create_subprocess_exec(
                                    sys.executable, "-B", "-X", "utf8", str(Path(__file__).with_name("report_restart.py")),
                                    sid, tmp if attached else str(dest), text)
                                assert await asyncio.wait_for(process.wait(), timeout=45) == 0
                                content = storage.get_session_messages(sid)[-1]["content"]
                                assert len(requests)==len(visits)==1 and "Calculated from" in content
                                print("Verified restart", text, flush=True)
                                return content.lower().replace(",","")
                            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1") as chat:
                                again = await asyncio.wait_for(chat.post("/api/chat", json={
                                    "session_id":sid,"messages":[{"role":"user","content":text}],
                                    "active_workspace_path":tmp if attached else str(dest),"fireworks_model":model}), 75)
                            stream = [json.loads(line[6:]) for line in again.text.splitlines() if line.startswith("data: ")]
                            content = storage.get_session_messages(sid)[-1]["content"]
                            print("Follow-up",text,content[:220],len(prompts)-calls,flush=True)
                            assert any(e.get("type")=="done" for e in stream)
                            assert len(prompts)==calls and len(requests)==len(visits)==1
                            return content.lower().replace(",","")
                        field = "region" if case=="sales" else "store"
                        average = await ask(f"What was the average by {field}?", restart="--restart-report" in sys.argv)
                        from decimal import Decimal
                        expected = (Decimal(a+b) + (Decimal("0.30") if case=="returns" else 0)) / 2
                        assert f"{expected:f}" in average and ("north" if case=="sales" else "ash east") in average
                        counted = await ask(f"How many rows per {field}?")
                        assert "| 2 |" in counted and "| 1 |" in counted
                        info = target.stat()
                        target.write_bytes(payload.replace(str(a).encode(), b"9999", 1))
                        os.utime(target, ns=(info.st_atime_ns, info.st_mtime_ns))
                        changed = await ask(f"What was the average by {field}?")
                        assert "changed" in changed and "9999" not in changed
                        from app.services import download_table
                        workspace = tmp if attached else str(dest)
                        query = f"Average by {field}?"
                        nxt = storage.add_message(sid, "user", query)["id"]
                        assert download_table.followup(sid, nxt, query, workspace+"-other") is None
                        storage.add_message(sid, "assistant", "Moving to another topic")
                        later = storage.add_message(sid, "user", query)["id"]
                        assert download_table.followup(sid, later, query, workspace) is None
                        storage.delete_session(sid)
                        from contextlib import closing
                        with closing(storage.get_db_connection()) as db:
                            assert not db.execute("SELECT 1 FROM chat_csv_receipts WHERE session_id=?", (sid,)).fetchone()
                        print("PASS workspace isolation, topic boundary and deletion", flush=True)
                    continue
                if case in ("redirect", "substituted"):
                    print("Redirects", hops, flush=True)
                    assert hops == ["/link" if case=="redirect" else "/other", "/delivery"]
                    if case == "substituted":
                        assert (dest/NAME).read_bytes() == DATA
                        assert rec["status"]=="incomplete" and "couldn't verify" in reply.lower()
                        continue
                if case == "stalled":
                    assert rec["status"]=="incomplete" and "couldn't verify" in reply.lower()
                    assert not (dest/NAME).exists() and 19 <= elapsed < 50
                    if not attached:
                        assert not list(dest.iterdir()), "abandoned sandbox download"
                    continue
                if case == "slow":
                    assert elapsed >= 35
                    progress = [e["content"] for e in events if e.get("type")=="status"
                                and str(e.get("content", "")).startswith("Downloading ")]
                    print("Progress",len(progress),progress[:1],progress[-1:],flush=True)
                    assert len(set(progress)) >= 3
                if case in ("collision", "wrong", "missing"):
                    assert (dest/NAME).read_bytes() == b"old"
                assert len(list(dest.iterdir())) == (2 if case == "collision" or (attached and case not in ("slow", "redirect")) else 1)
                if case in ("real", "collision", "parallel", "slow", "redirect"):
                    target = dest / ("sales-quarter (1).csv" if case == "collision" else NAME)
                    assert rec["status"]=="completed" and target.read_bytes()==payload
                    assert str(target) in reply and f"{len(payload)} bytes" in reply
                    assert any(step.get("verified") == "download" for step in rec["steps"])
                else:
                    assert rec["status"] in ("incomplete","needs_input") and (dest/NAME).read_bytes()==b"old"
                    assert "couldn't verify" in reply.lower()
            finally:
                stop.set()
                diagnostic.cancel()
                await asyncio.to_thread(browser.close)
                httpd.shutdown()
    print("PASS download checks", cases)
