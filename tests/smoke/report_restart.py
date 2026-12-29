"""Exercise a follow-up through a fresh backend with the same disposable chat DB."""
import asyncio
from contextlib import closing
import json
import os
from pathlib import Path
import sys
from unittest.mock import AsyncMock, patch

import httpx

sys.path.insert(0, os.environ.get("XOD_BENCH_BACKEND",str(Path(__file__).resolve().parents[2])))


async def exercise(sid, workspace, query):
    from app import main
    from app.services import storage, llm, browser_sandbox, run_mode, download_table

    assert storage.DB_PATH.parent.resolve() == Path(os.environ["XOD_DATA_DIR"]).resolve()
    storage.init_db()
    run_mode.desktop_state(True)
    with closing(storage.get_db_connection()) as db:
        row = db.execute("SELECT workspace FROM chat_csv_receipts WHERE session_id=?", (sid,)).fetchone()
        assert row and row[0] == workspace, "Workspace was lost during the browser handoff"
    disabled = AsyncMock(side_effect=AssertionError("Unexpected inference or browser work"))
    with patch.object(llm.llm_service, "chat_completion", disabled), \
         patch.object(browser_sandbox.browser_sandbox_service, "run_browser_mission", disabled):
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=main.app), base_url="http://127.0.0.1") as chat:
            res = await chat.post("/api/chat", json={"session_id":sid, "messages":[{"role":"user","content":query}],
                                                    "active_workspace_path": workspace})
        events = [json.loads(line[6:]) for line in res.text.splitlines() if line.startswith("data: ")]
        assert any(e.get("type")=="done" for e in events)
        disabled.assert_not_called()
        assert "Calculated from" in storage.get_session_messages(sid)[-1]["content"]
    with closing(storage.get_db_connection()) as db:
        record = db.execute("SELECT path,metric FROM chat_csv_receipts WHERE session_id=?", (sid,)).fetchone()
        assert record and record[1] and Path(record[0]).is_file()
    other = storage.create_session()["id"]
    turn = storage.add_message(other,"user",query)["id"]
    assert download_table.followup(other, turn, query, workspace) is None
    storage.delete_session(other)
    print("PASS fresh backend, same chat, unrelated session isolation")


if __name__ == "__main__":
    asyncio.run(exercise(*sys.argv[1:]))
