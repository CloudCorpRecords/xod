"""One initial chat request. --chicago adds a focus change and a saved evidence lookup."""
import asyncio
from contextlib import closing
import json
from pathlib import Path
import sys
import time
import httpx

GOAL = "Spend an hour researching Python packaging, dependency management, virtual environments and lock files across https://packaging.python.org/en/latest/ https://pip.pypa.io/en/stable/ https://docs.astral.sh/uv/"


async def exercise(app,folder):
    from app.services import missions as M,storage
    path = Path(folder)
    path.mkdir(exist_ok=False)
    sid = storage.create_session("Public research")["id"]
    interrupt = "--interrupt-read" in sys.argv
    if not interrupt:
        M.start()
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),base_url="http://127.0.0.1") as client:
        async def send(text):
            res = await client.post("/api/chat",json={"session_id":sid,"messages":[{"role":"user","content":text}]})
            res.raise_for_status()
            return [json.loads(s[6:]) for s in res.text.splitlines() if s.startswith("data: ")]
        blind = "--discover" in sys.argv
        goal = "Research Python packaging and virtual environments for 3 minutes" if blind else GOAL
        museum = "--chicago" in sys.argv
        if museum:
            blind = True
            goal = "Research museums and art exhibitions in Chicago for 6 minutes"
        if "--open-hour" in sys.argv:
            assert not blind
            goal = "Spend an hour researching open source AI agents for long running tasks with local models"
        comparison = "--compare-live" in sys.argv
        if comparison:
            assert not blind
            goal = ("Compare Firefox and Safari on extensions and bookmarks online."
                    if "--second-pair" in sys.argv else
                    "Can you compare Playwright and Selenium on screenshots and timeouts online?")
        if interrupt:
            from unittest.mock import patch
            with patch.object(M,"_spawn"):
                events = await send(goal)
        else:
            events = await send(goal)
        mid = next(e["id"] for e in events if e["type"]=="chat_work")
        start = time.monotonic()
        if interrupt:
            from interrupted_read import recover
            await recover(mid,path)
        count = 0
        while time.monotonic()-start < (540 if blind else 4000):
            with closing(M._conn()) as db:
                rec = db.execute("SELECT w.samples,m.started_at,m.state,m.finished_at,m.failure_reason FROM web_watches w JOIN missions m ON m.id=w.mission WHERE w.mission=?", (mid,)).fetchone()
                rows = json.loads(rec["samples"])
            if len(rows)>count:
                with (path/"trace.jsonl").open("a",encoding="utf8") as f:
                    for r in rows[count:]:
                        f.write(json.dumps(r)+"\n")
                        print(len(rows),round(time.monotonic()-start,2),r["url"],r.get("score"),r.get("provider"),r.get("error"),flush=True)
                if not count and museum:
                    assert "prioritize" in str(await send("Focus on exhibitions"))
                    print("PASS active steering",flush=True)
                count = len(rows)
            if rec["state"] in ("done","failed"):
                break
            if (path/"stop").exists():
                await send("Stop")
                raise RuntimeError("Operator stop")
            await asyncio.sleep(1)
        status = (await client.get(f"/api/sessions/{sid}/work/{mid}")).json()
        result = dict(goal=goal,elapsed=rec["finished_at"]-rec["started_at"],count=count,
                      state=rec["state"],failure=rec["failure_reason"],reply=status["content"])
        (path/"result.json").write_text(json.dumps(result,indent=2),encoding="utf8")
        print("Terminal",rec["state"],count,result["elapsed"],rec["failure_reason"],flush=True)
        if comparison:
            from app.services import research_comparison as C, web_research as R
            config = R.parse(goal)["comparison"]
            cells = C.matrix(config,rows)
            print("Compared",list(cells),flush=True)
            assert rec["state"]=="done" and len(cells)==4
            for _,_,link,excerpt in cells.values():
                assert "]("+link+")" in result["reply"]
                assert "“"+R.W._plain(excerpt)+"”" in result["reply"]
            assert "Research sources" in str(await send("show research sources"))
            print("PASS four comparison cells with saved passage and URL in chat",flush=True)
            return
        if blind:
            assert rec["state"] == "done" and rows and rows[0].get("seeds")
            hosts = {httpx.URL(row["url"]).host for row in rows if row.get("read_at")}
            assert len(hosts) >= 2, hosts
            if museum:
                import re
                reply = await send("What did you find about museums?")
                answer = "".join(e["content"] for e in reply if e["type"]=="content")
                evidence = [r for r in rows if any(re.search(r"\bmuseums\b",p,re.I)
                            for p in [r.get("passage_text",""),*r.get("support",[])])]
                assert evidence and "No saved passage" not in answer
                cited = [r.get("resolved",r["url"]) for r in evidence if "]("+r.get("resolved",r["url"])+")" in answer]
                assert cited and re.search(r"“[^”]*\bmuseums\b",answer,re.I)
                (path/"lookup.json").write_text(json.dumps({"sources":cited},indent=2),encoding="utf8")
                print("PASS direct museum passage and verified source",len(evidence),flush=True)
            assert "Research sources" in str(await send("show research sources"))
            print("PASS no supplied sites, multiple live domains read",len(hosts),flush=True)
            return
        assert rec["state"] == "done" and result["elapsed"]>=3600 and count>3
        assert "Research sources" in str(await send("show research sources"))
        print("PASS one prompt through normal chat, one hour, persisted evidence",flush=True)
