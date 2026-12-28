"""Two successive backend processes, one chat. Simulated web and model, real SQLite."""
import asyncio
from contextlib import closing
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
from unittest.mock import AsyncMock,patch


async def backend(first):
    sys.path.insert(0,str(Path(__file__).resolve().parents[2]))
    root=Path(os.environ["XOD_DATA_DIR"])
    assert (root/"restart-test").exists()
    from app import paths
    paths.DEV_ENV_PATH=root/"absent.env"
    from app.services import storage,chat_work,missions as M,web_watch as W,web_research as R
    storage.init_db()
    urls=["https://one.example/docs/","https://two.example/guide/"]
    goal="Spend an hour researching glass recycling across "+" ".join(urls)
    record=root/"checkpoint.json"
    reads=[]
    def snapshot(mid):
        with closing(M._conn()) as db:
            r=db.execute("""SELECT samples,token,due,started_at,reply,session,finished
                            FROM web_watches w JOIN missions m ON m.id=w.mission
                            JOIN chat_work c ON c.mission=m.id WHERE m.id=?""",(mid,)).fetchone()
            return dict(r)
    async def observe(url,*,research):
        assert research
        reads.append(url)
        if first and len(reads)==2:
            point=snapshot(mid)
            assert reads==urls and point["token"] and len(json.loads(point["samples"]))==1
            record.write_text(json.dumps(dict(mid=mid,**point)))
            os._exit(73)
        assert url==urls[0 if first else 1],reads
        return dict(title="First" if first else "Second",links=[],
                    paragraphs=["Glass recycling saves energy." if first else "Glass recycling conserves sand."])
    with patch.object(W,"observe",observe),patch.object(R,"choose",AsyncMock(return_value=dict(passage=1,next=0))):
        if first:
            sid=storage.create_session()["id"]
            turn=storage.add_message(sid,"user",goal)["id"]
            mid=chat_work.start(sid,turn,goal,None,chat_work.classify(goal))
        else:
            point=json.loads(record.read_text())
            mid=point["mid"]
            before=snapshot(mid)
            assert before["due"]-time.time()>180 and before["token"]==point["token"]
        started=time.monotonic()
        M.start()
        for _ in range(160):
            await asyncio.sleep(.1)
            end=snapshot(mid)
            if end["finished"]:
                break
        else:
            raise AssertionError("Background driver did not resume")
        assert not first and reads==urls[1:]
        assert all(end[k]==point[k] for k in ["reply","session","started_at"])
        rows=json.loads(end["samples"])
        assert rows[:1]==json.loads(point["samples"]) and [r["url"] for r in rows]==urls
        assert M.get_mission(mid)["state"]=="done" and not end["token"]
        with closing(M._conn()) as db:
            messages=db.execute("SELECT role,content FROM messages WHERE session_id=?",(end["session"],)).fetchall()
        assert len(messages)==2
        answer=next(m["content"] for m in messages if m["role"]=="assistant")
        assert all(s in answer for s in [*urls,"saves energy","conserves sand","ended early"])
        print("PASS second backend completed original chat without duplicating saved page, prompt or reply",
              round(time.monotonic()-started,2),"seconds from driver start")


if __name__=="__main__":
    if len(sys.argv)>1:
        asyncio.run(backend(sys.argv[1]=="first"))
    else:
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            (Path(tmp)/"restart-test").touch()
            env=dict(os.environ,XOD_DATA_DIR=tmp,XOD_NO_UPDATE_CHECK="1",XOD_SPEECH="off",
                     PYTHON_KEYRING_BACKEND="keyring.backends.null.Keyring")
            for phase,expected in [("first",73),("second",0)]:
                proc=subprocess.run([sys.executable,"-B","-X","utf8",__file__,phase],env=env,timeout=60)
                assert proc.returncode==expected,(phase,proc.returncode)
