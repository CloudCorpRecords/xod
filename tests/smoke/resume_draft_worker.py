"""Restart just the queue consumer against the parent's temporary Chrome and DB."""
import asyncio
import os
import sys
from pathlib import Path


async def main():
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
    from app.services import browser_sandbox as bs, task_queue as tq, resources
    port, key = sys.argv[1:]
    sb = bs.BrowserSandboxService(port=int(port), data_dir=os.environ["XOD_DATA_DIR"] + "/chrome")
    bs.browser_sandbox_service = sb
    assert sb._mission_lock is None and sb._probe_devtools(3) == "ready"
    queue = tq.task_queue
    before = queue.get(key)
    assert before["status"]=="queued" and before["next_action"]["type"]=="application_answer"
    try:
        await queue._run(key)
        after = queue.get(key)
        assert after["waiting_kind"]=="question" and "lost your unsaved answer" in after["result"], after.get("result")
        assert sb.active_tab_id == before["tab_id"] and sb.proc is None
    finally:
        resources.release_holder(f"task:{key}")


if __name__ == "__main__":
    asyncio.run(main())
