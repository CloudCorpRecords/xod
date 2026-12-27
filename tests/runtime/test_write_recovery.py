"""Hard-stop a disposable backend after a verified write. Optional live providers.

Run directly for the offline regression or add --live fireworks (billable) or
--live underkeel --binary PATH with UNDERKEEL_MODELS pointing to local weights.
"""
import asyncio
import json
import logging
import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import AsyncMock, patch

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
GOAL = ("Read stock.csv and bins.tsv in the selected workspace. "
        "Create pick.json for the available north row with SKU, aisle and bin as strings. "
        "Verify the file then return the SKU.")
EXPECTED = {"SKU": "001", "aisle": "05", "bin": "091"}
SCRIPT = str(Path(__file__).resolve())


async def child(stage, provider):
    root = Path(os.environ["XOD_DATA_DIR"]).resolve()
    assert root.name.startswith("xod-recovery-") and Path.cwd() == root
    workspace = root / "project"
    compare = os.environ.get("XOD_TEST_COMPARE") == "1"
    target = "gaps.csv" if compare else "pick.json"
    query = ("Compare amount totals by SKU across stock.csv and bins.tsv. Save differences to gaps.csv."
             if compare else GOAL)
    from app import main
    from app.agent import researcher, tools
    from app.services import storage, activity, run_mode, setup_wizard
    from app.services.llm import llm_service
    from app.config import settings

    storage.init_db()
    run_mode.desktop_state(True)
    settings.fixed_inference = True
    if stage == "write" and provider == "fireworks":
        settings.llm_provider = "fireworks"
        settings.llm_model, settings.fireworks_api_key = json.loads(sys.stdin.read())
        settings.llm_base_url = "https://api.fireworks.ai/inference/v1"
    elif stage == "write" and provider == "underkeel":
        assert setup_wizard.choose("underkeel", "llama3.2:1b", os.environ["XOD_UNDERKEEL_URL"] + "/v1", how="you")["success"]

    if provider == "offline" and stage == "write":
        from app.agent import worker
        ready = dict(os="fixture", shell="fixture", home=str(root), languages=[], online=False,
                     free_gb=100, admin=False, notes=[], blockers=[])
        ready["package managers"] = []
        worker.readiness = AsyncMock(return_value=ready)
    real = llm_service.chat_completion
    calls, models = [], []

    async def complete(**kwargs):
        models.append(kwargs.get("task"))
        if stage != "write":
            raise AssertionError("Recovery should be read-only")
        if provider == "offline":
            return {"content": "YES"}
        result = await real(**kwargs)
        assert result["_provider"] == provider
        return result

    async def scoped(name, args, active_workspace_path=None):
        path = args.get("filepath")
        calls.append((name, path))
        allowed = ("stock.csv", "bins.tsv", target) if stage == "write" or compare else (target,)
        assert path in allowed and active_workspace_path == str(workspace)
        assert name == "computer_read_file" or (
            stage == "write" and name == "computer_write_file" and path == target and args["create_only"])
        result = await tools.execute_tool(name, args, active_workspace_path=active_workspace_path)
        if name == "computer_write_file":
            assert result["verified_on_disk"]
            written = (workspace / path).read_text()
            if compare:
                assert written.startswith("id,stock.csv,bins.tsv,difference,status\n001,3.00,2.75,0.25,changed\n")
                assert len(written.splitlines()) == 252
            else:
                assert json.loads(written) == EXPECTED
            assert models == ["work_check"]
            (root / "session").write_text(activity.origin.get().split(":", 1)[1])
            os._exit(73)  # Skip every finalizer and the chat response, in this test child only.
        return result

    async def forbidden(**kwargs):
        models.append("unexpected planning")
        raise AssertionError("Unexpected planner call")
        yield

    with (patch.object(researcher, "execute_tool", scoped),
          patch.object(llm_service, "chat_completion", complete),
          patch.object(llm_service, "deliberate_stream", forbidden)):
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=main.app), base_url="http://127.0.0.1:8000") as client:
            async def ask(question, session=None, folder=workspace):
                response = await client.post("/api/chat", json={"session_id": session, "active_workspace_path": str(folder),
                    "messages": [{"role": "user", "content": question}]})
                response.raise_for_status()
                events = [json.loads(s[6:]) for s in response.text.splitlines() if s.startswith("data: ")]
                assert not any(e["type"] == "error" for e in events), events[-2:]
                return "".join(e["content"] for e in events if e["type"] == "content")
            if stage == "write":
                raise AssertionError((await ask(query), calls, models))
            session = (root / "session").read_text()
            out = workspace / target
            original = out.read_bytes()
            previous = out.stat().st_mtime_ns
            response = await ask("continue", session)
            assert ("251 discrepancies" if compare else "001") in response and "matches the original write" in response, (response, calls, models)
            assert out.stat().st_mtime_ns == previous and out.read_bytes() == original
            assert calls == [("computer_read_file", target)], calls
            assert storage.get_session_messages(session)[-1]["content"].strip() == response.strip()
            assert "couldn't establish" in await ask("Verify my last write")
            assert "original file" in await ask("Verify my last write", session, root)
            assert len(calls) == 1
            if compare:
                explanation = await ask("Explain the discrepancy for 001", session)
                assert "line 2 (1.50), line 3 (1.50)" in explanation and "line 3 (2.75)" in explanation
                assert "**0.25**" in explanation and not models, explanation
                assert [p for _, p in calls[1:]] == [target, "stock.csv", "bins.tsv"]
                assert out.stat().st_mtime_ns == previous and out.read_bytes() == original
                print("PASS trace from a fresh process with no model call or second write", flush=True)
            edited = original.replace(b"\n", b"\r\n")
            assert edited != original
            out.write_bytes(edited)
            changed = await ask("verify my last write", session)
            assert "changed after writing" in changed and out.read_bytes() == edited
            if compare:
                stale = await ask("Explain the discrepancy for 001", session)
                assert "couldn't verify gaps.csv" in stale and "1.50" not in stale
                assert calls[-1] == ("computer_read_file", target)
            out.unlink()
            missing = await ask("verify my last write", session)
            assert "couldn't verify" in missing and not out.exists()
            assert len(calls) == (6 if compare else 2) and not models, (calls, models)
            assert len([e for e in activity.entries_for_origin("chat:" + session)
                        if e["tool"] == "computer_write_file"]) == 1
            print(json.dumps(dict(provider=provider, response=response, changed=changed,
                                  read_calls=len(calls), writes=1, recovery_model_calls=len(models))), flush=True)


def exercise(provider="offline", binary=None, compare=False):
    credentials = ""
    if provider == "fireworks":
        from app.config import settings
        assert settings.llm_provider == provider and settings.fireworks_api_key and not settings.inference_paused
        credentials = json.dumps([settings.llm_model, settings.fireworks_api_key])
    with tempfile.TemporaryDirectory(prefix="xod-recovery-", ignore_cleanup_errors=True) as tmp:
        folder = Path(tmp) / "project"
        folder.mkdir()
        (folder / "stock.csv").write_text("SKU,status,region,slot\n001,available,north,A\n002,held,north,B\n003,available,south,C")
        (folder / "bins.tsv").write_text("slot\taisle\tbin\nA\t05\t091\nC\t08\t882\nB\t11\t900\nD\t09\t799")
        env = dict(os.environ, XOD_DATA_DIR=tmp, XOD_SPEECH="off", XOD_NO_UPDATE_CHECK="1",
                   PYTHON_KEYRING_BACKEND="keyring.backends.null.Keyring")
        env["XOD_TEST_COMPARE"] = "1" if compare else "0"
        if compare:
            (folder / "stock.csv").write_text("SKU,amount\n001,1.50\n001,1.50\n002,5\n" +
                                               "".join(f"X{i},2.25\n" for i in range(250)))
            (folder / "bins.tsv").write_text("amount\tSKU\n5\t002\n2.75\t001")
        if provider == "underkeel":
            with socket.socket() as sock:
                sock.bind(("127.0.0.1", 0))
                port = sock.getsockname()[1]
            env.update(UNDERKEEL_CPU="1", XOD_UNDERKEEL_PATH=str(Path(binary).resolve(strict=True)),
                       XOD_UNDERKEEL_URL=f"http://127.0.0.1:{port}")

        def invoke(stage, expected):
            result = subprocess.run([sys.executable, "-X", "utf8", SCRIPT, "--child", stage, provider],
                                    env=env, cwd=tmp, text=True, input=credentials if stage == "write" else "", timeout=420)
            assert result.returncode == expected, (stage, result.returncode)

        async def with_engine():
            from app.services.underkeel_engine import underkeel_engine as engine
            from app.services import storage
            storage.init_db()
            try:
                await engine.ensure_running("llama3.2:1b")
                assert engine.ours_running() and (await engine.probe())["execution_path"] == "cpu"
                await asyncio.to_thread(invoke, "write", 73)
                assert engine.restarts == 0
            finally:
                if engine.ours_running():
                    await engine.stop()

        if provider == "underkeel":
            with patch.dict(os.environ, env):
                asyncio.run(with_engine())
        else:
            invoke("write", 73)
        invoke("read", 0)


class Recovery(unittest.TestCase):
    def test_comparison_crash(self):
        exercise(compare=True)

    def test_process_crash(self):
        exercise()


if __name__ == "__main__":
    logging.disable(logging.CRITICAL)
    if sys.argv[1:2] == ["--child"]:
        asyncio.run(child(*sys.argv[2:]))
    elif sys.argv[1:2] == ["--live"]:
        exercise(sys.argv[2], sys.argv[4] if len(sys.argv) == 5 else None)
    else:
        unittest.main()
