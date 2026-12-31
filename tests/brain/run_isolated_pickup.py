"""Run pickup tests against checkout chat with temporary data and a separate Chrome."""
import asyncio, json, os, socket, subprocess, sys, tempfile
from pathlib import Path
import httpx
import run_chat_pickup as pickup

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
if "--child" not in sys.argv:
    from app.config import settings
    assert settings.llm_provider == "fireworks" and settings.fireworks_api_key and not settings.inference_paused
    raise SystemExit(subprocess.run([sys.executable,"-B","-X","utf8",__file__,*sys.argv[1:],"--child"],
        input=json.dumps([settings.llm_model,settings.fireworks_api_key]),text=True).returncode)

tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
os.environ.update(XOD_DATA_DIR=tmp.name, XOD_SPEECH="off", XOD_NO_UPDATE_CHECK="1",
                  PYTHON_KEYRING_BACKEND="keyring.backends.null.Keyring")
with socket.socket() as sock:
    sock.bind(("127.0.0.1",0))
    os.environ["XOD_BROWSER_PORT"] = str(sock.getsockname()[1])
from app import paths
paths.DEV_ENV_PATH = Path(tmp.name)/"absent.env"
from app import main
from app.config import settings
from app.services import storage, run_mode
from app.services.browser_sandbox import browser_sandbox_service as browser

async def run():
    storage.init_db()
    run_mode.desktop_state(True)
    settings.llm_provider = "fireworks"
    settings.llm_model,settings.fireworks_api_key = json.loads(sys.stdin.read())
    settings.llm_base_url = "https://api.fireworks.ai/inference/v1"
    settings.fixed_inference = True
    loop = asyncio.get_running_loop()
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=main.app),base_url="http://127.0.0.1") as client:
        def call(path,data=None):
            url = "/api/"+path
            req = client.get(url) if data is None else client.post(url,json=data)
            response = asyncio.run_coroutine_threadsafe(req,loop).result(timeout=240)
            response.raise_for_status()
            if path != "chat":
                return response.json()
            return [json.loads(line[6:]) for line in response.iter_lines() if line.startswith("data: {")]
        pickup.api = call
        try:
            cards = "--cards" in sys.argv
            missing = "--missing" in sys.argv
            delayed = "--delayed" in sys.argv
            panels = "--panels" in sys.argv or missing or delayed
            await asyncio.to_thread(pickup.run,sys.argv[1],rows=not (cards or panels),cards=cards,
                                    panels=panels,missing=missing,delayed=delayed,
                                    pages="--pages" in sys.argv,cycle="--cycle" in sys.argv,
                                    dynamic="--dynamic" in sys.argv,stalled="--stalled" in sys.argv)
        finally:
            await asyncio.to_thread(browser.close)

asyncio.run(run())
