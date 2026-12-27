"""Opt-in live chat evaluation. Fireworks uses the configured key and can incur charges.

Run with --live --provider fireworks, or --live --provider underkeel --binary PATH.
The Underkeel path must support CPU inference. No real workspace or browser tools are used.
"""
import argparse
import asyncio
from collections import Counter
import json
import logging
import os
from pathlib import Path
import random
import re
import socket
import subprocess
import sys
import tempfile
from unittest.mock import patch

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))


def example(seed):
    rng = random.Random(seed)
    people = ["Aisha", "Todd", "Ben", "Vera"]
    rng.shuffle(people)
    codes = rng.sample(range(1000, 9999), 8)
    tickets = [f"T{id_}" for id_ in codes[:4]]
    services = ["ledger", "payments", "catalog", "search"]
    statuses = ["P1,open", "P1,closed", "P2,open", "P3,open"]
    def table(header, rows):
        rng.shuffle(rows)
        return "\n".join([header, *rows])
    files = {
        "incidents.csv": table("ticket,service,priority,status",
                               [f"{t},{s},{state}" for t, s, state in zip(tickets, services, statuses)]),
        "owners.csv": table("service,owner", [f"{s},{p}" for s, p in zip(services, people)]),
        "pager.csv": table("owner,pager", [f"{p},{n}" for p, n in zip(people, codes[4:])]),
    }
    return files, [tickets[0], people[0], str(codes[4])]


async def exercise(args, directory):
    from app.config import settings
    from app.services import storage, team, run_mode
    from app.services.underkeel_engine import underkeel_engine as engine
    from app.services.llm import llm_service
    from app import main
    from app.agent import worker, tools, researcher

    storage.init_db()
    settings.fixed_inference = True
    if args.provider == "underkeel":
        from app.services import setup_wizard
        base = os.environ["XOD_UNDERKEEL_URL"]
        assert setup_wizard.choose("underkeel", args.model, base + "/v1", how="you")["success"]
        assert llm_service.get_endpoint_info()["base_url"].startswith(base + "/")
    else:
        settings.llm_provider = "fireworks"
        settings.llm_model, settings.fireworks_api_key = json.loads(sys.stdin.read())
        settings.llm_base_url = "https://api.fireworks.ai/inference/v1"
        assert llm_service.get_endpoint_info()["base_url"].startswith("https://api.fireworks.ai/")
    team.save(enabled=True, same_model_workers=True, max_parallel=2)
    run_mode.desktop_state(True)
    files, expected = example(args.seed)
    for name, data in files.items():
        (directory / name).write_text(data, encoding="utf8")
    seen = []
    execute = tools.execute_tool

    async def scoped(name, arguments, active_workspace_path=None):
        path = arguments.get("filepath")
        seen.append(path)
        if name != "computer_read_file" or path not in files or active_workspace_path != str(directory):
            return {"success": False, "error": "Only fixture reads allowed"}
        return await execute(name, arguments, active_workspace_path=active_workspace_path)

    question = ("Have three workers read incidents.csv, owners.csv and pager.csv in parallel. "
                "Which P1 ticket is open, who owns its service and what pager should I call? "
                "Give only the ticket ID, owner and pager. Read only.")
    try:
        with patch.object(researcher, "execute_tool", scoped), patch.object(tools, "execute_tool", scoped):
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=main.app),
                                         base_url="http://127.0.0.1:8000") as client:
                resp = await client.post("/api/chat", json={"messages": [{"role": "user", "content": question}],
                                                             "active_workspace_path": str(directory)})
        resp.raise_for_status()
        events = [json.loads(line[6:]) for line in resp.text.splitlines() if line.startswith("data: ")]
        answer = "".join(e["content"] for e in events if e["type"] == "content").split(worker.MARK)[0]
        checks = [e["data"] for e in events if e.get("name") == "xod_self_check" and e["type"] == "tool_result"]
        workers = {e["agent_id"] for e in events if e["type"] == "subagent_tool_result" and e["data"].get("success")}
        sid = next(e["session_id"] for e in events if e["type"] == "session_info")
        saved = storage.get_session_messages(sid)
        passed = {
            "reads_once": Counter(seen) == Counter(files.keys()),
            "three_workers": len(workers) == 3,
            "exact_answer": re.findall(r"\w+", answer) == expected,
            "verified": bool(checks and checks[-1].get("done") and checks[-1].get("proof")),
            "saved": any(m["role"] == "assistant" and answer.strip() in m["content"] for m in saved),
            "finished": any(e["type"] == "done" for e in events) and not any(e["type"] == "error" for e in events),
        }
        if args.provider == "underkeel":
            passed["local_cpu"] = engine.ours_running() and (await engine.probe())["execution_path"] == "cpu"
            passed["no_restart"] = engine.restarts == 0
        print(json.dumps({"provider": args.provider, "seed": args.seed, "checks": passed,
                          "answer": answer.strip()[:200], "expected": expected}), flush=True)
        return all(passed.values())
    finally:
        if engine.ours_running():
            await engine.stop()
        run_mode.desktop_state(False)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--live", action="store_true", required=True)
    parser.add_argument("--provider", choices=["fireworks", "underkeel"], required=True)
    parser.add_argument("--model", default="llama3.2:3b")
    parser.add_argument("--binary", type=Path)
    parser.add_argument("--seed", type=int, default=1234)
    args = parser.parse_args()
    logging.disable(logging.CRITICAL)
    if args.provider == "fireworks" and os.environ.get("XOD_EVAL_CHILD") != "1":
        from app.config import settings
        if settings.llm_provider != "fireworks" or settings.inference_paused or not settings.fireworks_api_key:
            parser.error("Select and enable Fireworks first")
        return subprocess.run([sys.executable, "-X", "utf8", __file__, *sys.argv[1:]],
                              input=json.dumps([settings.llm_model, settings.fireworks_api_key]), text=True,
                              env=dict(os.environ, XOD_EVAL_CHILD="1"), timeout=240).returncode
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        os.environ.update(XOD_DATA_DIR=tmp, XOD_SPEECH="off", XOD_NO_UPDATE_CHECK="1",
                          PYTHON_KEYRING_BACKEND="keyring.backends.null.Keyring")
        if args.provider == "underkeel":
            if not args.binary or not args.binary.is_file():
                parser.error("Provide the CPU binary with --binary")
            with socket.socket() as sock:
                sock.bind(("127.0.0.1", 0))
                port = sock.getsockname()[1]
            os.environ.update(UNDERKEEL_CPU="1", XOD_UNDERKEEL_PATH=str(args.binary.resolve()),
                              XOD_UNDERKEEL_URL=f"http://127.0.0.1:{port}")
        workspace = Path(tmp).resolve() / "project"
        workspace.mkdir()
        return int(not asyncio.run(asyncio.wait_for(exercise(args, workspace), 900)))


if __name__ == "__main__":
    raise SystemExit(main())
