"""One user message through normal chat. The test only observes the persisted run."""
import asyncio
from contextlib import closing
import json
from pathlib import Path
import time
import httpx

GOAL = "Spend an hour researching Python packaging, dependency management, virtual environments and lock files across https://packaging.python.org/en/latest/ https://pip.pypa.io/en/stable/ https://docs.astral.sh/uv/"


async def exercise(app,folder):
    from app.services import missions as M,storage
    path = Path(folder)
    path.mkdir(exist_ok=False)
    sid = storage.create_session("Public research")["id"]
    M.start()
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),base_url="http://127.0.0.1") as client:
        async def send(text):
            res = await client.post("/api/chat",json={"session_id":sid,"messages":[{"role":"user","content":text}]})
            res.raise_for_status()
            return [json.loads(s[6:]) for s in res.text.splitlines() if s.startswith("data: ")]
        events = await send(GOAL)
        mid = next(e["id"] for e in events if e["type"]=="chat_work")
        start = time.monotonic()
        count = 0
        while time.monotonic()-start < 4000:
            with closing(M._conn()) as db:
                rec = db.execute("SELECT w.samples,m.started_at,m.state,m.finished_at,m.failure_reason FROM web_watches w JOIN missions m ON m.id=w.mission WHERE w.mission=?", (mid,)).fetchone()
                rows = json.loads(rec["samples"])
            if len(rows)>count:
                with (path/"trace.jsonl").open("a",encoding="utf8") as f:
                    for r in rows[count:]:
                        f.write(json.dumps(r)+"\n")
                        print(len(rows),round(time.monotonic()-start,2),r["url"],r.get("score"),r.get("provider"),r.get("error"),flush=True)
                count = len(rows)
            if rec["state"] in ("done","failed"):
                break
            if (path/"stop").exists():
                await send("Stop")
                raise RuntimeError("Operator stop")
            await asyncio.sleep(1)
        status = (await client.get(f"/api/sessions/{sid}/work/{mid}")).json()
        result = dict(goal=GOAL,elapsed=rec["finished_at"]-rec["started_at"],count=count,
                      state=rec["state"],failure=rec["failure_reason"],reply=status["content"])
        (path/"result.json").write_text(json.dumps(result,indent=2),encoding="utf8")
        print("Terminal",rec["state"],count,result["elapsed"],rec["failure_reason"],flush=True)
        assert rec["state"] == "done" and result["elapsed"]>=3600 and count>3
        assert "Research sources" in str(await send("show research sources"))
        print("PASS one prompt through normal chat, one hour, persisted evidence",flush=True)
