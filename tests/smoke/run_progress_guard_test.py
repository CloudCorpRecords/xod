"""Inject repeated read proposals. Live modes use actual synthesis and verification."""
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

async def test():
    storage.init_db()
    run_mode.desktop_state(True)
    from app.services import team
    fleet = "--fleet" in sys.argv
    team.save(enabled=fleet, same_model_workers=fleet, max_parallel=3)
    from unittest.mock import AsyncMock
    team.tiers = AsyncMock(side_effect=AssertionError("Unnecessary model discovery for local readers"))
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
    from app.agent import worker
    from contextlib import aclosing

    expected = "R" + str(secrets.randbelow(8000)+1000)
    names = ["status.txt", "releases.txt"]
    (folder/names[0]).write_text("Live environment: blue")
    (folder/names[1]).write_text(f"blue: {expected}\ngreen: R0091")
    query = "Read status.txt and releases.txt. Return only the release ID for the live environment."
    service = llm.llm_service
    decide, verify = service.deliberate_stream, service.chat_completion
    proposals, actual, answers, checks = [], [], [], []

    async def model(**kwargs):
        if kwargs.get("tools") is not None:
            proposals.append(1)
            assert len(proposals) <= 3
            calls = [{"id":f"job{len(proposals)}_{i}", "type":"function", "function":{
                "name":"computer_read_file", "arguments":json.dumps({"filepath":n})}}
                for i, n in enumerate(names)]
            yield {"type":"deliberation_complete","content":"","tool_calls":calls}
            return
        assert kwargs["max_tokens"] <= (32 if LOCAL else 256)
        assert expected in str(kwargs["messages"]) and "R0091" not in str(kwargs["messages"])
        if "--wrong-first" in sys.argv:
            assert not answers
            answers.append("blue")
            yield {"type":"deliberation_complete","content":"blue","tool_calls":[]}
            return
        if LOCAL or CLOUD:
            async with aclosing(decide(**kwargs)) as events:
                async for event in events:
                    if event["type"] == "deliberation_complete":
                        answers.append(event["content"])
                        print("Synthesis", answers[-1][:100])
                    yield event
        else:
            answers.append(expected)
            yield {"type":"deliberation_complete", "content":expected, "tool_calls":[]}

    async def check(**kwargs):
        assert kwargs.get("task") == "work_check" and not kwargs.get("tools")
        if LOCAL or CLOUD:
            result = await verify(**kwargs)
            assert result["_provider"] == ("underkeel" if LOCAL else "fireworks")
            print("Review", result["_provider"], result["content"][:140])
        else:
            result = {"content":"R0091" if "--bad-review" in sys.argv else expected}
        checks.append(result["content"])
        return result

    async def execute(name, args):
        assert name == "computer_read_file" and args["filepath"] in names
        actual.append(args["filepath"])
        return await tools.execute_tool(name, args, active_workspace_path=str(folder))

    service.deliberate_stream, service.chat_completion = model, check
    job = {"goal":query, "kind":"computer", "local_file_worker":True, "workspace":str(folder)}
    events = [e async for e in worker.stream(query,[{"role":"user","content":query}],job,execute)]
    answer = "".join(e["content"] for e in events if e["type"]=="content").split(worker.MARK)[0].strip()
    print("Proposals",len(proposals),"actual reads",actual,"expected",expected,"answer",answer[:220])
    print("Status",[e["content"] for e in events if e["type"]=="status"][-6:])
    assert actual == names*2 and len(proposals)==3 and answers and checks
    if "--bad-review" in sys.argv:
        assert expected not in answer and "R0091" not in answer
        assert not any(e.get("data",{}).get("done") for e in events)
        print("PASS disagreement withheld both identifiers")
        return
    if "--wrong-first" in sys.argv:
        assert answers == ["blue"] and "blue" not in answer and len(checks)==1
        print("PASS recovered from intermediate answer without replay")
    assert answer == expected and any(e.get("name")=="xod_self_check" and e.get("data",{}).get("done") for e in events)
    print("PASS repeated batch withheld, existing results synthesized and verified without tools")


async def run():
    try:
        await test()
    finally:
        if LOCAL and engine.ours_running():
            await engine.stop()


asyncio.run(run())
