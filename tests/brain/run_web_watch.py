"""No-network tests for timing, ambiguous instructions, cancellation and browser loss."""
import asyncio
import json
import os
from pathlib import Path
import sys
import tempfile
from contextlib import closing
from unittest.mock import patch

tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
os.environ.update(XOD_DATA_DIR=tmp.name, XOD_NO_UPDATE_CHECK="1", XOD_SPEECH="off",
                  PYTHON_KEYRING_BACKEND="keyring.backends.null.Keyring")
sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from app import paths
paths.DEV_ENV_PATH = Path(tmp.name) / "absent.env"

from app.services import storage, chat_work, missions as M, web_watch as W


async def main():
    storage.init_db()
    for bad in ("How could I watch Hacker News for an hour?", "Monitor Hacker News for 20 hours every minute",
                "Watch Hacker News for 1 hour and email me", "Watch for the next hour",
                "Watch Hacker News for 30 minutes every 0 minutes", "Check GitHub Trending for 200 hours",
                "Monitor headlines on https://127.0.0.1/ for an hour", "Monitor https://example.org/ for an hour",
                "Watch headlines on https://example.org/logout for 1 hour",
                "Track headlines on https://me:password@example.org for 1 hour",
                "Watch headlines on https://example.org/?token=secret for 1 hour"):
        assert W.parse(bad) is None, bad
    assert W.parse("Watch headlines on https://example.org/news for 20 minutes every 10 minutes")["rounds"] == 3
    assert W.parse("For the next hour, monitor Hacker News and Lobsters every five minutes")["rounds"] == 13
    print("PASS bounded duration and source validation")

    async def create():
        sid = storage.create_session()["id"]
        goal = "Watch Hacker News for 2 minutes every minute"
        turn = storage.add_message(sid,"user",goal)["id"]
        with patch.object(M,"_spawn"):
            mid = chat_work.start(sid,turn,goal,None,chat_work.classify(goal))
        assert await M.runner._plan(M.get_mission(mid))
        return sid, M.get_mission(mid)

    def samples(mid):
        with closing(M._conn()) as db:
            return json.loads(db.execute("SELECT samples FROM web_watches WHERE mission=?", (mid,)).fetchone()[0])

    sid, m = await create()
    mid, clock = m["id"], m["started_at"]
    reads = []
    async def read(url):
        reads.append(url)
        await asyncio.sleep(.01)
        if len(reads) == 2:
            raise TimeoutError()
        return ["First heading" if len(reads) == 1 else "<img src=x>"]
    with patch.object(W, "observe", read):
        await chat_work.followup(sid,"unused","pause")
        assert mid not in M._missions_needing_drive()
        assert not await W.tick(m, lambda:clock)
        assert not reads and not samples(mid)
        with patch.object(M,"_spawn"):
            await chat_work.followup(sid,"unused","resume")
        assert mid in M._missions_needing_drive()
        print("PASS held watch rejects stale read and resumes when requested")
        await asyncio.gather(W.tick(m,lambda:clock), W.tick(m,lambda:clock))
        assert len(reads) == 1 and len(samples(mid)) == 1
        assert mid not in M._missions_needing_drive()
        assert not await W.tick(m, lambda:clock+59)
        assert not await W.tick(m, lambda:clock+60)
        assert await W.tick(m, lambda:clock+120)
        await M.MissionRunner().drive(mid)
        result = chat_work.sync(mid,sid)
        assert result["state"] == "done" and "Verified 2 of 3" in result["content"]
        assert "<img" not in result["content"] and "&lt;img" in result["content"]
        assert M.get_mission(mid)["subtasks"][0]["verified_status"] != "verified"
        history = await chat_work.followup(sid,"unused","Show the page checks")
        assert "No verified reading" in history and len(reads) == 3
        assert await chat_work.followup(storage.create_session()["id"], "unused","Show the page checks") is None
    print("PASS one reader across concurrent drivers, timeout, restart, timeline and isolation")
    sid,m = await create()
    mid,clock = m["id"],m["started_at"]
    with patch.object(W,"observe",read):
        assert await W.tick(m,lambda:clock+240)
    await M.MissionRunner().drive(mid)
    assert M.get_mission(mid)["state"] == "failed" and len(reads) == 3
    assert all(r["error"]=="missed interval" for r in samples(mid))
    print("PASS expired readings are not backfilled")
    sid,m = await create()
    mid = m["id"]
    started, release = asyncio.Event(), asyncio.Event()
    async def slow(_):
        started.set()
        await release.wait()
        return ["too late"]
    with patch.object(W,"observe",slow):
        work = asyncio.create_task(W.tick(m))
        await asyncio.wait_for(started.wait(), 3)
        reply = await chat_work.followup(sid,storage.add_message(sid,"user","Cancel the task")["id"],"Cancel the task")
        assert reply and M.get_mission(mid)["state"]=="failed"
        release.set()
        assert not await work
    assert not samples(mid) and mid not in M._missions_needing_drive()
    print("PASS stopped while browser active, ignored late receipt")
    sid,m = await create()
    started.clear()
    release.clear()
    with patch.object(W,"observe",slow):
        work = asyncio.create_task(W.tick(m))
        await asyncio.wait_for(started.wait(), 3)
        storage.delete_session(sid)
        release.set()
        assert not await work
    assert not M.get_mission(m["id"]) and m["id"] not in M._missions_needing_drive()
    print("PASS deleting the originating chat retires active watches")

    import psutil
    sid,m = await create()
    mid=m["id"]
    started.clear()
    release.clear()
    with patch.object(W,"observe",slow):
        work = asyncio.create_task(W.tick(m))
        await asyncio.wait_for(started.wait(),3)
        assert mid not in M._missions_needing_drive()
        with patch.object(psutil,"Process",side_effect=psutil.AccessDenied()):
            assert mid not in M._missions_needing_drive()
            assert len(W._claim_token())==32
        work.cancel()
        try:
            await work
        except asyncio.CancelledError:
            pass
        else:
            raise AssertionError("Cancellation swallowed")
    assert mid in M._missions_needing_drive() and not samples(mid)
    print("PASS live and inaccessible readers protected, cancelled read immediately retryable")

    def replace(token):
        with closing(M._conn()) as db, db:
            db.execute("UPDATE web_watches SET token=?, due=? WHERE mission=?",
                       (token,m["started_at"]+240,mid))
    replace("legacy")
    assert mid not in M._missions_needing_drive()
    replace("read:broken")
    assert mid not in M._missions_needing_drive()
    parts=W._claim_token().split(":")
    parts[2]=str(float(parts[2])-60)
    replace(":".join(parts))
    await chat_work.followup(sid,"unused","pause")
    assert mid not in M._missions_needing_drive()
    with patch.object(M,"_spawn"):
        await chat_work.followup(sid,"unused","resume")
    assert mid in M._missions_needing_drive()
    print("PASS legacy lease preserved and PID reuse recovered without bypassing a hold")

    started.clear()
    with patch.object(W,"observe",slow):
        work=asyncio.create_task(W.tick(m))
        await asyncio.wait_for(started.wait(),3)
        replace(W._claim_token())
        work.cancel()
        await asyncio.gather(work,return_exceptions=True)
    assert mid not in M._missions_needing_drive() and not samples(mid)
    print("PASS cancelled old reader cannot release a newer claim")

    import threading
    for stage in ("_claim_page","_save_page"):
        sid,m=await create()
        mid=m["id"]
        entered=threading.Event()
        unblock=threading.Event()
        original=getattr(W,stage)
        def slow_io(*args):
            entered.set()
            assert unblock.wait(4)
            return original(*args)
        async def read_page(*args,**kwargs):
            return ["A local test headline"]
        with patch.object(W,stage,slow_io),patch.object(W,"observe",read_page):
            work=asyncio.create_task(W.tick(m))
            assert await asyncio.to_thread(entered.wait,3)
            work.cancel()
            await asyncio.sleep(.02)
            assert not work.done()
            unblock.set()
            result,=await asyncio.gather(work,return_exceptions=True)
            assert isinstance(result,asyncio.CancelledError)
        with closing(M._conn()) as db:
            token,raw=db.execute("SELECT token,samples FROM web_watches WHERE mission=?",(mid,)).fetchone()
        assert token is None and len(json.loads(raw))==int(stage=="_save_page")
    print("PASS cancellation during claim and save drains writes without leaking leases")


if __name__ == "__main__":
    asyncio.run(main())
