"""Real task and mission storage. A replaced project must not inherit a running job."""
import asyncio
from pathlib import Path
import os
import sys
import tempfile
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
os.environ.update(XOD_DATA_DIR=tmp.name, XOD_NO_UPDATE_CHECK="1", XOD_SPEECH="off",
                  PYTHON_KEYRING_BACKEND="keyring.backends.null.Keyring")
import httpx
from app import main
from app.agent.researcher import AgenticResearcher
from app.services import missions, storage, task_queue as tq


async def test():
    storage.init_db()
    folder = Path(tmp.name) / "selected"
    folder.mkdir()
    queue = tq.task_queue
    queue._kick = lambda: None
    missions._spawn = lambda _: None
    seen = []

    async def inspect(self, messages, active_workspace_path=None, **kw):
        seen.append(active_workspace_path)
        yield {"type": "content", "content": "OK"}

    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=main.app), base_url="http://127.0.0.1") as client:
        for endpoint, field in (("/api/tasks", "request"), ("/api/orchestrator/tasks", "request"),
                                ("/api/missions", "goal")):
            bad = await client.post(endpoint, json={field: "Check these exports", "active_workspace_path": "relative"})
            assert bad.status_code == 400, (endpoint, bad.status_code)
        task = (await client.post("/api/tasks", json={"request": "Check the tables",
                "active_workspace_path": str(folder)})).json()["task"]
        old = (await client.post("/api/tasks", json={"request": "Unscoped job"})).json()["task"]
        project = (await client.post("/api/missions", json={"goal": "Find the slowest site",
                   "active_workspace_path": str(folder)})).json()["mission"]
        assert "workspace_json" not in project and "workspace_json" not in task
    mid = project["id"]
    c = missions._conn()
    try:
        with c:
            c.execute("UPDATE missions SET state='running' WHERE id=?", (mid,))
            for idx in range(2):
                c.execute("INSERT INTO mission_subtasks(id,mission_id,idx,title,instruction,status) "
                          "VALUES(?,?,?,?,?,'pending')", (f"step{idx}", mid, idx, "Check", "Check these files"))
    finally:
        c.close()
    runner = missions.MissionRunner(queue=queue)
    first, second = missions.list_subtasks(mid)
    one = runner._dispatch(mid, first, first["instruction"], [])
    with patch.object(AgenticResearcher, "run_research_stream", inspect):
        for t in (task, old, one):
            assert (await queue._stream(t["id"], "check", 0))[0] == "OK"
        assert seen == [str(folder.resolve()), None, str(folder.resolve())], seen
        print("PASS default and selected task scopes, inherited mission folder and invalid requests")
        from app.services import workers
        tree = {"reader": {"parent_id": "coordinator"},
                "coordinator": {"role": "coordinator", "parent_id": one["id"]}}
        with patch.object(workers, "get", tree.get):
            async for _ in workers._default_agent("Check these files", "reader"):
                pass
        assert seen[-1] == str(folder.resolve()) and len(seen) == 4
        print("PASS coordinator worker inherited original task folder")
        folder.rename(folder.with_name("original"))
        folder.mkdir()
        two = runner._dispatch(mid, second, second["instruction"], [])
        for t in (task, one, two):
            try:
                await queue._stream(t["id"], "check", 0)
            except ValueError as exc:
                assert "original project folder" in str(exc)
            else:
                raise AssertionError("rebound task to new folder")
        assert len(seen) == 4
        print("PASS replacement blocked before inference on old tasks and newly dispatched child")


asyncio.run(test())
