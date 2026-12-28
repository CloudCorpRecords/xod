"""Two real backend processes share only a disposable workspace and SQLite DB."""
import asyncio
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
from unittest.mock import patch

if len(sys.argv) == 1:
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        for phase in ("start","restart"):
            subprocess.run([sys.executable,"-B","-X","utf8",__file__,tmp,phase],timeout=120,check=True)
    sys.exit(0)

root = Path(sys.argv[1])
os.environ.update(XOD_DATA_DIR=str(root/"db"), XOD_SPEECH="off", XOD_NO_UPDATE_CHECK="1",
                  PYTHON_KEYRING_BACKEND="keyring.backends.null.Keyring")
sys.path.insert(0,str(Path(__file__).resolve().parents[2]))
import httpx
from app import paths
paths.DEV_ENV_PATH = root/"absent.env"
from app import main
from app.services import chat_work, missions, storage, run_mode, llm


async def run():
    storage.init_db()
    run_mode.desktop_state(True)
    workspace = root/"work"
    marker = root/"resume.json"
    sid = None
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=main.app),
                                 base_url="http://127.0.0.1") as client:
        async def send(prompt):
            res = await client.post("/api/chat",json={"session_id":sid,"active_workspace_path":str(workspace),
                                    "messages":[{"role":"user","content":prompt}]})
            res.raise_for_status()
            return [json.loads(line[6:]) for line in res.text.splitlines() if line.startswith("data: ")]
        if sys.argv[2] == "start":
            workspace.mkdir()
            (workspace/"north.md").write_text("Harbor allows returns for 28 days.")
            (workspace/"south.md").write_text("Linden accepts returns for 14 days.")
            # Delay first dispatch to place a hold deterministically before planning.
            with patch.object(missions,"_spawn"):
                events = await send("Compare north.md and south.md. Which store has the longer return window and how long is each?")
                sid = events[0]["session_id"]
                mid = next(e["id"] for e in events if e["type"]=="chat_work")
                await send("Please pause it.")
                assert missions.get_mission(mid)["held"]
                marker.write_text(json.dumps([sid,mid,os.getpid()]))
                print("PASS held in the originating chat",flush=True)
            return
        sid,mid,previous = json.loads(marker.read_text())
        assert previous != os.getpid()
        chat_work.recover()
        await missions.runner.drive(mid)
        assert mid not in missions._missions_needing_drive() and not missions.list_subtasks(mid)
        assert "On hold" in str(await send("How is it going?"))
        (workspace/"south.md").write_text("Linden accepts returns for 45 days.")
        with patch.object(llm.llm_service,"chat_completion",side_effect=AssertionError("Unexpected inference")):
            await send("Resume it")
            async with asyncio.timeout(65):
                while mid in missions._driving:
                    await asyncio.sleep(.15)
            result = chat_work.sync(mid,sid)
            assert result["state"]=="done" and all(s in result["content"] for s in ("45","28","Linden")),result
            assert "14 days" not in result["content"]
            await missions.runner.drive(mid)
            history = storage.get_session_messages(sid)
            assert sum("45 days" in m["content"] for m in history)==1,history
            print("PASS fresh process, changed source, resumed once, updated original reply",flush=True)


asyncio.run(run())
