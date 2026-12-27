"""Kill a child after its actual write but before settlement. No external services."""
import asyncio
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
from unittest.mock import patch, AsyncMock

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
child = "--child" in sys.argv
if not child:
    temp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
    os.environ.update(XOD_DATA_DIR=temp.name, PYTHON_KEYRING_BACKEND="keyring.backends.null.Keyring",
                      XOD_NO_UPDATE_CHECK="1")
root = Path(os.environ["XOD_DATA_DIR"])
from app.services import task_queue as tq, orchestrator as orch, outcomes, activity
from app.agent import tools

WRITE = "computer_write_file"
q = tq.task_queue
q._kick = lambda: None
tq.notify = lambda *a, **kw: None
tq._phone = lambda *a, **kw: None


def payload(key):
    return {"filepath":str(root / (key + ".txt")), "content":"private fixture. Cedar pickup code is 5391. Maple pickup code is 4738."}


async def crash():
    original = tools._execute_tool
    async def dispatch(name, args, workspace):
        if name == WRITE:
            result = await original(name, args, workspace)
            assert result.get("success"), result
        else:
            assert name == "computer_start_job"
            (root / "job-count").write_text("started")
        return {"success":True}
    class Interrupted(BaseException):
        pass

    def terminate(origin, name, args, **kwargs):
        assert kwargs.get("ticket")
        if name == WRITE:
            raise Interrupted()
        os._exit(73)
    with patch.object(tools, "_execute_tool",dispatch), patch.object(outcomes,"settle",terminate):
        # Leave three independent task origins pending in one abruptly terminated child.
        for key in (sys.argv[-1:] if "--single" in sys.argv else sys.argv[-3:]):
            activity.origin.set("task:" + key)
            if key == sys.argv[-1] and "--single" not in sys.argv:
                await tools.execute_tool("computer_start_job", {"command":"fixture","name":"demo"}, reviewed=True)
            else:
                try:
                    await tools.execute_tool(WRITE, payload(key), reviewed=True)
                except Interrupted:
                    if "--single" in sys.argv:
                        os._exit(73)
                    continue
                raise AssertionError("Expected interruption between write and settlement")


async def exercise():
    ids = []
    for i in range(3):
        key = orch.submit("Prepare the requested output " + str(i))["task_id"]
        ids.append(key)
        done, current = orch._item("Review instructions"), orch._item("Prepare output")
        done.update(status="completed", result="Original review", attempts=1)
        current.update(status="in_progress", started_at=time.time(), attempts=1)
        orch.save_plan(key, [done,current], [], bump=True)
    result = subprocess.run([sys.executable,"-B",__file__,"--child",*ids], timeout=90)
    assert result.returncode==73, result.returncode
    good, changed, unknown = ids
    path = Path(payload(good)["filepath"])
    assert path.read_text()==payload(good)["content"]
    altered = Path(payload(changed)["filepath"])
    altered.write_text("user change")
    with outcomes._conn() as db:
        rows = [dict(row) for row in db.execute("SELECT * FROM pending_dispatch")]
        assert len(rows)==3 and "private fixture" not in str(rows) and "fixture" not in str(rows)
    db.close()
    calls = []
    async def reject(name, args, workspace):
        calls.append(name)
        raise AssertionError("Repeated action")
    with patch.object(tools,"_execute_tool",reject), patch.object(orch,"_search_memory_first",AsyncMock(return_value={})):
        for key in ids:
            orch.SCRIPTED[key] = [(WRITE,payload(key))]
            await orch._pool_run(q,key)
            task = q.get(key)
            items,_,_ = orch.load_plan(key)
            print("Recovery",task["status"],[i["status"] for i in items],str(task.get("result"))[:160])
            assert items[0]["status"]=="completed" and items[0]["attempts"]==1
            if key == good:
                assert task["status"]=="done" and items[1]["attempts"]==1
                assert outcomes.history("task:"+key)[-1]["outcome"]==outcomes.CONFIRMED
            else:
                assert task["status"]=="failed" and items[1]["status"]=="blocked"
                assert "uncertain" in task["result"]
    assert not calls and altered.read_text()=="user change" and (root/"job-count").read_text()=="started"
    print("PASS real file recovered, changed destination and uncertain job blocked without redispatch")
    origin = "task:" + good
    data = {"command":"demo","name":"A"}
    ticket, conflict = outcomes.reserve(origin,"computer_start_job",data)
    assert ticket and not conflict
    dup, conflict = outcomes.reserve(origin,"computer_start_job",dict(data,name="B"))
    assert not dup and conflict["outcome"]=="UNKNOWN"
    outcomes.settle(origin,"computer_start_job",data,result={"success":True},ticket=ticket)
    assert not outcomes.recover_dispatches(origin)
    assert outcomes.recover_dispatches(origin, 0)==["computer_start_job"]
    assert not outcomes.recover_dispatches(origin,time.time()+1)
    assert outcomes.guard(origin,WRITE,payload(good))["already_done"]
    path.write_text("later edit")
    assert outcomes.guard(origin,WRITE,payload(good))["outcome"]==outcomes.UNKNOWN
    print("PASS uncertain settled actions block only the interrupted step and later edits survive")
    print("PASS overlapping duplicate rejected and settled ticket cleared")
    token = activity.origin.set("task:workspace-normal")
    try:
        saved = await tools.execute_tool("fs_write_workspace_file",
                {"filepath":"ordinary.txt","content":"normal write"}, active_workspace_path=str(root), reviewed=True)
        assert saved.get("outcome")==outcomes.CONFIRMED, saved
        assert (root/"ordinary.txt").read_text()=="normal write"
        assert not outcomes.recover_dispatches("task:workspace-normal")
        print("PASS workspace-relative write verified at its actual destination")
    finally:
        activity.origin.reset(token)


asyncio.run(crash() if child else exercise())
