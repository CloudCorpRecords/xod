"""Guard approval replay on verification errors, tab loss and stall recovery."""
import asyncio
import os
from pathlib import Path
import sys
import tempfile
from unittest.mock import AsyncMock

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))


async def test():
    from app.services import task_queue as tq, browser_sandbox
    tq.notify = tq._phone = lambda *args: None
    q = tq.TaskQueue()
    q._close_tab = AsyncMock()
    q._stream = AsyncMock(return_value=("Attempted.", 1, []))
    q._verify_file_effects = lambda *args: ["unverified effect"]

    def approved():
        tid = q.create("Submit the test form")["id"]
        q._update(tid, status="waiting", waiting_kind="approval", next_action=None,
                  pending_json={"label": "Submit", "goal": "Submit the test form"})
        stale = q.get(tid)
        assert q.approve(tid)["success"]
        assert not q._update(tid, _expected=stale, status="waiting")
        assert not q.approve(tid)["success"]
        return tid

    q._ensure_tab = AsyncMock(return_value=False)
    tid = approved()
    await q._run(tid)
    assert q.get(tid)["status"] == "failed"
    q._stream.assert_not_awaited()
    print("PASS duplicate approval refused and missing tab prevented a click")

    tid = approved()
    q._ensure_tab.return_value = True
    await q._run(tid)
    assert q.get(tid)["status"] == "failed"
    q._stream.assert_awaited_once()
    assert browser_sandbox.browser_sandbox_service.pending_submit is None
    print("PASS failed verification did not repeat an approved action")

    tid = approved()
    q._update(tid, status="working", next_action={"type": "approval_in_flight"}, pending_json=None)
    assert await q._force_stop(tid, "queued", "Stall test", "Recovering")
    assert q.get(tid)["next_action"]["type"] == "approval_in_flight"
    await q._run(tid)
    assert q.get(tid)["status"] == "failed" and "Check the destination" in q.get(tid)["result"]
    q._stream.assert_awaited_once()
    print("PASS watchdog recovery could not replay a consumed approval")


if __name__ == "__main__":
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as folder:
        os.environ.update(XOD_DATA_DIR=folder, XOD_NO_UPDATE_CHECK="1", XOD_SPEECH="off",
                          PYTHON_KEYRING_BACKEND="keyring.backends.null.Keyring")
        asyncio.run(test())
