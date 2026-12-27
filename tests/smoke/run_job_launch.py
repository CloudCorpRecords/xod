"""A plain request, prior chats, stubbed job board and real isolated task queue."""
import asyncio
import os
from pathlib import Path
import sys
import tempfile
from unittest.mock import AsyncMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
os.environ.update(XOD_DATA_DIR=tmp.name, XOD_SPEECH="off", XOD_NO_UPDATE_CHECK="1",
                  PYTHON_KEYRING_BACKEND="keyring.backends.null.Keyring")
from app.agent import jobs
from app.services import storage, job_hunt, job_tailor, task_queue as tq, user_memory, job_context


async def run():
    storage.init_db()
    tq.task_queue._kick = lambda: None
    session = storage.create_session("Career goals")["id"]
    storage.add_message(session, "user", "I'm looking for remote Python developer jobs.")
    storage.add_message(session, "assistant", "I'm looking for data analyst jobs.")
    storage.add_message(session, "user", "My email is draft@example.test")
    storage.add_message(session, "user", "My full name is Riley Park.")
    query = "Go do job applications using my earlier chats"
    assert jobs.route(query, [])["mode"] == "applications"
    assert jobs.route("Apply for remote Python developer jobs", [])["target"].startswith("remote")
    assert jobs.route("Go do job applications", [])["mode"] == "applications"
    assert job_context.target(query) == "remote Python developer jobs"
    user_memory.settings({"recall": False})
    assert not job_context.target(query)
    user_memory.settings({"recall": True})
    resume = Path(tmp.name) / "resume.txt"
    resume.write_text("Riley Park")
    jobs.save_profile({"resume_path": str(resume)})

    async def board(text, *_):
        assert text == "Find remote Python developer jobs", text
        rows = [dict(id=str(i), company="Sample", title="Python Developer" if i != 1 else "Barista",
                     location="US", remote=i != 0, url=f"https://board.invalid/{i}") for i in range(7)]
        rows.insert(3, rows[2])
        return dict(jobs=rows, spec=job_hunt.understand(text), companies=1, boards_checked=1)
    async def empty(*args, **kwargs):
        return {"fields":{}, "from":{}, "choices":[], "note":"No additional details."}
    with patch.object(job_hunt, "hunt", board), patch.object(jobs, "fill_profile", empty), \
            patch.object(job_tailor, "kits", AsyncMock(return_value=[{}, {}, {}])):
        turns = [event async for event in jobs.stream(query, [], jobs.route(query, []), None)]
    tasks = tq.task_queue.list()
    assert len(tasks) == 3, turns
    assert all(t["status"] == "queued" and "stop for my OK" in t["request"] and
               "earlier chats" in t["request"] for t in tasks)
    for i in (2, 3, 4):
        assert sum(f"board.invalid/{i} " in t["request"] for t in tasks) == 1
    assert set(jobs.profile_status()["missing"]) == {"full_name", "email"}, "raw chat details persisted"
    print("PASS generic request, remembered preferences, remote and title filters, three unique draft tasks")
    storage.add_message(session, "user", "I want nursing jobs.")
    assert not job_context.target(query)
    print("PASS conflicting career targets require clarification")


asyncio.run(run())
