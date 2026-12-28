"""Search through normal XOD chat with real board responses and a bounded set of employers."""
import asyncio
from unittest.mock import patch, AsyncMock
import httpx
from run_job_constraints import tmp
from app import main
from app.services import storage, run_mode, job_hunt, activity

SOURCES = {("ashby",slug) for slug in ("notion","linear","openai","replit","ramp","deel","vanta","zapier","posthog","cohere")}
SOURCES.update({("greenhouse","gitlab"), ("lever","palantir")})


async def run():
    storage.init_db()
    run_mode.desktop_state(True)
    sid = storage.create_session("Public job search")["id"]
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=main.app),base_url="http://127.0.0.1") as client:
        async def ask(query):
            response = await asyncio.wait_for(client.post("/api/chat",json={"session_id":sid,
                "messages":[{"role":"user","content":query}]}),120)
            response.raise_for_status()
            return response.text
        token = activity.origin.set("chat:"+sid)
        try:
            with patch.object(job_hunt,"discover",AsyncMock(return_value=(SOURCES,[]))), \
                 patch.object(job_hunt,"practice_jobs",return_value=[]):
                body = await ask("Find the highest paying remote software engineer jobs requiring at most 5 years of experience")
            result = job_hunt.last()
            assert result and result["boards_checked"] == len(SOURCES) and "Filters applied" in body
            rows = result["jobs"]
            print("Employers checked",len(SOURCES),"matching roles",len(rows),flush=True)
            assert rows, "No verifiable openings on current boards"
            for row in rows[:6]:
                print(row["company"],row["title"],row["workplace"],row.get("required_years"),str(row["pay"])[:90],
                      row.get("url","")[:120],flush=True)
            assert all(r["remote"] and r["pay"] and r["required_years"] is not None and r["required_years"]<=5 for r in rows)
            async def follow(text):
                prior = storage.get_session_messages(sid)
                response = await client.post("/api/chat",json={"session_id":sid,"messages":[
                    {"role":r["role"],"content":r["content"]} for r in prior]+[{"role":"user","content":text}]})
                response.raise_for_status()
                view = job_hunt.last()
                assert view["search_id"] == result["search_id"]
                return view["jobs"]
            level = next(word for word in ("staff","senior","principal","lead","director","manager")
                         if any(word in j["title"].lower() for j in rows))
            filtered = await follow("No "+level+" roles")
            assert [j["id"] for j in filtered] == [j["id"] for j in rows if level not in j["title"].lower()]
            assert len(filtered)<len(rows)
            removed = next(j["id"] for j in rows if level in j["title"].lower())
            assert not job_hunt.card_selection([removed])[1]
            restored = await follow("Reset filters")
            assert [j["id"] for j in restored] == [j["id"] for j in rows]
            print("PASS actual chat narrowing, stale card blocked, reset",len(rows),len(filtered),len(restored))
        finally:
            activity.origin.reset(token)


asyncio.run(run())
