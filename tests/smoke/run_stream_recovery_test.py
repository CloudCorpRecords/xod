"""Drop a real provider stream after a worker reads its file. --fireworks bills inference.
Add --join to inject a 503 during verification of a three-source chat lookup.
Use --value 840,902,009 with --join to repeat specific synthetic identifiers.
Add --large to --join for 700 rows per file and one transient read failure.
Add --clarify to --large --join to answer a follow-up after changing a file.
With --underkeel --join --large add --outage to simulate three cloud failures
then verify on a real local server. No external inference request is made in this mode.
Add --solo to this scenario to disable Team and use sequential reads.
"""
import asyncio
import json
import logging
import os
from pathlib import Path
import secrets
import socket
import subprocess
import sys
import tempfile
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
logging.disable(logging.CRITICAL)
local = "--underkeel" in sys.argv
if local == ("--fireworks" in sys.argv):
    raise SystemExit("Choose --fireworks or --underkeel PATH")
if "--mid-task" in sys.argv and "--outage" not in sys.argv:
    raise SystemExit("Use --mid-task with --outage")
if "--outage" in sys.argv and not local:
    raise SystemExit("Outage tests require --underkeel")
if not local and "--child" not in sys.argv:
    from app.config import settings
    assert settings.llm_provider == "fireworks" and settings.fireworks_api_key and not settings.inference_paused
    raise SystemExit(subprocess.run([sys.executable, "-X", "utf8", __file__, "--fireworks", "--child",
                                     *(["--join"] if "--join" in sys.argv else []),
                                     *(["--large"] if "--large" in sys.argv else []),
                                     *(["--clarify"] if "--clarify" in sys.argv else []),
                                     *(["--solo"] if "--solo" in sys.argv else []),
                                     *(["--value", sys.argv[sys.argv.index("--value")+1]] if "--value" in sys.argv else [])],
                     input=json.dumps([settings.llm_model, settings.fireworks_api_key]), text=True, timeout=360).returncode)

tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
root = Path(tmp.name)
os.environ.update(XOD_DATA_DIR=tmp.name, XOD_SPEECH="off", XOD_NO_UPDATE_CHECK="1",
                  PYTHON_KEYRING_BACKEND="keyring.backends.null.Keyring")
if local:
    binary = Path(sys.argv[sys.argv.index("--underkeel")+1]).resolve(strict=True)
    if "cpu" not in binary.name.lower():
        raise SystemExit("Use the CPU-only binary")
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        base = f"http://127.0.0.1:{sock.getsockname()[1]}"
    os.environ.update(UNDERKEEL_CPU="1", XOD_UNDERKEEL_PATH=str(binary), XOD_UNDERKEEL_URL=base)

from app.config import settings
from app.services import llm, storage, setup_wizard, team, run_mode
from app.services.system_control import system_control_service
from app.services.underkeel_engine import underkeel_engine as engine

storage.init_db()
settings.fixed_inference = True
provider = "underkeel" if local else "fireworks"
if local:
    assert setup_wizard.choose(provider, "llama3.2:1b", base + "/v1", how="you")["success"]
else:
    settings.llm_provider = provider
    settings.llm_model, settings.fireworks_api_key = json.loads(sys.stdin.read())
    settings.llm_base_url = "https://api.fireworks.ai/inference/v1"
run_mode.desktop_state(True)
outage = "--outage" in sys.argv
if outage and not (local and "--join" in sys.argv and "--large" in sys.argv):
    raise SystemExit("Use --underkeel PATH --large --join for outage tests")
solo = "--solo" in sys.argv
if solo and not ("--join" in sys.argv and "--large" in sys.argv):
    raise SystemExit("--solo requires --large --join")
team.save(enabled=not solo, same_model_workers=True, max_parallel=2)


async def exercise():
    targets = {n+".txt":str(100000 + secrets.randbelow(900000)) for n in ("north", "south")}
    for name, value in targets.items():
        (root / name).write_text("Shipment number " + value)
    reads, requests = [], []
    lines = llm._lines

    async def interrupt(response, info):
        assert info["provider"] == provider
        payload = json.loads(response.request.content)
        prompt = str(payload["messages"])
        name, = [n for n in targets if n in prompt]
        assert name in reads and targets[name] in prompt
        requests.append((name, payload))
        drop = len(requests) == 1
        print(provider, name, "inject EOF" if drop else "normal", flush=True)
        async for line in lines(response, info):
            if drop and line.startswith("data:"):
                return
            yield line

    async def execute(name, args):
        filename = args.get("filepath")
        assert name == "computer_read_file" and filename in targets
        reads.append(filename)
        return system_control_service.read_file(str(root / filename))

    jobs = [dict(task=f"Read {name}. What is the shipment number? Reply with just the number.") for name in targets]
    results = []
    with patch.object(llm, "_lines", interrupt):
        async for event in team.delegate_many(jobs, execute):
            if event["type"] == "_results":
                results = event["results"]
    assert len(results) == 2
    for result, (name, value) in zip(results, targets.items()):
        print(name, result["success"], result["summary"][:100], flush=True)
        assert result["success"] and result["summary"].strip() == value
        assert any(x["tool"] == "computer_read_file" and x["ok"] and x["args"]["filepath"] == name
                   for x in result["evidence"])
    assert sorted(reads) == sorted(targets)
    assert len(requests) == 3 and requests.count(requests[0]) == 2
    print("PASS two verified answers, one interrupted inference, two reads, no repeated tools")


async def cross_file(expected=None):
    from app import main as server
    from app.agent import researcher, tools, worker
    import httpx
    if expected is None:
        expected = str(501 + secrets.randbelow(490))
    assert expected.isascii() and expected.isdigit() and 1 <= len(expected) <= 8
    workspace = Path(tempfile.mkdtemp(dir=root))
    values = {"tickets.csv": "id,team\n14,Blue\n15,Red",
              "leads.csv": "team,lead\nRed,Bob\nBlue,Ana",
              "contact.csv": "lead,ext\nBob,237\nAna," + expected}
    large = "--large" in sys.argv
    if large:
        values = {
            "tickets.csv": "id,team,notes\n" + "".join(f"{i},T{i},PRIVATE{i}\n" for i in range(700)),
            "leads.tsv": "team\tlead\n" + "".join(f"T{i}\tL{i}\n" for i in reversed(range(700))),
            "contact.csv": "lead,ext\n" + "".join(
                f"L{i},{expected if i == 317 else 'DECOY'}\n" for i in range(700))}
    clarify = "--clarify" in sys.argv
    if clarify:
        assert large
    for name, value in values.items():
        (workspace / name).write_text(value)
    if clarify:
        target = workspace / "contact.csv"
        target.write_text(values["contact.csv"].replace(f"L317,{expected}", "L317,STALE"))
    reads = []
    locked = []
    checks = []
    original = httpx.AsyncClient.send

    async def send(client, request, **kwargs):
        if request.url.path.endswith("/chat/completions"):
            payload = json.loads(request.content)
            if outage and request.url.host == "api.fireworks.ai":
                assert len(checks) < 3 and sorted(reads) == sorted(values)
                assert all(x not in str(payload["messages"]) for x in ("PRIVATE", "DECOY", "T318", "STALE"))
                checks.append(payload)
                print("Injected HTTP 503", len(checks), flush=True)
                return httpx.Response(503, headers={"Retry-After":"0.25"}, request=request)
            assert str(request.url).startswith((base + "/v1/") if local else "https://api.fireworks.ai/inference/v1/")
            if outage:
                assert len(checks) == 3 and request.headers["Authorization"] == "Bearer underkeel"
                assert not payload.get("tools") and payload["model"] == "llama3.2:1b"
            assert sorted(reads) == sorted(values)
            assert expected in str(payload["messages"])
            if large:
                assert all(x not in str(payload["messages"]) for x in ("PRIVATE", "DECOY", "T318", "STALE"))
                assert len(str(payload["messages"])) < 1200
            checks.append(payload)
            if len(checks) == 1:
                print("Injected HTTP 503 after reads", reads, flush=True)
                return httpx.Response(503, headers={"Retry-After":"1"}, request=request)
        if outage and request.url.host not in ("127.0.0.1", "localhost", "::1", "test"):
            raise AssertionError("Unexpected external request during an outage test")
        return await original(client, request, **kwargs)

    async def scoped(name, arguments, active_workspace_path=None):
        assert name == "computer_read_file" and arguments["filepath"] in values
        assert str(workspace) == active_workspace_path
        if large and arguments["filepath"] == "leads.tsv" and not locked:
            locked.append(True)
            return {"success": False, "error": "temporary lock", "transient_read": True}
        reads.append(arguments["filepath"])
        return await tools.execute_tool(name, arguments, active_workspace_path=active_workspace_path)
    query = ("Have three workers read tickets.csv, leads.csv and contact.csv in parallel. "
             "Give only the extension for ticket 14. Read only.")
    if large:
        query = "What's the extension for ticket 317? Use tickets.csv, leads.tsv and contact.csv."
    with patch.object(researcher, "execute_tool", scoped), patch.object(httpx.AsyncClient, "send", send):
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=server.app), base_url="http://127.0.0.1:8000") as client:
            body = {"messages": [{"role": "user", "content": query}], "active_workspace_path": str(workspace)}
            if clarify:
                body["messages"][0]["content"] = query.replace("ticket 317", "this ticket")
                first = await client.post("/api/chat", json=body)
                first.raise_for_status()
                turns = [json.loads(s[6:]) for s in first.text.splitlines() if s.startswith("data: ")]
                sid, = [e["session_id"] for e in turns if e["type"] == "session_info"]
                assert "Which ticket" in first.text and "STALE" not in first.text
                assert not checks and sorted(reads) == sorted(values)
                print("PASS asked for ticket without inference", flush=True)
                reads.clear()
                locked.clear()
                target.write_text(values["contact.csv"])
                # A new request with no client transcript, as after a reload.
                body.update(session_id=sid, messages=[{"role":"user","content":"317"}])
            response = await client.post("/api/chat", json=body)
            response.raise_for_status()
    events = [json.loads(s[6:]) for s in response.text.splitlines() if s.startswith("data: ")]
    answer = "".join(e["content"] for e in events if e["type"] == "content")
    print(provider,"reads",reads,"verification attempts", len(checks), "answer", answer.split(worker.MARK)[0].strip(),"expected",expected)
    assert len(checks) >= 2 and not checks[0].get("stream") and checks[0] == checks[1]
    assert sorted(reads) == sorted(values)
    assert answer.split(worker.MARK)[0].strip() == expected
    assert any(e.get("name") == "xod_self_check" and e["type"] == "tool_result" and e["data"]["done"] for e in events)
    if large:
        assert locked == [True] and "PRIVATE" not in response.text and "DECOY" not in response.text
        event_type = "tool_call" if solo else "subagent_tool_call"
        assert sum(e["type"] == event_type and e["name"] == "computer_read_file" for e in events) == 4
        assert any(e["type"] == "swarm_plan" for e in events) == (not solo)
        print("700 rows each, 1 lock retry, no unrelated values in stream or prompts")
    if outage:
        verdicts = [e["data"] for e in events if e.get("name") == "xod_self_check" and e["type"] == "tool_result"]
        assert len(checks) == 4 and len(verdicts) == 1 and verdicts[0]["done"]
        assert verdicts[0]["verification_backup"] == {"provider":"underkeel", "model":"llama3.2:1b"}
        assert engine.ours_running() and (await engine.probe())["execution_path"] == "cpu"
        assert settings.llm_provider == "fireworks" and "Local verification attempted" in response.text
        print("PASS cloud outage recovered on Underkeel CPU, no extra file reads")
    if clarify:
        assert "STALE" not in response.text
        print("PASS resumed by short reply after edit, fresh reads only")
    print("PASS cross-file chat with verified answer")


async def mid_task():
    """A completed file read, then a cloud outage and real local decision."""
    import httpx
    from unittest.mock import AsyncMock
    from app.agent import worker
    from app.services import inference_control as control
    assert (await control.change("verification_backup", "continue_underkeel"))["success"]
    goal = "Read shipment.txt and tell me the shipment number. Reply with only the number."
    value = str(100000 + secrets.randbelow(900000))
    (root / "shipment.txt").write_text("Shipment number " + value)
    ready = dict(os="fixture", shell="fixture", home=str(root), languages=[], online=False,
                 free_gb=100, admin=False, notes=[], blockers=[])
    ready["package managers"] = []
    reads, requests = [], []
    original = httpx.AsyncClient.send

    async def execute(name, args):
        assert name == "computer_read_file" and args["filepath"] == "shipment.txt"
        reads.append(name)
        return system_control_service.read_file(str(root / "shipment.txt"))

    async def send(client, request, **kw):
        if request.url.host == "api.fireworks.ai":
            assert request.url.path.endswith("/chat/completions")
            requests.append("cloud")
            if len(requests) > 1:
                assert len(reads) == 1 and len(requests) <= 4
                return httpx.Response(503, headers={"Retry-After":"0.25"}, request=request)
            fn = dict(name="computer_read_file", arguments=json.dumps({"filepath":"shipment.txt"}))
            delta = {"tool_calls":[dict(index=0, id="initial", function=fn)]}
            frame = json.dumps({"choices":[dict(delta=delta, finish_reason="tool_calls")]})
            return httpx.Response(200, request=request, text="data: "+frame+"\n\ndata: [DONE]\n\n")
        assert request.url.host in ("localhost", "127.0.0.1", "::1")
        if request.url.path.endswith("/chat/completions"):
            payload = json.loads(request.content)
            assert str(request.url).startswith(base+"/v1/") and value in str(payload["messages"])
            assert request.headers["Authorization"] == "Bearer underkeel"
            if payload.get("stream"):
                assert not payload.get("tools") and len(str(payload["messages"])) < 1000
            requests.append("decision" if payload.get("stream") else "check")
            print(requests[-1], "prompt chars", len(str(payload["messages"])), flush=True)
        return await original(client, request, **kw)

    events = []
    with patch.object(worker, "readiness", AsyncMock(return_value=ready)), patch.object(httpx.AsyncClient, "send", send):
        async for event in worker.stream(goal, [], {"goal":goal, "local_file_worker":True}, execute):
            events.append(event)
            if event["type"] in ("status", "content", "error"):
                print(event.get("content","")[:160], flush=True)
            if event.get("name") == "xod_self_check":
                print(event.get("summary"), flush=True)
    assert any("Continuing locally" in e.get("content","") for e in events)
    assert requests == ["cloud"]*4 + ["decision", "check"], requests
    assert reads == ["computer_read_file"] and settings.llm_provider == "fireworks"
    assert any(e.get("name") == "xod_self_check" and e.get("data",{}).get("done") for e in events)
    assert any(value in e.get("content","") for e in events if e["type"] == "content")
    assert engine.ours_running() and (await engine.probe())["execution_path"] == "cpu"
    print("PASS real CPU worker continued after cloud outage, one file read, local decision and verification")


async def main():
    try:
        if outage:
            from app.services import inference_control as control, inference_policy
            storage.set_setting("inference_last_underkeel", json.dumps(control._snapshot()))
            settings.llm_provider = "fireworks"
            settings.llm_model = "test-primary"
            settings.llm_base_url = "https://api.fireworks.ai/inference/v1"
            settings.fireworks_api_key = "synthetic-test-key"
            assert (await control.change("flexible"))["success"] and inference_policy.allowed()
            result = await control.change("verification_backup", "underkeel")
            assert result["success"], result
            assert not engine.ours_running()
        elif local:
            await engine.ensure_running("llama3.2:1b")
            assert engine.ours_running() and (await engine.probe())["execution_path"] == "cpu"
        if "--mid-task" in sys.argv:
            await asyncio.wait_for(mid_task(), 480)
        elif "--join" in sys.argv:
            values = sys.argv[sys.argv.index("--value")+1].split(",") if "--value" in sys.argv else [None]
            for value in values:
                await asyncio.wait_for(cross_file(value), 480)
        else:
            await asyncio.wait_for(exercise(), 480)
        if local:
            assert engine.restarts == 0
    finally:
        if local and engine.ours_running():
            await engine.stop()


if __name__ == "__main__":
    asyncio.run(main())
