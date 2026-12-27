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
    for prompt in ("Prepare applications for remote Python developer jobs using my other chats",
                   "Could you apply for remote Python developer jobs from our previous conversations?"):
        assert jobs.route(prompt, []) == {"mode": "applications", "target": "remote Python developer jobs"}
    from app.services import activity
    other = storage.create_session("Role clarification")["id"]
    owner = activity.origin.set("chat:" + other)
    try:
        prior = "Draft my job applications using my other chats"
        storage.add_message(other, "user", prior)
        storage.add_message(other, "assistant", jobs._ROLE_QUESTION)
        title = "Remote Python developer"
        turn = activity.chat_turn.set(storage.add_message(other, "user", title)["id"])
        try:
            assert jobs.route(title, []) == {"mode":"applications", "target":title + " jobs", "request":prior}
            assert jobs._role_reply("Remote Python engineer") is None
            cross = activity.origin.set("chat:" + session)
            try:
                assert jobs._role_reply(title) is None
            finally:
                activity.origin.reset(cross)
            storage.add_message(other, "assistant", "Done.")
            assert jobs._role_reply(title) is None
        finally:
            activity.chat_turn.reset(turn)
        for text in ("Cancel", "Don't apply", "Show me developer jobs", "What is a developer", "No manager roles"):
            storage.add_message(other, "user", prior)
            storage.add_message(other, "assistant", jobs._ROLE_QUESTION)
            turn = activity.chat_turn.set(storage.add_message(other, "user", text)["id"])
            try:
                assert jobs._role_reply(text) is None
            finally:
                activity.chat_turn.reset(turn)
    finally:
        activity.origin.reset(owner)
    print("PASS role follow-up preserves request, rejects cross-chat, stale and unrelated replies")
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
    prepare = "Prepare job applications using my earlier chats"
    with patch.object(job_hunt, "hunt", board), patch.object(jobs, "fill_profile", side_effect=AssertionError), \
            patch.object(job_tailor, "kits", side_effect=AssertionError), \
            patch("app.services.browser_sandbox.load_user_profile", return_value={}):
        events = [e async for e in jobs.stream(prepare, [], jobs.route(prepare, []), None)]
    drafts = next(e["tasks"] for e in events if e["type"] == "jobs_applied")
    assert len(drafts) == 3
    for draft in drafts:
        request = tq.task_queue.get(draft["task_id"])["request"]
        assert "leave it open for review" in request and "earlier chats" in request and "upload" not in request
    print("PASS prepare reaches draft queue from earlier chats without a resume")
    storage.add_message(session, "user", "I want nursing jobs.")
    assert not job_context.target(query)
    print("PASS conflicting career targets require clarification")

    from app.services import job_profile
    from app.agent.researcher import AgenticResearcher
    fit = "Can you apply for jobs that fit my experience?"
    job_profile.save_job_profile({"current_title": "Python Developer"})
    assert jobs.route(fit, []) == {"mode": "applications", "target": ""}
    assert job_context.target(fit) == "Python Developer jobs"
    assert not job_context.target("Go do job applications")
    assert not job_context.target(fit + " Using my earlier chats")
    assert not jobs.route("Don't apply for jobs that fit my experience", [])
    assert job_hunt.understand("Find Python developer jobs in austin")["location"] == "austin"
    assert job_hunt.understand("Find Python developer jobs in DE")["role"] == "Python Developer"
    assert job_hunt.understand("Find SWE jobs in the UK")["location"] == "UK"
    print("PASS explicit experience match uses current title and respects conflicts")

    user_memory.settings({"recall": False})
    assert not job_context.target(fit)
    user_memory.settings({"recall": True})
    combined = "I'm looking for remote Python developer jobs in austin. My full name is Riley Park. My email is draft@example.test."
    storage.delete_session(session)
    session = storage.create_session("Combined preferences")["id"]
    storage.add_message(session, "user", combined)
    try:
        prompt = "Draft applications for jobs that match my background using my earlier chats"
        assert jobs.route(prompt, [])["target"] == ""
        assert job_context.target(prompt) == "remote Python developer jobs in austin"
        assert job_context.collect({}, prompt)[0] == {"full_name":"Riley Park", "email":"draft@example.test"}
        async def city_board(text, *_):
            assert text == "Find remote Python developer jobs in austin", text
            result = await board("Find remote Python developer jobs")
            result["spec"] = job_hunt.understand(text)
            for row, city in zip(result["jobs"], ["Austin", "Austin", "Austin, TX", "Austin", "Dallas", "Austintown"]):
                row["location"] = city
            return result
        with patch.object(job_hunt, "hunt", city_board), patch("app.services.browser_sandbox.load_user_profile", return_value={}):
            events = [e async for e in AgenticResearcher().run_research_stream([{"role":"user","content":prompt}])]
        drafts = next(e["tasks"] for e in events if e["type"] == "jobs_applied")
        assert [d["url"] for d in drafts] == ["https://board.invalid/2"], drafts
    finally:
        storage.delete_session(session)
    session = storage.create_session("Rejected details")["id"]
    storage.add_message(session, "user", combined + " Do not use this example.")
    assert not job_context.collect({}, prompt)[0]
    print("PASS research stream uses grouped facts and queues only the matching city")
    job_profile.save_job_profile({"current_title": ""})
    storage.add_message(session, "user", "I work as a product designer. My full name is Riley Park.")
    assert job_context.target(prompt) == "product designer jobs"
    assert not job_context.target(fit)
    storage.add_message(session, "assistant", "I work as a data analyst.")
    assert job_context.target(prompt) == "product designer jobs"
    storage.add_message(session, "user", "My current job title is Data Analyst.")
    assert not job_context.target(prompt)
    print("PASS current role recall needs opt-in and a single user-sourced title")


asyncio.run(run())
