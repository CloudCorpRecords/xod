"""Exercise Xod chat on synthetic ledgers. Default uses a scripted reviewer."""
import asyncio
import csv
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

QUERY = ("Reconcile orders.csv and payments.tsv by order_id. Sum amount for each ID "
         "and save the differences to gaps.csv. Tell me how many.")


async def test():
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

    folder = Path(tmp.name) / "example"
    folder.mkdir()
    orders, payments, output = [folder/name for name in ("orders.csv", "payments.tsv", "gaps.csv")]
    base = secrets.randbelow(800) + 100
    orders.write_text("order_id,amount,note\n" + "".join(
        f"{i:05},{base}.30,PRIVATE_DECOY\n" for i in range(1, 801)) + "ZERO,0.00,PRIVATE_DECOY\n", encoding="utf8")
    payments.write_text("amount\torder_id\n" + "".join(
        f"{base}.50\t{i:05}\n-0.20\t{i:05}\n" for i in range(800, 1, -1)) +
        "0.01\t00799\n2.50\tEXTRA\n", encoding="utf8")
    if "--existing" in sys.argv:
        output.write_text("keep this")
    calls, reviews = [], []
    original = llm.llm_service.chat_completion

    async def review(messages, **kwargs):
        assert "PRIVATE_DECOY" not in str(messages) and "00799" not in str(messages)
        if kwargs.get("task") != "work_check":
            raise AssertionError(kwargs.get("task"))
        reviews.append(True)
        if "--change" in sys.argv:
            payments.write_text("amount\torder_id\n0\tNEW\n")
        if LOCAL or CLOUD:
            result = await original(messages=messages, **kwargs)
            assert result["_provider"] == ("underkeel" if LOCAL else "fireworks")
            print("Review", result["_provider"], str(result["content"])[:60])
            return result
        return {"content": "YES"}

    async def scoped(name, args, active_workspace_path=None):
        assert active_workspace_path == str(folder)
        path = args["filepath"]
        assert path in (orders.name, payments.name, output.name)
        assert name in ("computer_read_file", "computer_write_file")
        if name == "computer_write_file":
            assert path == output.name and args["create_only"]
        if path == output.name and name == "computer_read_file" and "--edit" in sys.argv:
            output.write_text("newer data")
        calls.append((name, path))
        return await tools.execute_tool(name, args, active_workspace_path=active_workspace_path)

    llm.llm_service.chat_completion = review
    researcher.execute_tool = scoped
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=main.app), base_url="http://127.0.0.1:8000") as client:
        response = await client.post("/api/chat", json={"messages":[{"role":"user","content":QUERY}],
                                                        "active_workspace_path":str(folder)})
        response.raise_for_status()
    events = [json.loads(line[6:]) for line in response.text.splitlines() if line.startswith("data: ")]
    answer = "".join(e["content"] for e in events if e["type"] == "content")
    print("Calls", calls, "Answer", answer[:440])
    assert "PRIVATE_DECOY" not in response.text and len(reviews) == 1
    checks = [e["data"] for e in events if e.get("type") == "tool_result" and e.get("name") == "xod_self_check"]
    assert len(checks) == 1
    if "--change" in sys.argv:
        assert not output.exists() and len(calls) == 4 and not checks[0]["done"]
        print("PASS changed source stopped before report creation")
        return
    if "--existing" in sys.argv:
        assert not checks[0]["done"] and output.read_text() == "keep this"
        print("PASS existing file preserved")
        return
    assert [p for _, p in calls] == [orders.name, payments.name]*2 + [output.name]*2
    if "--edit" in sys.argv:
        assert not checks[0]["done"] and output.read_text() == "newer data"
        print("PASS concurrent edit preserved")
        return
    assert checks[0]["done"] and "4 discrepancies" in answer
    with output.open(encoding="utf8", newline="") as handle:
        assert list(csv.reader(handle)) == [
            ["id", "orders.csv", "payments.tsv", "difference", "status"],
            ["00001", f"{base}.30", "", f"{base}.30", "left_only"],
            ["00799", f"{base}.30", f"{base}.31", "-0.01", "changed"],
            ["EXTRA", "", "2.50", "-2.50", "right_only"],
            ["ZERO", "0.00", "", "0.00", "left_only"]]
    print("PASS 801 orders and 1600 payments, four exact differences, one write and verified readback")


async def run():
    try:
        await test()
    finally:
        if LOCAL and engine.ours_running():
            await engine.stop()


asyncio.run(run())
