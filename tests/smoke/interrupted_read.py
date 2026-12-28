"""Crash only this test's disposable reader, after it owns a page but before any I/O."""
import asyncio
from contextlib import closing
import json
import os
from pathlib import Path
import sys
import time


async def abandon():
    sys.path.insert(0,str(Path(__file__).resolve().parents[2]))
    assert os.environ.get("XOD_DATA_DIR") and sys.argv[2]==os.environ["XOD_DATA_DIR"]
    from app.services import missions as M, web_watch as W
    from unittest.mock import patch
    async def interrupted(*args):
        print("CLAIMED",flush=True)
        if sys.stdin.readline().strip()=="exit":
            os._exit(73)
        raise RuntimeError("Lost test supervisor")
    with patch.object(W,"_read_claim",interrupted):
        await W.tick(M.get_mission(sys.argv[1]))


async def recover(mid,path):
    from app.services import missions as M
    def saved():
        with closing(M._conn()) as db:
            return db.execute("""SELECT samples,token,due,started_at FROM web_watches w
                                JOIN missions m ON w.mission=m.id WHERE m.id=?""",(mid,)).fetchone()
    await M.runner.drive(mid)
    before = saved()
    assert len(json.loads(before["samples"]))==1 and not before["token"]
    child = await asyncio.create_subprocess_exec(
        sys.executable,"-B","-X","utf8",str(Path(__file__).resolve()),mid,os.environ["XOD_DATA_DIR"],
        stdin=asyncio.subprocess.PIPE,stdout=asyncio.subprocess.PIPE)
    try:
        assert (await asyncio.wait_for(child.stdout.readline(),40)).strip()==b"CLAIMED"
        claimed = saved()
        assert claimed["token"].startswith(f"read:{child.pid}:")
        assert mid not in M._missions_needing_drive() and saved()["token"]==claimed["token"]
        child.stdin.write(b"exit\n")
        await child.stdin.drain()
        assert await asyncio.wait_for(child.wait(),10)==73
    finally:
        if child.returncode is None:
            child.kill()
            await child.wait()
    started = time.time()
    assert claimed["due"]-started>200
    assert mid in M._missions_needing_drive()
    after = saved()
    assert after["samples"]==before["samples"] and after["started_at"]==before["started_at"]
    assert not after["token"] and not after["due"]
    result = dict(recovered_seconds=round(time.time()-started,3),
                  lease_remaining=round(claimed["due"]-started,3),saved=len(json.loads(after["samples"])))
    (path/"recovery.json").write_text(json.dumps(result))
    print("PASS live owner protected, dead owner recovered with original evidence and clock",result,flush=True)
    M.start()


if __name__=="__main__":
    asyncio.run(abandon())
