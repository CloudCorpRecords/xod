"""Run an elapsed-time watch through normal chat. Repeat with same folder after exit 75."""
import asyncio
import json
import os
from pathlib import Path
import sys
import time
from contextlib import closing

import httpx

root = Path(sys.argv[1]).resolve()
root.mkdir(parents=True, exist_ok=True)
os.environ.update(XOD_DATA_DIR=str(root / "data"), XOD_NO_UPDATE_CHECK="1", XOD_SPEECH="off",
                  PYTHON_KEYRING_BACKEND="keyring.backends.null.Keyring")
sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from app import paths
paths.DEV_ENV_PATH = root / "absent.env"
from app import main
from app.services import storage, run_mode, missions as M, chat_work

goal = sys.argv[2] if len(sys.argv) > 2 else "Watch Hacker News and GitHub Trending every five minutes for an hour and tell me what changes."


async def exercise():
    storage.init_db()
    run_mode.desktop_state(True)
    record = root / "run.json"
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=main.app), base_url="http://127.0.0.1") as client:
        if record.exists():
            sid, mid = json.loads(record.read_text())
        else:
            assert chat_work.classify(goal).get("web_watch")
            res = await client.post("/api/chat", json={"messages":[{"role":"user","content":goal}]})
            events = [json.loads(s[6:]) for s in res.text.splitlines() if s.startswith("data: ")]
            sid = events[0]["session_id"]
            mid = next(e["id"] for e in events if e["type"] == "chat_work")
            record.write_text(json.dumps([sid,mid]))
        print("Process", os.getpid(), "watching", mid, flush=True)
        M.start()
        previous = -1
        while True:
            m = M.get_mission(mid)
            assert time.time() - m["created_at"] < 4000
            with closing(M._conn()) as db:
                rows = json.loads(db.execute("SELECT samples FROM web_watches WHERE mission=?", (mid,)).fetchone()[0])
            assert len({(r["url"],r["round"]) for r in rows}) == len(rows)
            if previous != len(rows) or m["state"] in ("done","failed"):
                previous = len(rows)
                progress = (await client.get(f"/api/sessions/{sid}/work/{mid}")).json()
                print(time.ctime(),len(rows),m["state"],[(r["round"],r.get("error",len(r.get("titles",[])))) for r in rows[-2:]],flush=True)
                (root/"progress.md").write_text(progress["content"],encoding="utf8")
                (root/"samples.json").write_text(json.dumps(rows,indent=2),encoding="utf8")
                if progress["finished"]:
                    history = storage.get_session_messages(sid)
                    assert len(history) == 2 and history[-1]["content"] == progress["content"]
                    assert m["state"] == "done"
                    spec = m["plan"]["web_watch"]
                    assert len(rows) == spec["rounds"]*len(spec["urls"])
                    assert rows[-1]["at"] - m["started_at"] >= (spec["rounds"]-1)*spec["interval"]
                    assert all("titles" in r for r in rows)
                    print("PASS completed from one chat turn", flush=True)
                    return 0
            marker = root / "restarted"
            if len(rows) >= 14 and not marker.exists() and mid not in M._driving:
                marker.write_text(str(os.getpid()))
                return 75
            await asyncio.sleep(2)


sys.exit(asyncio.run(exercise()))
