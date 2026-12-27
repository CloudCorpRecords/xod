import asyncio
import json
import os
from pathlib import Path
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import socket
import subprocess
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
LOCAL = "--underkeel" in sys.argv
CLOUD = "--fireworks" in sys.argv
if CLOUD and "--child" not in sys.argv:
    from app.config import settings
    assert not LOCAL and settings.llm_provider == "fireworks" and settings.fireworks_api_key and not settings.inference_paused
    raise SystemExit(subprocess.run([sys.executable, "-X", "utf8", __file__, *sys.argv[1:], "--child"],
        input=json.dumps([settings.llm_model, settings.fireworks_api_key]), text=True, timeout=480).returncode)
if LOCAL:
    binary = Path(sys.argv[sys.argv.index("--underkeel")+1]).resolve(strict=True)
    assert "cpu" in binary.name.lower()
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        endpoint = f"http://127.0.0.1:{sock.getsockname()[1]}"
    os.environ.update(UNDERKEEL_CPU="1", XOD_UNDERKEEL_PATH=str(binary), XOD_UNDERKEEL_URL=endpoint)

tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
os.environ.update(XOD_DATA_DIR=tmp.name, XOD_SPEECH="off", XOD_NO_UPDATE_CHECK="1",
                  PYTHON_KEYRING_BACKEND="keyring.backends.null.Keyring")
import httpx
from app.config import settings
from app.services import storage, run_mode, llm, setup_wizard
from app.services.underkeel_engine import underkeel_engine as engine
from app import main
from app.agent import researcher, tools

from app.services import browser_sandbox as bs, browser_approval as guard, storage, sentinel, llm

posts = []


class Form(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.send_header("Content-Type", "text/html")
        self.end_headers()
        self.wfile.write(b"""<title>Job application</title><form method="post">
        <label>Full name<input type="text" name="name"></label>
        <label>Email<input type="email" name="email"></label>
        <label>Location<input type="text" name="location"></label>
        <label>Years of experience<input type="number" name="years"></label>
        <label>Work authorization<input type="text" name="authorization"></label>
        <button type="submit">Submit application</button></form>""")

    def do_POST(self):
        posts.append((self.path, self.rfile.read(int(self.headers["Content-Length"]))))
        self.send_response(200)
        self.end_headers()
        self.wfile.write(b"Ticket recorded")


async def run():
    storage.init_db()
    run_mode.desktop_state(True)
    if LOCAL:
        settings.fixed_inference = True
        assert setup_wizard.choose("underkeel", "llama3.2:1b", endpoint+"/v1", how="you")["success"]
        assert llm.llm_service.get_endpoint_info()["base_url"].startswith(endpoint+"/")
    elif CLOUD:
        settings.llm_provider = "fireworks"
        settings.llm_model, settings.fireworks_api_key = json.loads(sys.stdin.read())
        settings.llm_base_url = "https://api.fireworks.ai/inference/v1"
        settings.fixed_inference = True

    else:
        from unittest.mock import AsyncMock
        from app.services import capabilities
        capabilities._chat_model = AsyncMock(return_value={"model":"scripted", "server":"test", "tools":True})

    server = ThreadingHTTPServer(("127.0.0.1", 0), Form)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    url = f"http://127.0.0.1:{server.server_port}/"
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    sb = bs.BrowserSandboxService(port=port, data_dir=tmp.name + "/chrome")
    bs.browser_sandbox_service = sb
    bs.load_user_profile = lambda: {}
    sentinel.permissionless_mode = lambda: False

    from app.services import user_memory, job_context
    first = storage.create_session("Profile")["id"]
    second = storage.create_session("Experience")["id"]
    storage.add_message(first, "user", "My full name is Riley Park.")
    storage.add_message(first, "user", "My email is riley@example.test")
    storage.add_message(first, "assistant", "My phone is 1234567890")
    storage.add_message(first, "user", "My phone is 1234567890. Password is PRIVATE")
    storage.add_message(first, "user", "PRIVATE " * 5000)
    storage.add_message(second, "user", "I have 7 years of professional experience.")
    user_memory.add("Lives in Portland", key="city", source="you said")
    goal = f"Fill out this job application {url} using my earlier chats and leave it open for review."
    fields, _ = job_context.collect({}, goal)
    assert fields == dict(full_name="Riley Park", email="riley@example.test", location="Portland", years_of_experience="7"), fields
    assert job_context.collect({"email":"saved@example.test"}, goal)[0].get("email") is None
    user_memory.settings({"recall":False})
    assert not job_context.collect({}, goal)[0]
    user_memory.settings({"recall":True})
    decisions = []
    original = llm.llm_service.chat_completion
    async def choose(**kwargs):
        messages = kwargs["messages"]
        text = str(messages)
        print("Browser prompt", len(text), text[:110])
        assert len(text) < 650 and "PRIVATE" not in text and "Riley" not in text and "Portland" not in text
        assert "applicant profile" in text and kwargs["max_tokens"] <= 8
        decisions.append(len(text))
        if CLOUD or LOCAL:
            reply = await original(**kwargs)
            print("Decision",reply.get("_provider"),str(reply.get("content"))[:10])
            assert reply["_provider"] == ("underkeel" if LOCAL else "fireworks")
            return reply
        if "--revoke" in sys.argv:
            user_memory.settings({"recall": False})
        return {"content":"NO" if "--decline" in sys.argv else "YES"}
    llm.llm_service.chat_completion = choose
    try:
        if "--chat" in sys.argv:
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=main.app), base_url="http://127.0.0.1") as client:
                response = await client.post("/api/chat", json={"messages":[{"role":"user","content":goal}]})
                response.raise_for_status()
                result = sb.latest_mission
                assert result, response.text[-400:]
        else:
            result = await sb.run_browser_mission(goal, start_url=url, max_steps=8)
        elements = (await sb.observe(max_results=20)).get("elements", [])
        values = [e.get("value","") for e in elements if e["tag"] == "input"]
        print("Result", result["status"], result.get("final_answer"), [(e.get("label"),e.get("text"),e.get("value")) for e in elements])
        if "--revoke" in sys.argv or "--decline" in sys.argv:
            assert values == [""] * 5 and not posts and result["status"] == "needs_input"
            print("PASS withdrawal or declined plan blocked before first field")
            return
        assert values == ["Riley Park", "riley@example.test", "Portland", "7", ""], values
        assert len(decisions) == 1 and result["status"] == "needs_input" and not posts
        assert len(result["application_sources"]) == 4
        storage.add_message(second, "user", "My email is another@example.test")
        assert "email" not in job_context.collect({},goal)[0]
        user_memory.forget_all()
        assert not job_context.collect({},goal)[0]
        print("PASS two chats plus saved memory, four verified Chrome fields, unknown answer blank, no submission")
    finally:
        sb.close()
        server.shutdown()
        server.server_close()
        if LOCAL and engine.ours_running():
            await engine.stop()


asyncio.run(run())
