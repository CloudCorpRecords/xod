"""Windows smoke. Args: resources, stock Electron exe, isolated matching shell, optional CPU Underkeel exe.
Use --fireworks instead of a CPU path for metered cloud review. Otherwise scripted review by default.
Requires Node playwright. Uses synthetic files, no startup jobs or installed desktop profile.
"""
import asyncio
import json
import os
from pathlib import Path
import secrets
import socket
import subprocess
import sys
import tempfile

if not __debug__:
    raise SystemExit("This smoke test requires enabled assertions")
resources, binary, shell = (Path(arg).resolve(strict=True) for arg in sys.argv[1:4])
sys.path.insert(0, str(resources / "backend"))
mode = sys.argv[4] if len(sys.argv) > 4 else ""
cloud = mode == "--fireworks"
if cloud and "--child" not in sys.argv:
    from app.config import settings
    assert settings.llm_provider == "fireworks" and settings.fireworks_api_key and not settings.inference_paused
    raise SystemExit(subprocess.run([sys.executable, "-I", "-B", "-u", __file__, *sys.argv[1:], "--child"],
                      input=json.dumps([settings.llm_model, settings.fireworks_api_key]), text=True).returncode)

tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
root = Path(tmp.name)
listener = socket.socket()
listener.bind(("127.0.0.1", 0))
os.environ.update(XOD_PORT=str(listener.getsockname()[1]), XOD_DATA_DIR=str(root), HOME=str(root),
                  USERPROFILE=str(root), XOD_NO_UPDATE_CHECK="1", XOD_SPEECH="off",
                  PYTHON_KEYRING_BACKEND="keyring.backends.null.Keyring")
if mode and not cloud:
    cpu = Path(mode).resolve(strict=True)
    assert "cpu" in cpu.name.lower()
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        url = f"http://127.0.0.1:{s.getsockname()[1]}"
    os.environ.update(UNDERKEEL_CPU="1", XOD_UNDERKEEL_PATH=str(cpu), XOD_UNDERKEEL_URL=url)

import uvicorn
from app import main
from app.config import settings
from app.services import storage, team, run_mode, llm, setup_wizard
from app.services.underkeel_engine import underkeel_engine as engine


async def run():
    folder = root / "Demo"
    folder.mkdir()
    key = "item_" + secrets.token_hex(4)
    (folder/"ingest.py").write_text("from billing import invoice\ninvoice({})\n")
    (folder/"billing.py").write_text(f"def invoice(record):\n    return record['{key}']\n")
    process = subprocess.run([sys.executable, "-B", "ingest.py"], cwd=folder, capture_output=True, text=True)
    assert process.returncode == 1 and key in process.stderr
    (folder/"crash.log").write_text(process.stderr,encoding="utf8")
    (folder/"east.md").write_text("Aster offers a warranty of 3 years.")
    (folder/"west.md").write_text("Cedar offers a warranty of 6 years.")
    storage.init_db()
    run_mode.desktop_state(True)
    storage.set_setting("setup_complete","1")
    team.save(enabled=True, same_model_workers=True, max_parallel=3)
    settings.fixed_inference = True
    if cloud:
        settings.llm_provider = "fireworks"
        settings.llm_model, settings.fireworks_api_key = json.loads(sys.stdin.read())
        settings.llm_base_url = "https://api.fireworks.ai/inference/v1"
    elif mode:
        selected = setup_wizard.choose("underkeel", "llama3.2:1b", url+"/v1", how="you")
        assert selected["success"]
    else:
        from unittest.mock import AsyncMock
        from app.services import capabilities
        capabilities._chat_model = AsyncMock(return_value={"model":"scripted","server":"test","tools":True})
    original = llm.llm_service.chat_completion
    reviews = []

    async def review(**kwargs):
        if kwargs.get("task") != "work_check":
            raise AssertionError("Unexpected inference task " + str(kwargs.get("task")))
        response = await original(**kwargs) if mode else {"content":"KeyError","_provider":"scripted"}
        print("Review", response["_provider"], response["content"][:60], flush=True)
        reviews.append(response["_provider"])
        return response

    llm.llm_service.chat_completion = review
    server = uvicorn.Server(uvicorn.Config(main.app, lifespan="off", timeout_graceful_shutdown=12, access_log=False, log_level="warning"))
    task = asyncio.create_task(server.serve(sockets=[listener]))
    try:
        while not server.started:
            if task.done():
                await task
                raise RuntimeError("Server exited during startup")
            await asyncio.sleep(.1)
        node = await asyncio.create_subprocess_exec("node", str(Path(__file__).with_name("desktop_chat.cjs")),
                                                    str(binary), str(shell), str(folder), key, stdin=subprocess.DEVNULL)
        code = await node.wait()
        assert code == 0, code
        assert reviews == ["fireworks" if cloud else "underkeel" if mode else "scripted"], reviews
    finally:
        server.should_exit = True
        print("Stopping test backend", flush=True)
        await asyncio.wait_for(task, timeout=20)
        print("Backend stopped", flush=True)
        if mode and not cloud and engine.ours_running():
            await engine.stop()

asyncio.run(run())
