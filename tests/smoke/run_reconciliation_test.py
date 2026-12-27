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


MULTI = "--multi" in sys.argv
if MULTI:
    QUERY = ("Compare amount totals by order_id and currency across orders.csv and payments.tsv. "
             "Save the differences to gaps.csv and tell me how many.")


ASK = "--ask" in sys.argv
if ASK:
    QUERY = "Can you check orders.csv against payments.tsv? Which orders don't match?"


if "--generic" in sys.argv:
    QUERY = "Which orders don't match?"


if "--exports" in sys.argv:
    assert ASK and MULTI
    QUERY = "How much are we still owed?" if "--balance" in sys.argv else "Have we been paid for every order?"


if "--mission-step" in sys.argv:
    QUERY = ("Mission context\n\nYOUR STEP NOW (step 2 of 3):\n" + QUERY
             + "\n\nDo only this step, using your tools. Then reply with a short report.")


async def test():
    storage.init_db()
    run_mode.desktop_state(True)
    from app.services import team
    fleet = "--fleet" in sys.argv
    team.save(enabled=fleet, same_model_workers=fleet, max_parallel=2)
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
    orders, payments, output = [folder/name for name in ("orders.csv", "payments.tsv", "gaps.csv")]
    base = secrets.randbelow(800) + 100
    orders.write_text("order_id,amount,note\n" + "".join(
        f"{i:05},{base}.30,PRIVATE_DECOY\n" for i in range(1, 801)) + "ZERO,0.00,PRIVATE_DECOY\n", encoding="utf8")
    payments.write_text("amount\torder_id\n" + "".join(
        f"{base}.50\t{i:05}\n-0.20\t{i:05}\n" for i in range(800, 1, -1)) +
        "0.01\t00799\n2.50\tEXTRA\n", encoding="utf8")
    if MULTI:
        # Each side has the same total for 00798 if currency is wrongly ignored.
        orders.write_text("order_id,currency,amount,note\n" + "".join(
            f"{i:05},USD,{base}.30,PRIVATE_DECOY\n" for i in range(1, 801))
            + "00798,EUR,8.00,PRIVATE_DECOY\nZERO,USD,0.00,PRIVATE_DECOY\n", encoding="utf8")
        payments.write_text("currency\tamount\torder_id\n" + "".join(
            f"USD\t{base}.50\t{i:05}\nUSD\t-0.20\t{i:05}\n" for i in range(800, 1, -1)) +
            "USD\t0.01\t00799\nEUR\t2.50\tEXTRA\nUSD\t0.05\t00798\nEUR\t7.95\t00798\n", encoding="utf8")
    if "--exports" in sys.argv:
        orders.write_text(orders.read_text().replace("order_id,currency,amount", "Order ID,Currency Code,Total"))
        payments.write_text(payments.read_text().replace("currency\tamount\torder_id", "CCY\tAmount Paid\tOrderID"))
    if "--clarify" in sys.argv:
        for path, sep in ((orders, ","), (payments, "\t")):
            lines = path.read_text().splitlines()
            path.write_text("\n".join(line + sep + ("total" if i == 0 else "0.00")
                                      for i, line in enumerate(lines)) + "\n")
    repair = "--repair" in sys.argv
    locked = "--locked-repair" in sys.argv
    if repair:
        assert MULTI and ASK
        saved_payments = payments.read_bytes()
        if not locked:
            payments.unlink()
    if "--missing" in sys.argv:
        payments.unlink()
    if "--existing" in sys.argv:
        output.write_text("keep this")
    calls, reviews = [], []
    original = llm.llm_service.chat_completion

    async def review(messages, **kwargs):
        assert "PRIVATE_DECOY" not in str(messages) and "00799" not in str(messages)
        if kwargs.get("task") != "work_check":
            raise AssertionError(kwargs.get("task"))
        if "--clarify" in sys.argv:
            assert "User clarification: Sum amount by order_id." in str(messages)
        reviews.append(True)
        if "--change" in sys.argv:
            payments.write_text("amount\torder_id\n0\tNEW\n")
        if repair:
            assert payments.name in str(messages)
            if payments.name == "settled.tsv":
                assert "payments.tsv" not in str(messages)
        if LOCAL or CLOUD:
            result = await original(messages=messages, **kwargs)
            assert result["_provider"] == ("underkeel" if LOCAL else "fireworks")
            print("Review", result["_provider"], str(result["content"])[:60])
            return result
        return {"content": "YES"}

    async def scoped(name, args, active_workspace_path=None):
        assert active_workspace_path == str(folder)
        path = args["filepath"]
        if ASK:
            assert name == "computer_read_file" and path in (orders.name, payments.name)
        assert path in (orders.name, payments.name, output.name)
        assert name in ("computer_read_file", "computer_write_file")
        if name == "computer_write_file":
            assert path == output.name and args["create_only"]
        if path == output.name and name == "computer_read_file" and "--edit" in sys.argv:
            output.write_text("newer data")
        calls.append((name, path))
        if fleet and path in (orders.name, payments.name) and path not in started:
            started.add(path)
            if len(started) == 2:
                ready.set()
            await asyncio.wait_for(ready.wait(), timeout=5)
        return await tools.execute_tool(name, args, active_workspace_path=active_workspace_path)

    llm.llm_service.chat_completion = review
    researcher.execute_tool = scoped
    handle = None
    if locked:
        import win32file
        assert repair and "--retry" in sys.argv
        handle = win32file.CreateFile(str(payments), win32file.GENERIC_READ, 0, None,
                                      win32file.OPEN_EXISTING, 0, None)
    try:
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=main.app), base_url="http://127.0.0.1:8000") as client:
            response = await client.post("/api/chat", json={"messages":[{"role":"user","content":QUERY}],
                                                            "active_workspace_path":str(folder)})
            response.raise_for_status()
    finally:
        if handle is not None:
            handle.Close()
    events = [json.loads(line[6:]) for line in response.text.splitlines() if line.startswith("data: ")]
    answer = "".join(e["content"] for e in events if e["type"] == "content")
    team.tiers.assert_not_awaited()
    if repair:
        print("First answer", answer[:310], calls)
        assert "I read orders.csv" in answer and "couldn't read payments.tsv" in answer
        assert "comparison_repair" not in response.text and "PRIVATE_DECOY" not in response.text
        assert not reviews and not output.exists()
        assert calls.count(("computer_read_file", orders.name)) == 1
        assert calls.count(("computer_read_file", payments.name)) == (3 if locked else 1)
        if locked:
            print("PASS Windows lock, two bounded retries, successful sibling read once")
        sid = next(e["session_id"] for e in events if e["type"] == "session_info")
        calls.clear()
        started.clear()
        ready.clear()
        retry = "--retry" in sys.argv
        if not retry:
            payments = folder / "settled.tsv"
        if not locked:
            payments.write_bytes(saved_payments)
        if "--stale" in sys.argv:
            orders.write_bytes(orders.read_bytes().replace(b"PRIVATE_DECOY", b"OTHER", 1))
        text = "Retry the comparison" if retry else "Use settled.tsv instead."
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=main.app), base_url="http://127.0.0.1:8000") as client:
            response = await client.post("/api/chat", json={"session_id":sid,
                "messages":[{"role":"user","content":text}], "active_workspace_path":str(folder)})
            response.raise_for_status()
        events = [json.loads(line[6:]) for line in response.text.splitlines() if line.startswith("data: ")]
        answer = "".join(e["content"] for e in events if e["type"] == "content")
        team.tiers.assert_not_awaited()
        print("PASS unavailable table named and no inference before user correction", text)
    if "--clarify" in sys.argv:
        print("Question", answer[:310])
        assert not reviews and len(calls) == 2 and "Use order_id and amount" in answer
        assert "comparison_sources" not in response.text and "PRIVATE_DECOY" not in response.text
        sid = next(e["session_id"] for e in events if e["type"] == "session_info")
        calls.clear()
        ready.clear()
        started.clear()
        if "--stale" in sys.argv:
            orders.write_text(orders.read_text().replace("PRIVATE_DECOY", "EDIT", 1))
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=main.app), base_url="http://127.0.0.1:8000") as client:
            response = await client.post("/api/chat", json={"session_id":sid,
                "messages":[{"role":"user","content":"Use order_id and amount."}],
                "active_workspace_path":str(folder)})
            response.raise_for_status()
        events = [json.loads(line[6:]) for line in response.text.splitlines() if line.startswith("data: ")]
        answer = "".join(e["content"] for e in events if e["type"] == "content")
        team.tiers.assert_not_awaited()
        print("PASS ambiguous columns prompted before inference, zero reader model scans")
    print("Calls", calls, "Answer", answer[:440])
    if fleet:
        workers = [e for e in events if e.get("type") == "subagent_tool_call"]
        assert len(workers) == 2 and len({e["agent_id"] for e in workers}) == 2, workers
        assert ready.is_set() and all(e["name"] == "computer_read_file" for e in workers)
        print("PASS two overlapping read-only workers")
    assert "PRIVATE_DECOY" not in response.text
    if "--stale" in sys.argv:
        assert not reviews and len(calls) == 2 and "changed while I waited" in answer
        assert not output.exists() and "00798" not in answer
        print("PASS changed inputs rejected across turns before review")
        return
    if "--missing" in sys.argv:
        assert not reviews and not output.exists() and "No report written" in answer
        assert len(calls) == 2 and all(name == "computer_read_file" for name, _ in calls)
        print("PASS missing source prevented inference and export")
        return
    assert len(reviews) == 1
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
    assert sorted(p for _, p in calls[:2]) == [orders.name, payments.name]
    if ASK:
        assert [p for _, p in calls[2:]] == [orders.name, payments.name]
        assert checks[0]["done"] and not output.exists() and "Saved" not in answer
        assert "6 discrepancies by order_id, currency" in answer
        for detail in ("00798 · EUR", "8.00 vs 7.95 (difference 0.05)", "00798 · USD",
                       f"{base}.30 vs {base}.35 (difference -0.05)", "00799 · USD", "difference -0.01",
                       "00001 · USD", "EXTRA · EUR", "missing vs 2.50", "ZERO · USD", "0.00 vs missing"):
            assert detail in answer, detail
        if "--exports" in sys.argv:
            for detail in ("orders.csv (total as amount)", "payments.tsv (amount paid as amount)",
                           "EUR — 0 with no net payment, 1 partially paid. Open balance in these files **0.05**",
                           f"USD — 1 with no net payment, 0 partially paid. Open balance in these files **{base}.30**"):
                assert detail in answer, (detail, answer[:850])
            print("PASS different export headers, per-currency unpaid and partial balances without netting")
        count = 4 + 2 * int("--clarify" in sys.argv) + 2 * int(repair) + 2 * int(locked)
        print(f"PASS six exact discrepancies in chat, {count} reads, no writes")
        return
    assert [p for _, p in calls[2:]] == [orders.name, payments.name] + [output.name]*2
    if "--edit" in sys.argv:
        assert not checks[0]["done"] and output.read_text() == "newer data"
        print("PASS concurrent edit preserved")
        return
    if MULTI:
        assert checks[0]["done"] and "6 discrepancies by order_id, currency" in answer
        with output.open(encoding="utf8", newline="") as handle:
            assert list(csv.reader(handle)) == [
                ["order_id", "currency", "orders.csv", "payments.tsv", "difference", "status"],
                ["00001", "USD", f"{base}.30", "", f"{base}.30", "left_only"],
                ["00798", "EUR", "8.00", "7.95", "0.05", "changed"],
                ["00798", "USD", f"{base}.30", f"{base}.35", "-0.05", "changed"],
                ["00799", "USD", f"{base}.30", f"{base}.31", "-0.01", "changed"],
                ["EXTRA", "EUR", "", "2.50", "-2.50", "right_only"],
                ["ZERO", "USD", "0.00", "", "0.00", "left_only"]]
        print("PASS 802 orders and 1602 payments, six exact differences including cancelling amounts, one verified report")
        if "--trace" in sys.argv:
            sid = next(e["session_id"] for e in events if e["type"] == "session_info")
            before = output.read_bytes()

            async def ask(question, session=sid, directory=folder):
                calls.clear()
                async with httpx.AsyncClient(transport=httpx.ASGITransport(app=main.app), base_url="http://127.0.0.1:8000") as client:
                    reply = await client.post("/api/chat", json={"session_id":session,
                        "messages":[{"role":"user","content":question}], "active_workspace_path":str(directory)})
                    reply.raise_for_status()
                turns = [json.loads(line[6:]) for line in reply.text.splitlines() if line.startswith("data: ")]
                text = "".join(e["content"] for e in turns if e["type"] == "content")
                print("Trace", text[:550], flush=True)
                assert "PRIVATE_DECOY" not in reply.text and len(reviews) == 1
                assert all(name == "computer_read_file" for name, _ in calls) and before == output.read_bytes()
                return text

            q = "Why is order 00798 off?"
            trace = await ask(q)
            assert [path for _, path in calls] == [output.name, orders.name, payments.name]
            for token in ("currency=EUR", "currency=USD", "**0.05**", "**-0.05**",
                          "line 802 (8.00)", "line 1603 (7.95)", f"line 799 ({base}.30)",
                          f"line 6 ({base}.50)", "line 7 (-0.20)", "line 1602 (0.05)"):
                assert token in trace, token
            print("PASS both offsetting discrepancies traced to exact source lines")
            eur = await ask("Explain the discrepancy for 00798, EUR.")
            assert "currency=USD" not in eur and "line 1603 (7.95)" in eur
            missing = await ask("Show me the source rows for EXTRA, EUR")
            assert "orders.csv has no matching rows" in missing and "line 1601 (2.50)" in missing
            print("PASS precise currency filter and missing counterpart")
            unrelated = await ask(q, session=None)
            assert not calls and "couldn't establish" in unrelated
            wrong = await ask(q, directory=folder.parent)
            assert not calls and "couldn't confirm" in wrong
            print("PASS different chat and different folder blocked before reading")
            payments.write_text(payments.read_text().replace("EUR\t7.95\t00798", "EUR\t7.00\t00798\nEUR\t0.95\t00798"))
            stale = await ask(q)
            assert "couldn't verify payments.tsv" in stale and "line 1603" not in stale
            print("PASS changed rows with unchanged totals rejected without replay or further inference")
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
