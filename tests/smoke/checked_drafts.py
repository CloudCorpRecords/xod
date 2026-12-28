"""One simulated board, real local HTTPS form reads, persisted chat and queue."""
import asyncio
import socket
import tempfile
from unittest.mock import patch
from app.agent import jobs
from app.services import activity, browser_sandbox as bs, chat_work, job_hunt, job_inspection, missions, storage, web_watch
from job_loopback import open_browser


async def prepare(chat, rows, pin):
    sid = storage.create_session("Read before drafting")["id"]
    token = activity.origin.set("chat:"+sid)
    try:
        key = "d"*32
        postings = [dict(row,title="Job application",id=f"{key}_j{i}") for i,row in enumerate(rows,1)]
        postings.insert(1,dict(postings[0],id=key+"_j3",url=rows[0]["url"]+"-missing"))
        view = dict(search_id=key, jobs=postings)
        job_hunt.save_view(view)
        storage.add_message(sid,"assistant","Three postings\n\n"+jobs.MARK)
        allowed = {p["url"] for p in postings}
        async def read(url, *, form):
            assert url in allowed
            if url.endswith("-missing"):
                raise TimeoutError()
            with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as root:
                with socket.socket() as sock:
                    sock.bind(("127.0.0.1",0))
                    sb = bs.BrowserSandboxService(port=sock.getsockname()[1],data_dir=root)
                try:
                    await open_browser(sb,pin)
                    return await job_inspection.inspect(sb,form)
                finally:
                    await asyncio.to_thread(sb.close)
        with patch.object(job_inspection,"supported",allowed.__contains__),patch.object(web_watch,"observe",read):
            missions.start()
            events = await chat("What do I need to apply to the first three?",sid)
            mid = next(e["id"] for e in events if e["type"]=="chat_work")
            async with asyncio.timeout(120):
                while not (status:=chat_work.sync(mid,sid))["finished"]:
                    await asyncio.sleep(.2)
            assert "Found 2 matching" in status["content"],status
            assert job_inspection.draft_route("draft 2").get("error")
            assert job_inspection.draft_route("draft them").get("error")
            assert job_inspection.draft_route("draft 1 and 2").get("error")
            assert not job_inspection.draft_route("Do not draft them")
            choice = job_inspection.draft_route("Draft #1 and #3")
            assert [t["url"] for t in choice["targets"]] == [row["url"] for row in rows]
            assert not job_inspection.resolve(dict(view,jobs=postings[:2]),choice["targets"])
            assert not job_inspection.resolve(dict(view,jobs=[dict(p,url=p["url"]+"new") for p in postings]),choice["targets"])
            print("PASS application inspection, failed row skipped, stale and ambiguous selections blocked")
            from app.services.task_queue import task_queue
            rejected = await chat("Draft 1 and 2",sid)
            assert "No drafts started" in str(rejected) and not task_queue.list(), rejected
            changed = dict(view,jobs=postings[:1])
            job_hunt.save_view(changed)
            assert not await jobs.apply([dict(postings[-1],_checked_session=sid)],request="Draft it")
            assert not task_queue.list()
            job_hunt.save_view(view)
            print("PASS invalid chat selection, transaction-time stale row rolled back")
            missing = await chat("Draft the verified ones",sid)
            assert job_inspection.MISSING in str(missing) and not task_queue.list(), missing
            events = await chat("Draft the verified ones using my earlier chats",sid)
            assert jobs.MARK not in str(events)
            print("PASS explicit prior chat request and no expansion to other jobs")
            return events
    finally:
        activity.origin.reset(token)
