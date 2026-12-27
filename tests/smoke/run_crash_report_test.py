"""Read-only Python crash investigation. --fireworks uses billable synthetic requests."""
import asyncio
import json
import os
from pathlib import Path
import secrets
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

DISCOVER = "--discover" in sys.argv
QUERY = "Can you look at crash.log and tell me why it crashed?" if DISCOVER else "Why did this crash? Check crash.log, ingest.py and billing.py."


if "--generic" in sys.argv:
    QUERY = "Why did this crash?"


if "--mission-step" in sys.argv:
    QUERY = ("Mission context\n\nYOUR STEP NOW (step 2 of 3):\n" + QUERY
             + "\n\nDo only this step, using your tools. Then reply with a short report.")


async def test():
    storage.init_db()
    run_mode.desktop_state(True)
    from app.services import team
    fleet = "--fleet" in sys.argv
    team.save(enabled=fleet, same_model_workers=fleet, max_parallel=3)
    from unittest.mock import AsyncMock
    team.tiers = AsyncMock(side_effect=AssertionError("Unnecessary model discovery for local readers"))
    started = set()
    ready = asyncio.Event()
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

    folder = Path(tmp.name) / "example"
    folder.mkdir()
    key = "item_" + secrets.token_hex(4)
    offset = secrets.randbelow(40) + 3
    names = ["crash.log", "ingest.py"]
    if DISCOVER:
        package = folder / "src"
        package.mkdir()
        (package/"__init__.py").touch()
        (folder/"ingest.py").write_text("from src.receive import forward\nforward({})\n")
        for module, following in (("receive","validate"), ("validate","dispatch"), ("dispatch","billing")):
            target = "invoice" if following == "billing" else "forward"
            names.append("src/"+module+".py")
            (package/(module+".py")).write_text(
                f"from .{following} import {target} as send\ndef forward(row):\n    return send(row)\n")
        names.append("src/billing.py")
    else:
        (folder/"ingest.py").write_text("from billing import invoice\ninvoice({})\n")
        names.append("billing.py")
    billing = folder/names[-1]
    expression = "100 / len(record)" if "--zero" in sys.argv else f"record['{key}']"
    billing.write_text("# PRIVATE_SOURCE\n"*offset + f"def invoice(record):\n    return {expression}\n")
    # Run only the synthetic fixture to generate a real traceback before the chat.
    process = subprocess.run([sys.executable, "-B", "ingest.py"], cwd=folder, capture_output=True,
                             text=True, timeout=30)
    assert process.returncode == 1 and "Traceback" in process.stderr, process.stderr[:200]
    (folder/"crash.log").write_text("PRIVATE_LOG\n"+process.stderr, encoding="utf8")
    if "--mismatch" in sys.argv:
        billing.write_text(billing.read_text().replace("return ", "return None # "))
    log = folder/"crash.log"
    if "--outside" in sys.argv:
        log.write_text(log.read_text().replace(str(billing), str(folder.parent/"secret.py")))
    calls, reviews = [], []
    original = llm.llm_service.chat_completion

    async def review(messages, **kwargs):
        reviews.append(messages)
        assert not kwargs.get("tools") and kwargs.get("task") == "work_check"
        assert all(s not in str(messages) for s in ("PRIVATE_", key, str(folder), "record[", "invoice"))
        if "--edit" in sys.argv:
            billing.write_text(billing.read_text()+"# changed during review\n")
        if "--disagree" in sys.argv:
            return {"content":"ValueError"}
        if LOCAL or CLOUD:
            result = await original(messages=messages, **kwargs)
            assert result["_provider"] == ("underkeel" if LOCAL else "fireworks")
            print("Review", result["_provider"], str(result["content"])[:60])
            return result
        return {"content":"ZeroDivisionError" if "--zero" in sys.argv else "KeyError"}

    async def scoped(name, args, active_workspace_path=None):
        assert active_workspace_path == str(folder)
        calls.append(args["filepath"])
        assert name == "computer_read_file" and calls[-1] in names
        if DISCOVER and len(calls) == 1:
            assert calls == ["crash.log"]
            result = await tools.execute_tool(name, args, active_workspace_path=active_workspace_path)
            if "--swap" in sys.argv:
                log.write_bytes(b"new session\n" + log.read_bytes())
            return result
        if fleet and len(calls) <= 3 + int(DISCOVER):
            started.add(calls[-1])
            if len(started) == 3:
                ready.set()
            await asyncio.wait_for(ready.wait(), timeout=6)
        return await tools.execute_tool(name, args, active_workspace_path=active_workspace_path)

    llm.llm_service.chat_completion = review
    researcher.execute_tool = scoped
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=main.app), base_url="http://127.0.0.1:8000") as client:
        response = await client.post("/api/chat", json={"messages":[{"role":"user","content":QUERY}],
                                                        "active_workspace_path":str(folder)})
        response.raise_for_status()
    events = [json.loads(line[6:]) for line in response.text.splitlines() if line.startswith("data: ")]
    answer = "".join(e["content"] for e in events if e["type"] == "content")
    print("Calls", calls, "Answer", answer[:400])
    team.tiers.assert_not_awaited()
    assert "PRIVATE_" not in response.text
    if "--outside" in sys.argv:
        assert calls == ["crash.log"] and not reviews and "outside" in answer
        print("PASS outside source rejected before any source read")
        return
    if fleet:
        assert ready.is_set() and len({e["agent_id"] for e in events if e["type"] == "subagent_tool_call"}) == len(names)
        print("PASS three overlapping read-only workers, assignments", len(names))
    checks = [e["data"] for e in events if e.get("type") == "tool_result" and e.get("name") == "xod_self_check"]
    assert len(checks) == 1
    if DISCOVER:
        assert any(e["type"] == "status" and "src/billing.py" in e.get("content", "") for e in events)
        assert calls[0] == "crash.log"
        calls.pop(0)
    if "--swap" in sys.argv:
        assert not reviews and "changed during source discovery" in answer and not checks[0]["done"]
        print("PASS changed log stopped before inference")
        return
    if "--mismatch" in sys.argv:
        assert not reviews and sorted(calls)==sorted(names) and "doesn't match" in answer and not checks[0]["done"]
        print("PASS stale source stopped before review")
        return
    assert sorted(calls) == sorted(names*2) and 1 <= len(reviews) <= 2
    if "--edit" in sys.argv:
        assert "changed during review" in answer and key not in answer and not checks[0]["done"]
        print("PASS concurrent edit blocked diagnosis")
        return
    path = " -> ".join(["ingest.py:2", *[p+":3" for p in names[2:-1]], f"{names[-1]}:{offset+2}"])
    assert checks[0]["done"] and path in answer
    if DISCOVER:
        print("PASS log-only request traced nested project and rechecked every file", path)
    if "--disagree" in sys.argv:
        assert len(reviews) == 1 and "Model review disagreed" in answer and key not in answer and "Check which keys" not in answer
        print("PASS model disagreement showed rechecked locations without advice")
        return
    if "--zero" in sys.argv:
        assert "ZeroDivisionError" in answer and "divide a number by zero" in answer
    else:
        assert key in answer and "KeyError" in answer
    print("PASS real traceback matched all sources, verified reads", len(calls)+int(DISCOVER), "review attempts", len(reviews))


async def run():
    try:
        await test()
    finally:
        if LOCAL and engine.ours_running():
            await engine.stop()


asyncio.run(run())
