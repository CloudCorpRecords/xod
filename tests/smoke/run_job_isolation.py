"""No external requests. Two chats, overlapping row numbers, stale cards and profile handoff."""
import asyncio
from unittest.mock import AsyncMock, patch
import httpx
from run_job_constraints import listing, batch
from app import main
from app.agent import jobs
from app.services import storage, activity, job_hunt, run_mode


async def run():
    storage.init_db()
    run_mode.desktop_state(True)
    a,b = [storage.create_session(label)["id"] for label in ("A","B")]
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=main.app),base_url="http://127.0.0.1") as client:
        async def search(sid,company):
            row = dict(listing(batch(3)[1]),company=company,title="Python Developer")
            with patch.object(job_hunt,"discover",AsyncMock(return_value=({("board","demo")},[]))), \
                 patch.object(job_hunt,"fetch_board",AsyncMock(return_value=[row])), \
                 patch.object(job_hunt,"practice_jobs",return_value=[]):
                res = await client.post("/api/chat", json={"session_id":sid,
                    "messages":[{"role":"user","content":"Find Python developer jobs"}]})
                assert company in res.text, res.text[:200]
            return view(sid)["jobs"][0]["id"]
        def view(sid):
            token=activity.origin.set("chat:"+sid)
            try:
                return job_hunt.last()
            finally:
                activity.origin.reset(token)
        async def click(*ids):
            result = await client.post("/api/jobs/apply",json={"ids":list(ids)})
            result.raise_for_status()
            return result.json()
        first = await search(a,"Alpine")
        second = await search(b,"Bayview")
        assert first != second and not view("unknown")
        for sid,company in ((a,"Alpine"),(b,"Bayview")):
            assert jobs.pick(view(sid),"apply to 1")[0]["company"]==company
        with patch.object(jobs,"apply",AsyncMock(return_value=[])) as dispatch:
            with patch.object(jobs,"profile_status",return_value=dict(ready=False,missing=["email"])):
                assert (await click(first))["needs_profile"]
                assert view(a)["pending_ids"] == [first] and not view(b)["pending_ids"]
            with patch.object(jobs,"profile_status",return_value=dict(ready=True)):
                for ids in ([first,second],[first,first],["j1"],[first,"missing"]):
                    assert not (await click(*ids))["ok"]
                dispatch.assert_not_called()
                assert (await click(first))["ok"]
                assert dispatch.await_args.args[0][0]["company"] == "Alpine"
                assert not view(a)["pending_ids"]
                await search(a,"Canyon")
                assert not (await click(first))["ok"]
                storage.delete_session(b)
                assert not view(b) and not (await click(second))["ok"]
                assert dispatch.await_count == 1
    from app.services.task_queue import TaskQueue
    queues = [TaskQueue(), TaskQueue()]
    row = view(a)["jobs"][0]
    with patch.object(TaskQueue,"_kick"):
        tasks = await asyncio.gather(*[asyncio.to_thread(jobs._enqueue_application, q, row, "Synthetic draft", "Test")
                                       for q in queues])
        assert tasks[0][0]["id"] == tasks[1][0]["id"] and sum(int(r) for _,r in tasks)==1
        again, reused = jobs._enqueue_application(TaskQueue(), row, "Synthetic draft", "Test")
        assert reused and again["id"] == tasks[0][0]["id"]
    print("PASS concurrent attempts and new queue instance returned one task")
    print("PASS isolated chat rows and pending profile, stale mixed duplicate and deleted cards rejected")


asyncio.run(run())
