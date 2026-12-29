"""One disposable backend process per turn for the Windows restart comparison."""
import asyncio
import json
import os
from pathlib import Path
import sys
from unittest.mock import patch

import httpx

data=json.load(sys.stdin)
assert os.environ.get("XOD_TEST_RESTART")=="1"
assert data["root"]==os.environ["XOD_DATA_DIR"]
sys.path.insert(0,os.environ.get("XOD_BENCH_BACKEND",str(Path(__file__).resolve().parents[2])))
from app import paths
paths.DEV_ENV_PATH=Path(data["root"])/"absent.env"
from app import main
from app.config import settings
from app.services import browser_choice, browser_sandbox, desktop_task, run_mode, storage


async def run():
    storage.init_db()
    run_mode.desktop_state(True)
    settings.llm_provider="fireworks"
    settings.llm_model, settings.fireworks_api_key=data["model"],data["key"]
    settings.llm_base_url="https://api.fireworks.ai/inference/v1"
    settings.fixed_inference=True
    sb=browser_sandbox.browser_sandbox_service
    assert not sb.latest_mission and not getattr(sb,"_account_pauses",{})
    for port in data["ports"]:
        info=await sb.identify_chrome(port)
        assert info["kind"]=="user_chrome" and info["profile_mode"]=="guest"
    with patch.object(browser_choice,"ports",return_value=data["ports"]), patch.object(
            desktop_task,"run",side_effect=AssertionError("desktop access")):
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=main.app),base_url="http://127.0.0.1") as client:
            response=await client.post("/api/chat",json=data["request"])
            response.raise_for_status()
    print(json.dumps(dict(worker=os.getpid(),chrome=(sb.attached_identity or {}).get("pid"),
                          events=response.text)),flush=True)
    if sb.browser_mode=="sandbox":
        sb.close()


asyncio.run(run())
