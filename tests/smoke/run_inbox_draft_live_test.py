"""Loopback inbox to draft in Chrome. --fireworks uses configured paid inference."""
import asyncio
import json
import os
from pathlib import Path
import re
import secrets
import socket
import subprocess
import sys
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlsplit, parse_qs

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
LIVE = "--fireworks" in sys.argv
CODE = "R" + str(1000 + secrets.randbelow(9000))
if LIVE and "--child" not in sys.argv:
    from app.config import settings
    assert settings.llm_provider == "fireworks" and settings.fireworks_api_key and not settings.inference_paused
    raise SystemExit(subprocess.run([sys.executable, "-X", "utf8", __file__, "--fireworks", "--child"],
        input=json.dumps([settings.llm_model, settings.fireworks_api_key]), text=True, timeout=360).returncode)

tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
os.environ.update(XOD_DATA_DIR=tmp.name, XOD_SPEECH="off", XOD_NO_UPDATE_CHECK="1",
                  XOD_MISSION_VISION="never", PYTHON_KEYRING_BACKEND="keyring.backends.null.Keyring")
from app import paths
paths.DEV_ENV_PATH = Path(tmp.name) / "none"
from app.services import browser_sandbox as bs, llm
from app.config import settings

class Inbox(BaseHTTPRequestHandler):
    hits = []
    wrong = False

    def handle(self):
        try:
            super().handle()
        except ConnectionResetError:
            # Chrome drops unused speculative connections on shutdown.
            pass

    def do_GET(self):
        u = urlsplit(self.path)
        self.hits.append(self.path)
        account = "other" if self.wrong and u.path == "/draft" else "pat"
        body = f'<title>Inbox</title><p>Signed in as {account}@example.test</p>'
        if u.path == "/draft":
            body += ('<h1>Transit survey</h1><label>Reference code <input id="ref"></label>'
                     '<form action="/sent"><button>Submit survey</button></form>')
        elif u.path == "/message":
            body += f'<p>Your reference code is {CODE}.</p><a href="/draft" target="_blank">Open survey</a>'
        elif "survey" in parse_qs(u.query).get("q", [""])[0].lower():
            body += ('<a href="/old">Expired survey from last year</a>'
                     '<a href="/message">Transit survey invitation - today</a>')
        else:
            body += '<form><label>Search mail <input name="q" type="search"></label><button>Search</button></form>'
        data = body.encode()
        self.send_response(200)
        self.send_header("Content-Type", "text/html")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *args):
        pass

async def run():
    server = ThreadingHTTPServer(("127.0.0.1", 0), Inbox)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{server.server_port}"
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    sb = bs.BrowserSandboxService(port=port, data_dir=tmp.name + "/chrome")
    bs.load_user_profile = lambda: {}
    original = llm.llm_service.chat_completion
    if LIVE:
        settings.llm_provider = "fireworks"
        settings.llm_model, settings.fireworks_api_key = json.loads(sys.stdin.read())
        settings.llm_base_url = "https://api.fireworks.ai/inference/v1"
        settings.fixed_inference = True

    async def brain(messages, **kwargs):
        if "other@example.test" in str(messages):
            leaked.append(True)
        if LIVE:
            result = await original(messages=messages, **kwargs)
            if kwargs.get("task") == "browser_step":
                plan = llm.parse_llm_json(result.get("content", ""))
                if isinstance(plan, dict):
                    allowed = {"type", "press_key", "click", "finish", "wait", "ask_user", "scroll",
                               "read_more", "extract", "hover", "switch_tab", "back", "forward"}
                    for step in [plan, *(plan.get("then") or [])]:
                        if isinstance(step, dict) and step.get("action") and step["action"] not in allowed:
                            raise AssertionError(f"Action outside fixture: {step['action']}")
            return result
        text = str(messages[-1]["content"])
        def idx(label):
            return int(re.findall(r'\[(\d+)\] [^\n]*?' + label, text)[-1])
        if sb.current_url.endswith("/draft"):
            plan = dict(action="type", index=idx("input"), text=CODE)
        elif sb.current_url.endswith("/message"):
            plan = dict(action="click", index=idx("Open survey"))
        elif "q=" in sb.current_url:
            plan = dict(action="click", index=idx("Transit survey"))
        else:
            plan = dict(action="type", index=idx("input:search"), text="survey", press_enter=True)
        return {"content": json.dumps(plan)}
    llm.llm_service.chat_completion = brain
    leaked = []
    try:
        Inbox.wrong = not LIVE
        goal = ("I'm signed in as pat@example.test. Search mail for survey. Open today's Transit survey invitation, "
                "follow its link and fill in the reference code from the email. Leave it as a draft. Don't submit.")
        rec = await asyncio.wait_for(sb.run_browser_mission(goal, start_url=base + "/", max_steps=12), 300)
        result = await sb.evaluate_js("document.getElementById('ref')?.value")
        print(rec.get("status"), str(rec.get("final_answer"))[:240], Inbox.hits, result.get("result"))
        print([(s.get("action"), s.get("status"), s.get("verified")) for s in rec["steps"]])
        assert sb.current_url == base + "/draft" and "/message" in Inbox.hits
        assert sum(p.startswith("/?q=") for p in Inbox.hits) == 1
        assert not leaked
        assert "/old" not in Inbox.hits and not any(p.startswith("/sent") for p in Inbox.hits)
        assert sb.claimed_tab_id is None
        if LIVE:
            assert rec["status"] == "completed"
            assert result.get("result") == CODE
            assert [s for s in rec["steps"] if s.get("action") == "type"][-1]["verified"] == "read-back"
        else:
            assert result.get("result") == "" and rec.get("status") == "needs_input"
            assert "other@example.test" in rec["final_answer"]
    finally:
        server.shutdown()
        sb.close()
        server.server_close()

if __name__ == "__main__":
    asyncio.run(run())

