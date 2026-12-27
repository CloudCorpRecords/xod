"""Cancel a real buffered XOD completion and verify the next call on the same CPU process."""
import asyncio
import os
from pathlib import Path
import socket
import sys
import tempfile

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
bundled = sys.argv[1] == "--bundled"
if bundled:
    os.environ.pop("XOD_UNDERKEEL_PATH", None)
    os.environ.pop("UNDERKEEL_CPU", None)
    os.environ["XOD_PACKAGED"] = "1"
else:
    binary = Path(sys.argv[1]).resolve(strict=True)
    assert "cpu" in binary.name.lower()
    os.environ.update(UNDERKEEL_CPU="1", XOD_UNDERKEEL_PATH=str(binary))
if not __debug__:
    raise SystemExit("Assertions must be enabled")
tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
with socket.socket() as listener:
    listener.bind(("127.0.0.1", 0))
    endpoint = f"http://127.0.0.1:{listener.getsockname()[1]}"
os.environ.update(XOD_UNDERKEEL_URL=endpoint,
                  XOD_DATA_DIR=tmp.name, XOD_SPEECH="off", XOD_NO_UPDATE_CHECK="1",
                  PYTHON_KEYRING_BACKEND="keyring.backends.null.Keyring")

from app.config import settings
from app.services import storage, run_mode, llm, setup_wizard
from app.services.underkeel_engine import underkeel_engine as engine


async def run():
    storage.init_db()
    run_mode.desktop_state(True)
    if bundled:
        from app.services import underkeel_engine as uk
        expected = Path(uk.__file__).resolve().parents[3] / "underkeel" / uk.BUNDLED_CPU
        assert uk.binary_path() == str(expected)
        assert uk.launch_options(str(expected))["env"]["UNDERKEEL_CPU"] == "1"
    settings.fixed_inference = True
    assert setup_wizard.choose("underkeel", "llama3.2:1b", endpoint + "/v1", how="you")["success"]
    assert llm.llm_service.get_endpoint_info()["base_url"] == endpoint + "/v1"

    async def generate(limit):
        reply = await llm.llm_service.chat_completion(
            messages=[{"role": "user", "content": "Count from 1 to 1000, writing every integer."}],
            temperature=0, max_tokens=limit, task="coordinator", think=False)
        assert reply["_provider"] == "underkeel" and reply["content"]
        return reply["content"]

    try:
        reference = await generate(3)
        if bundled:
            assert engine.proc and Path(engine.proc.args[0]) == expected
            print("PASS verified bundled CPU engine selected and launched without path override")
        async with httpx.AsyncClient(base_url=endpoint, trust_env=False) as client:
            async def status():
                return (await client.get("/api/status")).json()
            assert (await status())["execution_path"] == "cpu" and engine.ours_running()
            work = asyncio.create_task(generate(128))
            try:
                async with asyncio.timeout(30):
                    while not (await status())["busy"]:
                        assert not work.done()
                        await asyncio.sleep(.1)
                await asyncio.sleep(.35)
                assert not work.done()
            finally:
                work.cancel()
                result, = await asyncio.gather(work, return_exceptions=True)
            assert isinstance(result, asyncio.CancelledError)
            async with asyncio.timeout(45):
                while True:
                    logs = (await client.get("/api/logs")).json()["logs"]
                    stopped = [row for row in logs if row["status"] == 499]
                    if stopped:
                        break
                    await asyncio.sleep(.25)
            assert len(stopped) == 1 and 0 < stopped[0]["tokens"] < 128, stopped
            assert not (await status())["busy"]
            print("PASS XOD cancellation reached buffered CPU decode, tokens", stopped[0]["tokens"])
            assert await generate(3) == reference
            logs = (await client.get("/api/logs")).json()["logs"]
            codes = sorted(r["status"] for r in logs if r["path"] == "/v1/chat/completions")
            assert codes == [200, 200, 499], codes
            assert not (await status())["busy"]
            print("PASS next XOD answer matched baseline, no replay or restart", codes)
    finally:
        if engine.ours_running():
            await engine.stop()


asyncio.run(run())
