"""Recover form inspections from SQLite and prove that unsupported destinations stay untouched."""
import asyncio
import json
from contextlib import closing
from unittest.mock import patch
from run_job_constraints import tmp
from app.agent import jobs
from app.services import activity, chat_work, job_hunt, job_inspection, missions as M, storage, web_watch


async def run():
    storage.init_db()
    sid = storage.create_session()["id"]
    activity.origin.set("chat:"+sid)
    url = "https://job-boards.greenhouse.io/company/jobs/"
    listings = [{"url":url+str(i),"company":"Example","title":"Software Engineer"} for i in range(4)]
    listings[-1]["url"] = "https://example.org/apply"
    for n, listing in enumerate(listings,1):
        listing["id"] = "a"*32 + f"_j{n}"
    view = {"search_id":"a"*32,"jobs":listings}
    job_hunt.save_view(view)
    storage.add_message(sid,"assistant","Results\n\n"+jobs.MARK)
    query = "What do I need to apply to the first four?"
    route = job_inspection.route(query,sid)
    assert route["forms"] == listings
    assert job_inspection.route("Check the forms for the top 11",sid)["error"]
    assert job_inspection.route("Check the application forms for the top 3 and tell me what they require",sid)["forms"] == listings[:3]
    assert job_inspection.route("Are the top two still open?",sid)["forms"] == listings[:2]
    assert not job_inspection.route("Check the forms and submit them",sid)
    assert not job_inspection.route(query,storage.create_session()["id"])
    for prompt in [query,"Should I apply to 1 and 2?","Which ones should I apply for?"]:
        assert jobs.route(prompt,[{"role":"assistant","content":jobs.MARK},{"role":"user","content":prompt}]) is None
    assert not job_inspection.supported(url+"12?token=abc")
    assert not job_inspection.supported("https://job-boards.greenhouse.io.example.org/company/jobs/12")
    assert not job_inspection.supported("https://jobs.ashbyhq.com/company/logout")
    score = job_hunt.title_matcher("Software Engineer", [])
    assert score("Software Engineer, Mobile") == 1 and not score("Manager, Software Engineering")
    print("PASS questions, chat scope, role boundaries and supported destinations")
    turn = storage.add_message(sid,"user",query)["id"]
    job_hunt.save_view(dict(view, jobs=listings[1:]))
    with patch.object(M,"_spawn"):
        try:
            chat_work.start(sid, turn, query, None, route)
        except ValueError as exc:
            assert "changed" in str(exc)
        else:
            raise AssertionError("Started from stale selection")
        job_hunt.save_view(view)
        mid = chat_work.start(sid,turn,query,None,route)
        assert await M.runner._plan(M.get_mission(mid))
    calls = []
    async def read(dest, *, form):
        assert dest == form["url"]
        calls.append(dest)
        await asyncio.sleep(.05)
        if dest.endswith("1"):
            raise TimeoutError()
        return {"count":12,"upload":True,"required":["Name","<img src=x>"]}
    with patch.object(web_watch,"observe",read):
        await asyncio.gather(M.MissionRunner().drive(mid), M.MissionRunner().drive(mid))
        assert calls == [url+"0"]
        await chat_work.followup(sid,"unused","pause")
        await M.MissionRunner().drive(mid)
        assert calls == [url+"0"]
        with patch.object(M,"_spawn"):
            ref = []
            reply = await chat_work.followup(sid,"unused","resume",events=ref)
            storage.add_message(sid,"assistant",reply,tool_events=ref)
        for _ in range(3):
            await M.MissionRunner().drive(mid)
        status = chat_work.sync(mid,sid)
        print(status)
        assert status["state"] == "done" and "Found 2 matching" in status["content"]
        assert status["content"].count("Unverified") == 2 and "<img" not in status["content"]
        assert calls == [url+str(i) for i in range(3)]
        assert not await chat_work.followup(sid,"unused","show the page checks")
        with closing(M._conn()) as db:
            assert len(json.loads(db.execute("SELECT samples FROM web_watches WHERE mission=?", (mid,)).fetchone()[0])) == 4
    command = "draft the verified ones"
    choice = job_inspection.draft_route(command)
    assert [t["id"] for t in choice["targets"]] == [listings[i]["id"] for i in (0,2)]
    other = storage.create_session()["id"]
    storage.add_message(other,"assistant",reply,tool_events=ref)
    token = activity.origin.set("chat:"+other)
    assert job_inspection.draft_route(command).get("error")
    activity.origin.reset(token)
    storage.add_message(sid,"assistant","A new topic")
    assert job_inspection.draft_route(command).get("error")
    print("PASS persisted resume reference, original row numbers, unrelated chat and topic rejected")
    print("PASS stale search, concurrent workers, pause, restart, timeout, unsupported host, partial results")


asyncio.run(run())
