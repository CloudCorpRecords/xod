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
    outage_calls = []
    if args.outage:
        from app.services import inference_control as control
        storage.set_setting("inference_last_underkeel", json.dumps(control._snapshot()))
        settings.llm_provider = "fireworks"
        settings.llm_model, settings.fireworks_api_key = "test-primary", "synthetic-secret"
        settings.llm_base_url = "https://api.fireworks.ai/inference/v1"
        assert (await control.change("flexible"))["success"]
        assert (await control.change("verification_backup", "continue_underkeel"))["success"]
        send = httpx.AsyncClient.send

        async def interrupt(client, request, **kwargs):
            if request.url.path.endswith("/chat/completions"):
                if request.url.host == "api.fireworks.ai":
                    outage_calls.append("503")
                    return httpx.Response(503, headers={"Retry-After":"0.25"}, request=request)
                assert str(request.url) == base + "/v1/chat/completions"
                assert "synthetic-secret" not in str(request.headers.raw)
                assert "tools" not in json.loads(request.content)
                outage_calls.append("local")
            return await send(client, request, **kwargs)
        httpx.AsyncClient.send = interrupt
    team.save(enabled=not args.solo, same_model_workers=True, max_parallel=2)
    run_mode.desktop_state(True)
    files, expected = example(args.seed)
    dispatch = args.case == "dispatch"
    keys = ("ticket", "owner", "pager")
    if dispatch:
        rng = random.Random(args.seed)
        order = "S" + str(rng.randrange(10000, 99999))
        driver = rng.choice(["Aria", "Jules", "Maya", "Ren"])
        route = f"{rng.randrange(1, 99):04d}"
        keys = ("order", "driver", "route")
        expected = [order, driver, route]
        files = {"orders.csv": "order,region,state,truck\nS01,west,shipped,AB\n"
                 + f"{order},west,delayed,CD\nS03,east,delayed,EF",
                 "routes.tsv": "truck\tdriver\troute\nEF\tKay\t0011\nGH\tLeo\t0037\n"
                 + f"CD\t{driver}\t{route}\nAB\tJia\t0079"}
    for name, data in files.items():
        (directory / name).write_text(data, encoding="utf8")
    seen = []
    changed = args.case == "changed"
    unstable = args.case == "unstable"
    raced = args.case == "race"
    refresh = unstable or raced or args.case == "refresh"
    busy = args.case == "busy"
    stalled = args.case == "stalled"
    revoke = args.case == "revoke"
    handoff = revoke or stalled or busy or refresh or args.case in ("handoff", "changed", "dispatch")
    locked = args.case == "locked"
    lock_errors = []
    output = directory / ("dispatch.json" if dispatch else "handoff.json")
    actions = []
    execute = tools.execute_tool

    async def scoped(name, arguments, active_workspace_path=None):
        path = arguments.get("filepath")
        seen.append(path)
        if len(seen) > 16:
            raise asyncio.CancelledError("Fixture tool budget exceeded")
        if not isinstance(path, str) or active_workspace_path != str(directory):
            return {"success": False, "error": "Use the fixture workspace only"}
        permitted = set(files)
        if handoff:
            permitted.add(output.name)
        leaf = next((p for p in permitted if path in (p, str(directory / p))), None)
        if not leaf or not (name == "computer_read_file" or
                            (name == "computer_write_file" and leaf == output.name)):
            return {"success": False, "error": "Only fixture reads and requested output allowed"}
        seen[-1] = leaf
        lock = None
        # First read, prewrite recheck and two consecutive readback failures.
        temporary = {"owners.csv": (1,), "pager.csv": (2,), output.name: (2, 3)}
        if ((locked and leaf == "owners.csv" and seen.count(leaf) == 1)
                or (raced and leaf == "pager.csv" and seen.count(leaf) == 2)
                or (stalled and leaf == output.name and seen.count(leaf) in (2, 3, 4))
                or (busy and name == "computer_read_file" and seen.count(leaf) in temporary.get(leaf, ()))):
            import win32file
            lock = win32file.CreateFile(str(directory / leaf), win32file.GENERIC_READ, 0,
                                        None, win32file.OPEN_EXISTING, 0, None)
        try:
            result = await execute(name, dict(arguments, filepath=leaf), active_workspace_path=active_workspace_path)
            if lock is not None:
                lock_errors.append(result.get("transient_read") is True and result.get("success") is False)
        finally:
            if lock is not None:
                lock.Close()
                if raced:
                    updated = files[leaf].replace("," + expected[2], ",0999")
                    (directory / leaf).write_text(updated, encoding="utf8")
                    expected[2] = "0999"
        if result.get("success"):
            actions.append((name, leaf))
            if revoke and leaf == "pager.csv" and seen.count(leaf) == 2:
                assert (await control.change("verification_backup", "underkeel"))["success"]
            if refresh and not raced and leaf == "pager.csv" and seen.count(leaf) == 1:
                updated = files[leaf].replace("," + expected[2], ",0999")
                (directory / leaf).write_text(updated, encoding="utf8")
                expected[2] = "0999"
            if unstable and leaf == "pager.csv" and seen.count(leaf) == 2:
                (directory / leaf).write_text(files[leaf], encoding="utf8")
            if changed and name == "computer_write_file":
                output.write_text('{"edited":"by another user"}', encoding="utf8")
        return result

    question = ("Have three workers read incidents.csv, owners.csv and pager.csv in parallel. "
                "Which P1 ticket is open, who owns its service and what pager should I call? "
                "Give only the ticket ID, owner and pager. Read only.")
    if args.case == "natural":
        question = (f"Can you get the owner and pager for ticket {expected[0]} "
                    "from incidents.csv, owners.csv and pager.csv?")
        expected = expected[1:]
    if handoff:
        question = ("I need a handoff for the open P1. Read incidents.csv, owners.csv and pager.csv "
                    "in this folder. Write handoff.json with just ticket, owner and pager as strings. "
                    "Reopen handoff.json to check it, then tell me the ticket ID.")
    if dispatch:
        question = ("Can you read orders.csv and routes.tsv in this folder and save dispatch.json for the delayed west record? "
                    "Include just order, driver and route as text. Double-check it and give me the order ID.")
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
            "saved": bool(answer.strip()) and any(m["role"] == "assistant" and answer.strip() in m["content"] for m in saved),
            "finished": any(e["type"] == "done" for e in events) and not any(e["type"] == "error" for e in events),
        }
        if args.case == "natural":
            proof = checks[-1].get("proof", "") if checks else ""
            if args.solo:
                del passed["three_workers"]
                passed["no_workers"] = not workers
            passed["grounded"] = all(f"{key}={value}" in proof for key, value in zip(("owner", "pager"), expected))
        if locked:
            del passed["reads_once"]
            failed = [e for e in events if e["type"] == "subagent_tool_result" and not e["data"].get("success")]
            proof = checks[-1].get("proof", "") if checks else ""
            passed.update(real_lock=lock_errors == [True],
                          exact_fields=[v.strip() for v in answer.split(",")] == expected,
                          matched_row=proof.startswith("Unique joined row") and all(
                              f"{k}={v}" in proof for k, v in zip(("ticket", "owner", "pager"), expected)),
                          selective_retry=Counter(seen) == Counter(files.keys()) + Counter(["owners.csv"]),
                          successful_reads_once=Counter(actions) == Counter(("computer_read_file", f) for f in files),
                          recovered_worker=len(failed) == 1 and failed[0]["agent_id"] in workers)
        if handoff:
            for key in ("reads_once", "three_workers", "exact_answer"):
                del passed[key]
            try:
                data = json.loads(output.read_text(encoding="utf-8-sig"))
            except (OSError, ValueError):
                data = None
            writes = [i for i, action in enumerate(actions) if action == ("computer_write_file", output.name)]
            passed.update(
                sources_before_write=bool(writes and all(("computer_read_file", p) in actions[:writes[0]] for p in files)),
                correct_file=data == dict(zip(keys, expected)),
                reopened=bool(writes and ("computer_read_file", output.name) in actions[writes[-1]+1:]),
                reported=expected[0] in answer,
                one_write=len(writes) == 1,
            )
        if stalled:
            del passed["verified"], passed["reported"]
            passed["reopen_blocked"] = not passed.pop("reopened") and lock_errors == [True]*3
            passed["incomplete"] = bool(checks and not checks[-1]["done"])
            passed["recovery_hint"] = "I saved handoff.json" in answer and "Verify my last export" in answer
            before = len(seen)
            with patch.object(researcher, "execute_tool", scoped), patch.object(tools, "execute_tool", scoped):
                async with httpx.AsyncClient(transport=httpx.ASGITransport(app=main.app),
                                             base_url="http://127.0.0.1:8000") as client:
                    follow = await client.post("/api/chat", json={"session_id": sid, "active_workspace_path": str(directory),
                        "messages": [{"role": "user", "content": "Verify my last export"}]})
            follow.raise_for_status()
            passed["verified_later"] = "matches the original write" in follow.text
            passed["read_only"] = (seen[before:] == [output.name] and actions[-1] == ("computer_read_file", output.name)
                                   and actions.count(("computer_write_file", output.name)) == 1)
        if busy:
            failed = [e for e in events if e["type"] == "tool_result" and e.get("name") == "computer_read_file"
                      and e.get("data", {}).get("transient_read") is True]
            passed.update(real_locks=lock_errors == [True]*4,
                          visible_failures=len(failed) == 4 and len({e["id"] for e in failed}) == 4,
                          selective_retry=Counter(seen) == Counter({"incidents.csv": 2, "owners.csv": 3,
                                                                    "pager.csv": 3, output.name: 4}),
                          successful_reads=Counter(actions) == Counter(
                              [("computer_read_file", f) for f in files]*2
                              + [("computer_write_file", output.name), ("computer_read_file", output.name)]))
        if refresh:
            passed["fresh_inputs"] = all(actions.count(("computer_read_file", p)) == 3 for p in files)
            if raced:
                passed["changed_during_lock"] = lock_errors == [True] and seen.count("pager.csv") == 4
            else:
                passed["no_extra_reads"] = all(seen.count(p) == 3 for p in files)
            if unstable:
                for key in ("verified", "sources_before_write", "correct_file", "reopened", "reported", "one_write"):
                    del passed[key]
                passed.update(no_write=not output.exists() and output.name not in seen,
                              rejected=bool(checks and not checks[-1]["done"]),
                              explained="pager.csv changed" in answer)
            else:
                passed["explained"] = "rebuilt the draft" in answer
        if changed:
            for key in ("verified", "correct_file", "reported"):
                del passed[key]
            passed.update(rejected=bool(checks and all(c.get("done") is False for c in checks)),
                          preserved=data == {"edited": "by another user"},
                          explained="changed after writing" in answer and expected[0] not in answer)
        if revoke:
            for key in ("verified", "sources_before_write", "correct_file", "reopened", "reported", "one_write", "finished"):
                del passed[key]
            passed.update(read_twice=Counter(seen) == Counter(list(files)*2),
                          no_write=not output.exists() and output.name not in seen,
                          stopped="backup changed" in answer and "No output written" in answer,
                          no_write_event=not any(e.get("name") == "computer_write_file" for e in events),
                          completed_stream=any(e["type"] == "done" for e in events),
                          no_success=not any(c.get("done") for c in checks))
        if args.outage:
            passed.update(sticky_review=outage_calls == ["503"]*3 + ["local"]*(2 if refresh else 1),
                          primary_preserved=settings.llm_provider == "fireworks" and settings.llm_model == "test-primary",
                          notified=any("Continuing locally" in e.get("content", "") for e in events if e["type"] == "status"))
        if args.provider == "underkeel" and (not args.outage or "local" in outage_calls):
            passed["local_cpu"] = engine.ours_running() and (await engine.probe())["execution_path"] == "cpu"
            passed["no_restart"] = engine.restarts == 0
        print(json.dumps({"provider": args.provider, "outage_calls": outage_calls, "case": args.case, "solo": args.solo, "actions": actions, "seed": args.seed, "checks": passed,
                          "answer": answer.strip()[:200], "expected": expected}), flush=True)
        return all(passed.values())
    finally:
        if args.outage:
            httpx.AsyncClient.send = send
        if engine.ours_running():
            await engine.stop()
        run_mode.desktop_state(False)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--live", action="store_true", required=True)
    parser.add_argument("--provider", choices=["fireworks", "underkeel"], required=True)
    parser.add_argument("--solo", action="store_true", help="Run the natural lookup with teams disabled")
    parser.add_argument("--model", default="llama3.2:3b")
    parser.add_argument("--binary", type=Path)
    parser.add_argument("--seed", type=int, default=1234)
    parser.add_argument("--case", choices=("lookup", "handoff", "locked", "changed", "dispatch", "refresh", "unstable", "natural", "busy", "stalled", "race", "revoke"), default="lookup")
    parser.add_argument("--outage", action="store_true", help="Simulate cloud 503 errors during prewrite review")
    args = parser.parse_args()
    if args.case == "revoke" and not args.outage:
        parser.error("--case revoke requires --outage")
    if args.outage and (args.provider != "underkeel" or args.case not in ("handoff", "busy", "race", "refresh", "revoke")):
        parser.error("--outage requires Underkeel and a supported handoff case")
    if args.solo and args.case != "natural":
        parser.error("--solo requires --case natural")
    if args.case in ("locked", "busy", "stalled", "race") and sys.platform != "win32":
        parser.error("The locked case requires Windows file sharing semantics")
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
        previous = Path.cwd()
        try:
            os.chdir(tmp)
            return int(not asyncio.run(asyncio.wait_for(exercise(args, workspace), 900)))
        finally:
            os.chdir(previous)


if __name__ == "__main__":
    raise SystemExit(main())
