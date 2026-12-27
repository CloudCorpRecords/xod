"""Exercise the engine selector with Xod's Chrome sandbox and isolated settings."""
import asyncio
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import socket
import sys
import tempfile
import threading

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
os.environ.update(XOD_DATA_DIR=tmp.name, HOME=tmp.name, XOD_SPEECH="off",
                  XOD_NO_UPDATE_CHECK="1", PYTHON_KEYRING_BACKEND="keyring.backends.null.Keyring")
from app import main
from app.config import settings
from app.services import browser_sandbox as bs, storage, inference_policy, verification_backup

storage.init_db()
settings.llm_provider = "fireworks"
settings.llm_model = "test-primary"
settings.fixed_inference = settings.inference_paused = False
inference_policy.set_allowed(True)
storage.set_setting("inference_last_local", json.dumps(dict(
    provider="local", base_url="http://127.0.0.1:50991/v1", model="fixture")))
script = (Path(main.__file__).parent / "static/js/engine_control.js").read_text(encoding="utf8")


class Page(BaseHTTPRequestHandler):
    def reply(self, body, mime="application/json"):
        self.send_response(200)
        self.send_header("Content-Type", mime + "; charset=utf-8")
        self.end_headers()
        self.wfile.write(body.encode())

    def do_GET(self):
        if self.path == "/":
            self.reply('<section id="engineControl"></section><script>' + script +
                       '</script><script>window.XodEngine.refresh()</script>', "text/html")
        elif self.path == "/api/inference/control":
            self.reply(json.dumps(asyncio.run(main.inference_control_view())))
        else:
            self.send_error(404)

    def do_POST(self):
        if self.path != "/api/inference/control":
            return self.send_error(404)
        req = main.EngineAction(**json.loads(self.rfile.read(int(self.headers["Content-Length"]))))
        if req.action not in ("verification_backup", "fixed", "flexible"):
            return self.send_error(400)
        self.reply(json.dumps(asyncio.run(main.inference_control_change(req))))


async def run():
    server = ThreadingHTTPServer(("127.0.0.1", 0), Page)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    bs.load_user_profile = lambda: {}
    sb = bs.BrowserSandboxService(port=port, data_dir=tmp.name + "/chrome")
    sb.headless = True

    async def expect(value, note, active):
        for _ in range(100):
            state = (await sb.evaluate_js("""[document.querySelector('[data-xe=backup]').value,
                    document.querySelector('[data-xe=backupNote]').textContent,
                    document.querySelector('#engineControl').hasAttribute('aria-busy')]"""))["result"]
            if state and state[0] == value and note in state[1] and not state[2]:
                assert verification_backup.status()["active"] == active
                return
            await asyncio.sleep(.1)
        raise AssertionError(state)

    async def select(value):
        await sb.evaluate_js(f"""(() => {{const el=document.querySelector('[data-xe=backup]');
            el.value='{value}'; el.dispatchEvent(new Event('change'));}})()""")

    try:
        await sb.navigate(f"http://127.0.0.1:{server.server_port}/")
        await expect("off", "Choose", False)
        await select("local")
        await expect("local", "fixture", True)
        await sb.evaluate_js("document.querySelector('[data-xe=fixed]').click()")
        await expect("local", "inactive", False)
        await sb.evaluate_js("document.querySelector('[data-xe=fixed]').click()")
        await expect("local", "fixture", True)
        await select("continue_local")
        await expect("continue_local", "worker history", True)
        assert verification_backup.worker_endpoint()["model"] == "fixture"
        assert not verification_backup.worker_endpoint(draft=True)
        await sb.evaluate_js("document.querySelector('[data-xe=drafts]').click()")
        await expect("continue_local", "field data", True)
        assert verification_backup.worker_endpoint(draft=True)["model"] == "fixture"
        await select("off")
        await expect("off", "Choose", False)
        print("PASS Chrome selector enabled backup, suspended on fixed, resumed on flexible, opted into worker and draft continuation, disabled")
    finally:
        sb.close()
        server.shutdown()
        server.server_close()


if __name__ == "__main__":
    asyncio.run(run())
