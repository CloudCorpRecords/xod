"""Seed a disposable task with a fixed plan, then leave execution to a fresh process."""
import asyncio
import os
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
import httpx


async def seed(folder, query):
    assert Path(os.environ["XOD_DATA_DIR"]).resolve() == folder.resolve().parent
    from app import main
    from app.services import storage, orchestrator, task_queue as tq
    storage.init_db()
    tq.task_queue._kick = lambda: None
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=main.app), base_url="http://127.0.0.1") as client:
        response = await client.post("/api/orchestrator/tasks", json={
            "request": query, "active_workspace_path": str(folder)})
        response.raise_for_status()
        tid = response.json()["ack"]["task_id"]
        orchestrator.save_plan(tid, [orchestrator._item(query)], [], bump=True)
        assert "workspace_json" not in tq.task_queue.get(tid)
        print("PASS stored queued plan before process exit", tid)


if __name__ == "__main__":
    asyncio.run(seed(Path(sys.argv[1]), sys.argv[2]))
