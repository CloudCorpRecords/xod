"""Measure one draft decision and review in a fresh, isolated CPU-only Xod session."""
import asyncio
import ctypes
import inspect
import json
import os
from pathlib import Path
import socket
import sys
import tempfile
import time

sys.path.insert(0, os.getenv("XOD_BENCH_BACKEND") or str(Path(__file__).resolve().parents[2]))
binary = Path(sys.argv[1]).resolve(strict=True)
if "cpu" not in binary.name.lower():
    raise SystemExit("Pass a CPU-only Underkeel binary")
tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
with socket.socket() as sock:
    sock.bind(("127.0.0.1", 0))
    base = f"http://127.0.0.1:{sock.getsockname()[1]}"
os.environ.update(XOD_DATA_DIR=tmp.name, UNDERKEEL_CPU="1", XOD_UNDERKEEL_PATH=str(binary),
                  XOD_UNDERKEEL_URL=base, XOD_SPEECH="off", XOD_NO_UPDATE_CHECK="1",
                  PYTHON_KEYRING_BACKEND="keyring.backends.null.Keyring")

from app.services import storage, setup_wizard, browser_choices as choices
from app.services.llm import llm_service
from app.services.underkeel_engine import underkeel_engine as engine
from app.config import settings


def power():
    if os.name == "nt":
        status = (ctypes.c_ubyte * 12)()
        assert ctypes.windll.kernel32.GetSystemPowerStatus(status) and status[0] == 1, "Run on AC power"


async def main():
    power()
    storage.init_db()
    settings.fixed_inference = True
    assert setup_wizard.choose("underkeel", "llama3.2:1b", base + "/v1", how="you")["success"]
    assert llm_service.get_endpoint_info()["base_url"] == base + "/v1"
    goal = ("I'm signed in as pat@example.test. Find that survey in my email. I can't remember the sender, "
            "only something about the night bus. Open its link and fill in the reference code from the email. "
            "Calculate and fill in the net total from the displayed amounts. Leave it as a draft. Don't submit.")
    selected = ("The user selected inbox result 2. Xod verified and opened that message. "
                "No submission was authorized.\n")
    url = "https://example.test/survey"
    fields = [dict(index=1, tag="input", label="Reference code", value="R9226"),
              dict(index=2, tag="input", label="Net total", value="")]
    steps = [dict(action="click", status="success")] * 2 + [
        dict(action="type", status="success", target=1, url=url, verified="read-back",
             landing='field read back: "Reference code" now = "R9226"')]
    stats = []

    async def timed(**kwargs):
        power()
        started = time.perf_counter()
        reply = await llm_service.chat_completion(**kwargs)
        seconds = time.perf_counter() - started
        status = await engine.probe()
        assert reply["_provider"] == "underkeel" and engine.ours_running() and not engine.restarts
        assert status["execution_path"] == "cpu"
        stats.append(dict(task=kwargs["task"], seconds=round(seconds, 3), prefix_hits=status["prefix_hits"],
                          prefill_ms=round(status["last_prefill_ms"], 2), reply=reply["content"]))
        power()
        return reply

    try:
        # Keep startup outside the paired measurements. Both arms use the same warmup.
        await timed(messages=[{"role":"user","content":"Reply YES."}], task="browser_step",
                    temperature=0, think=False, max_tokens=4)
        prompt, options = choices.menu(goal, fields, ["Reference code is R9226."], steps, draft_total="613.75")
        answer = await timed(messages=[{"role":"user","content":selected + prompt}], task="browser_step",
                             temperature=0, think=False, max_tokens=2)
        choice = choices.decode(answer["content"], options)
        assert choice == dict(action="type", index=2, text="613.75"), stats
        fields[1]["value"] = choice["text"]
        steps.append(dict(action="type", status="success", target=2, url=url, verified="read-back",
                          landing='field read back: "Net total" now = "613.75"'))
        kwargs = {}
        if "selection_note" in inspect.signature(choices.review_draft).parameters:
            kwargs.update(selection_note=selected, harvested=["Reference code is R9226."], draft_total="613.75")
        result = await choices.review_draft(goal, steps, fields, url, timed, **kwargs)
        assert result == {"Reference code":"R9226","Net total":"613.75"}, stats
        print("PASS", json.dumps(stats))
    finally:
        if engine.ours_running():
            await engine.stop()


asyncio.run(main())
