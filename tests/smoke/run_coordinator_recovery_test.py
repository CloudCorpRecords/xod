"""Cancel two coordinators. Use --hybrid for reasoning over prose alongside exact table lookups."""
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
from app.config import settings
from app.services import storage, run_mode, llm, setup_wizard
from app.services.underkeel_engine import underkeel_engine as engine
from app import main
from app.agent import tools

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


    from app.services import workers as W, task_queue as TQ
    from unittest.mock import patch
    quoted = "--quoted" in sys.argv
    folder = Path(tmp.name).resolve() / ("Release notes (QA)" if quoted else "fixtures")
    folder.mkdir()
    codes = ["R"+str(1000 + i*2000 + secrets.randbelow(2000)) for i in range(3)]
    hybrid = "--hybrid" in sys.argv
    records = "--records" in sys.argv or hybrid
    mixed = "--mixed" in sys.argv or records
    names = ("alpha.json", "beta.csv", "gamma.md") if mixed else ("alpha.txt", "beta.txt", "gamma.txt")
    if records:
        names = ("alpha.json", "beta.txt" if hybrid else "beta.csv", "gamma.tsv")
    paths = [folder / name for name in names]
    def write(index):
        code = codes[index]
        text = "Release code: "+code
        if mixed:
            text = (json.dumps({"previous_code": "R0123", "release_code": code, "build": "R0002"}),
                    f"previous code,release code,build\nR0123,{code},R0002\n",
                    f"- Previous code: R0123\n- **Release code:** {code}\n- Build: R0002")[index]
        if records:
            rows = [("42", "west", "R0123"), ("0042", "east", "R0002"),
                    ("0042", "west", code), ("0042", "West", "R0999")]
            rows = rows[index:] + rows[:index]
            header = ("ticket_id", "region", "release_code", "note")
            rows = [(*row, "unrelated-private-note") for row in rows]
            sep = "\t" if index == 2 else ","
            text = (json.dumps([dict(zip(header, row)) for row in rows]) if index == 0 else
                    "\n".join(sep.join(row) for row in [header, *rows]))
        if hybrid and index == 1:
            text = f"Release review. The committee rejected R0920. After testing, it approved {code} for deployment."
        paths[index].write_text(text, encoding="utf8")
    for index in range(3):
        write(index)
    condition = " where ticket ID is 0042 and region is west" if records else ""
    jobs = [{"task": f"Read {path} and return the exact release code{condition}."} for path in paths]
    if hybrid:
        jobs[1]["task"] = f"Read {paths[1]} and identify the release code approved for deployment. Return only that code."
    if quoted:
        for spec, path in zip(jobs, paths):
            spec["task"] = spec["task"].replace(str(path), f'"{path}"')
    request = " ".join(spec["task"] for spec in jobs)
    order = [2, 0, 1] if "--reorder" in sys.argv else [0, 1, 2]
    job = "List all three release codes in order, " + ", ".join(paths[i].stem for i in order) + "."
    counts = [0, 0, 0]
    calls = []
    execute = tools.execute_tool
    chat = llm.llm_service.chat_completion

    async def scoped(name, args):
        assert name == "computer_read_file"
        index = paths.index(Path(args["filepath"]))
        counts[index] += 1
        if index == 1 and counts[index] == 1:
            return {"success": False, "error": "busy", "transient_read": True}
        result = await execute(name, args, active_workspace_path=str(folder))
        assert result.get("success"), result.get("error")
        return result

    async def complete(messages, **kwargs):
        assert kwargs["task"] == "coordinator"
        calls.append(messages[0]["role"])
        if mixed:
            assert not any(token in m["content"] for m in messages
                           for token in ("R0123", "R0002", "R0999", "unrelated-private-note")), "unrelated data in prompt"
        if obsolete:
            assert all(obsolete not in m["content"] for m in messages), "stale code in model input"
        assert hybrid and len(calls) == 1 and messages[0]["role"] == "system", "unnecessary inference"
        assert codes[1] in messages[1]["content"]
        assert all(code not in str(messages) for code in (codes[0], codes[2]))
        if not LOCAL and not CLOUD:
            return {"content": json.dumps({"answer": codes[1], "missing": ""})}
        clean = []
        for message in messages:
            content = message["content"]
            for prefix in (folder.as_uri(), json.dumps(str(folder))[1:-1], str(folder)):
                content = content.replace(prefix, "/fixtures")
            clean.append(dict(message, content=content))
        return await chat(messages=clean, **kwargs)

    async def gated(brief, wid):
        index = paths.index(Path(W._single_source(W._task_from_brief(brief))))
        if index > phase:
            await asyncio.Event().wait()
        async for event in W._default_agent(brief, wid):
            yield event

    changed = "--change" in sys.argv
    obsolete = None
    previous, finished = None, []
    with patch.object(TQ.task_queue, "get", return_value={"request": request}), \
            patch.object(tools, "execute_tool", scoped), patch.object(W, "agent", gated), \
            patch.object(llm.llm_service, "chat_completion", complete):
        for phase in range(3):
            run = asyncio.create_task(W.coordinate("fixture", job, jobs, reuse_from=previous, timeout=150))
            if phase == 2:
                final = await run
                break
            await asyncio.sleep(0)
            current = W.list_workers("fixture")[-1]["id"]
            while True:
                rows = W.list_workers(current)
                done = [w for w in rows if w["state"] == "done"]
                if len(done) == phase + 1:
                    finished = [next(w["id"] for w in done if str(p) in w["brief"]) for p in paths[:phase+1]]
                    break
                assert not run.done(), run.result()
                assert not any(w["state"] == "failed" for w in rows), [(w.get("result") or {}).get("failures") for w in rows]
                await asyncio.sleep(.05)
            run.cancel()
            try:
                await run
            except asyncio.CancelledError:
                pass
            assert W.get(current)["state"] == "interrupted"
            if changed and phase == 1:
                obsolete = codes[0]
                codes[0] = "R" + str(8000 + secrets.randbelow(1000))
                stat = paths[0].stat()
                write(0)
                os.utime(paths[0], ns=(stat.st_atime_ns, stat.st_mtime_ns))
                print("Replaced same-size alpha and restored timestamp", obsolete, codes[0])
            previous = current
            W._done_events.clear()
            print("Interrupted", phase+1, counts)
    print("Reads", counts, "Model calls", calls, "Reused analyses", len(final["reused_analyses"]))
    assert final["reused_analyses"] == (finished[1:] if changed else finished), final
    if obsolete:
        assert obsolete not in final["synthesis"], "stale release code after resume"
    assert counts == [3, 3, 1]
    assert calls == (["system"] if hybrid else []), calls
    assert final["outcome"] == "done" and len({w["id"] for w in final["workers"]}) == 3, final
    reply = final["synthesis"]
    codes = [codes[i] for i in order]
    print("Expected", codes, "Received", [line for line in reply.splitlines() if "Confirmed:" in line])
    assert all(c in reply for c in codes)
    assert not mixed or not any(token in reply for token in ("R0123", "R0002", "R0999"))
    if hybrid:
        assert "R0920" not in reply
        print("Verified two table lookups and reused one analysis of the approval memo.")
    elif records:
        print("Verified exact row and field across JSON, CSV and TSV without inference.")
    assert [reply.index(c) for c in codes] == sorted(reply.index(c) for c in codes)
    print("PASS two interruptions, one transient failure, three ordered codes", settings.llm_model if hybrid and (LOCAL or CLOUD) else "scripted" if hybrid else "no inference")


async def run():
    try:
        await test()
    finally:
        if LOCAL and engine.ours_running():
            await engine.stop()


asyncio.run(run())
