"""Crash at the queue wake-up boundary, then restart against the same SQLite file."""
import asyncio
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))


async def child(mode):
    from app.services import missions as M, task_queue as T
    M._spawn = lambda mid: None
    queue = T.TaskQueue()

    async def plan(prompt):
        return json.dumps({"subtasks": [{"title": "Summary", "instruction": "Summarize the supplied project notes.",
                                         "expected_effects": []}]})

    runner = M.MissionRunner(queue=queue, ask=plan, poll_sec=.01)
    if mode in ("crash", "prepare"):
        mid = M.create_mission("Prepare a project summary.")["id"]
        if mode == "prepare":
            assert await runner._plan(M.get_mission(mid))
            return
    if mode == "crash":
        # An abrupt exit in this disposable subprocess only. No worker runs.
        queue._kick = lambda: os._exit(71)
    else:
        with sqlite3.connect(M.DB) as db:
            mid, = db.execute("SELECT id FROM missions").fetchone()

        if mode.startswith("race"):
            create = queue.create

            def together(*args, **kwargs):
                import time
                root = Path(os.environ["XOD_DATA_DIR"])
                (root / mode).touch()
                deadline = time.monotonic() + 10
                while not all((root / tag).exists() for tag in ("race1", "race2")):
                    assert time.monotonic() < deadline
                    time.sleep(.02)
                return create(*args, **kwargs)
            queue.create = together
        if mode == "retry":
            sub, = M.list_subtasks(mid)
            try:
                runner._dispatch(mid, sub, "Premature retry", [], retry_contract={"outcome_retry": {}})
            except M._DispatchLost:
                pass
            else:
                raise AssertionError("replaced an active task")
            queue._update(sub["task_id"], status="failed")
            queue._kick = lambda: os._exit(72)
            runner._dispatch(mid, sub, "Retry once", [], retry_contract={"outcome_retry": {"kind": "test"}})
            raise AssertionError("retry was not created")

        async def observe(mid, sub):
            assert queue.get(sub["task_id"])["status"] == "queued"
            return None, False

        runner._poll_task = observe
    await asyncio.wait_for(runner.drive(mid), 10)
    assert mode in ("resume", "race1", "race2")


def run():
    with tempfile.TemporaryDirectory() as folder:
        env = dict(os.environ, HOME=folder, USERPROFILE=folder, XOD_DATA_DIR=folder,
                   XOD_NO_UPDATE_CHECK="1", XOD_SPEECH="off",
                   PYTHON_KEYRING_BACKEND="keyring.backends.null.Keyring")
        snapshots = []
        for mode, expected in (("crash", 71), ("resume", 0)):
            rc = subprocess.run([sys.executable, "-B", "-X", "utf8", __file__, mode],
                                env=env, timeout=45).returncode
            assert rc == expected, (mode, rc)
            with sqlite3.connect(Path(folder) / "xod.db") as db:
                ids = db.execute("SELECT id FROM tasks").fetchall()
                link = db.execute("SELECT task_id FROM mission_subtasks").fetchall()
                print(mode, "tasks", ids, "links", link, flush=True)
                snapshots.append((ids, link))
            db.close()
        assert snapshots[0] == snapshots[1]
        ids, link = snapshots[0]
        assert len(ids) == 1 and ids == link
        print("PASS restart kept one queued task and the original mission link")
        cmd = [sys.executable, "-B", "-X", "utf8", __file__]
        assert subprocess.run(cmd + ["retry"], env=env, timeout=45).returncode == 72
        assert subprocess.run(cmd + ["resume"], env=env, timeout=45).returncode == 0
        with sqlite3.connect(Path(folder) / "xod.db") as db:
            task, contract = db.execute("SELECT task_id, contract FROM mission_subtasks").fetchone()
            assert json.loads(contract)["outcome_retry"]["kind"] == "test"
            assert {task, ids[0][0]} == {r[0] for r in db.execute("SELECT id FROM tasks")}
            assert task != ids[0][0]
        db.close()
        print("PASS retry budget and replacement task survived together")
    with tempfile.TemporaryDirectory() as folder:
        env.update(HOME=folder, USERPROFILE=folder, XOD_DATA_DIR=folder)
        assert subprocess.run(cmd + ["prepare"], env=env, timeout=45).returncode == 0
        children = [subprocess.Popen(cmd + [tag], env=env) for tag in ("race1", "race2")]
        assert [p.wait(timeout=45) for p in children] == [0, 0]
        with sqlite3.connect(Path(folder) / "xod.db") as db:
            ids = db.execute("SELECT id FROM tasks").fetchall()
            assert len(ids) == 1 and ids == db.execute("SELECT task_id FROM mission_subtasks").fetchall()
        db.close()
        print("PASS two competing processes dispatched the same step once")


if __name__ == "__main__":
    if len(sys.argv) == 1:
        run()
    else:
        asyncio.run(child(sys.argv[1]))
