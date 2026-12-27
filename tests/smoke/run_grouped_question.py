"""Exercise Xod chat on grouped questions over synthetic exports. Default uses a scripted reviewer."""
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

QUERY = "Across these exports, which warehouse lost the most time to delays?"
if "--other" in sys.argv:
    QUERY = "Which warehouse moved the fewest parcels in these files?"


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

    if "--limits" in sys.argv:
        from app.services import long_execution, run_checkpoint
        info = llm.llm_service.get_endpoint_info()
        long_execution.save(dict(enabled=True, provider=info["provider"], model=info["model"],
                                 context_tokens=16384, output_tokens=2048, safety_tokens=2048,
                                 max_requests=6))
    folder = Path(tmp.name) / "example"
    folder.mkdir()
    tables = ["north.csv", "south.tsv", "west.csv"]
    if "--six" in sys.argv:
        tables += ["east.csv", "central.csv", "islands.csv"]
    base = 100 + secrets.randbelow(500)
    for i, name in enumerate(tables):
        rows = ["warehouse,parcels,delay_hours,note"]
        rows.extend([f"Cedar,{j+100},{base}.25,PRIVATE" for j in range(400)])
        rows.extend([f"Ash,2,{base}.75,PRIVATE" for j in range(400)])
        rows.append(f"Pine,1,{base+1200},PRIVATE")
        if i == 1:
            rows = [",".join(reversed(row.split(","))) for row in rows]
        data = "\n".join(rows)
        if name.endswith(".tsv"):
            data = data.replace(",", "\t")
        (folder / name).write_text(data, encoding="utf8")
    calls, reviews = [], []
    original = llm.llm_service.chat_completion

    async def review(messages, **kwargs):
        assert all(word not in str(messages) for word in ["PRIVATE", "Cedar", "Ash", "Pine"])
        assert kwargs["task"] == "work_check"
        reviews.append(True)
        if "--change" in sys.argv and len(reviews) == 2:
            (folder / tables[1]).write_text("changed")
        if LOCAL or CLOUD:
            try:
                result = await original(messages=messages, **kwargs)
            except Exception as exc:
                print("Request stopped", type(exc).__name__)
                raise
            assert result["_provider"] == ("underkeel" if LOCAL else "fireworks")
            print("Decision", result["_provider"], str(result["content"])[:60])
            return result
        if len(reviews) == 1:
            return {"content": "99" if "--bad" in sys.argv else ("2" if "--other" in sys.argv or "--wrong" in sys.argv else "1")}
        return {"content": "YES"}

    async def scoped(name, args, active_workspace_path=None):
        assert active_workspace_path == str(folder)
        path = args["filepath"]
        assert name == "computer_read_file" and path in tables
        calls.append(path)
        if fleet and path not in started:
            started.add(path)
            if len(started) == min(3, len(tables)):
                ready.set()
            await asyncio.wait_for(ready.wait(), timeout=6)
        return await tools.execute_tool(name, args, active_workspace_path=active_workspace_path)

    llm.llm_service.chat_completion = review
    researcher.execute_tool = scoped
    if "--queue" in sys.argv:
        from app.services import task_queue as tq, orchestrator
        tq.notify = tq._phone = lambda *args: None
        orchestrator._search_memory_first = AsyncMock(return_value={})
        seed = Path(__file__).resolve().parents[1] / "task_inbox" / "seed_workspace_task.py"
        subprocess.run([sys.executable, "-B", "-X", "utf8", str(seed), str(folder), QUERY],
                       check=True, timeout=90)
        queue = tq.task_queue
        tid = queue.list()[0]["id"]
        await asyncio.wait_for(orchestrator.run_stepwise(queue, tid), timeout=240)
        task = queue.get(tid)
        print("Restarted", task["status"], str(task.get("result"))[:360])
        assert task["status"] == "done", str(task.get("result"))[:360]
        answer = task["result"]
        assert "PRIVATE" not in answer
    else:
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=main.app), base_url="http://127.0.0.1:8000") as client:
            response = await client.post("/api/chat", json={"messages":[{"role":"user","content":QUERY}],
                                                            "active_workspace_path":str(folder)})
            response.raise_for_status()
        events = [json.loads(line[6:]) for line in response.text.splitlines() if line.startswith("data: ")]
        answer = "".join(e["content"] for e in events if e["type"] == "content")
    team.tiers.assert_not_awaited()
    print("Calls", calls, "Answer", answer[:360])
    if "--queue" not in sys.argv:
        assert "PRIVATE" not in response.text
    if fleet:
        assert ready.is_set()
    if "--wrong" in sys.argv:
        assert "conflicts with the question" in answer and "Ash" not in answer and len(reviews) == 1
        print("PASS plausible wrong metric rejected")
        return
    if "--bad" in sys.argv or "--change" in sys.argv:
        assert "Ash" not in answer and ("changed during review" if "--change" in sys.argv else "specify the group") in answer
        print("PASS unverified answer withheld")
        return
    if "--limits" in sys.argv:
        record = run_checkpoint.recent()[0]
        print("Run limits", record["status"], record["requests"], record["compactions"], record.get("reason"))
        assert record["status"] == "completed" and 2 <= record["requests"] <= 6
    assert len(reviews) == 2 and sorted(calls) == sorted(tables*2)
    assert f"{len(tables)*801} rows" in answer
    if "--other" in sys.argv:
        assert "Lowest total parcels by warehouse" in answer and answer.index(f"Pine — {len(tables)}") < answer.index(f"Ash — {len(tables)*800}")
    else:
        assert "Highest total delay_hours by warehouse" in answer and answer.index(f"Ash — {len(tables)*(base*400+300)}.00") < answer.index("Cedar")
    print(f"PASS model-selected calculation, {len(tables)*801} rows, {len(tables)} rechecked tables, no writes")


async def run():
    try:
        await test()
    finally:
        if LOCAL and engine.ours_running():
            await engine.stop()


asyncio.run(run())
