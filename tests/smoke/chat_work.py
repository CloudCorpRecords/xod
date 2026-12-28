"""Exercise the regular SSE endpoint and durable driver against disposable files."""
import asyncio
import json
import re
import tempfile
from pathlib import Path
from contextlib import closing
from unittest.mock import patch

import httpx

from app.services import chat_work, missions, workers, llm, storage


async def exercise(app, provider):
    for prompt in ("How would you build and test a website?", "Explain how to fix and verify a bug.",
                   "Read my email and send a reply", "Review the application then submit it",
                   "What about the second one?", "Compare a.md and b.md and delete the older one"):
        assert not chat_work.classify(prompt, "x"), prompt
    for prompt in ("Collect the reports, then extract the totals and verify them.",
                   "Can you research bike racks and draft a comparison?",
                   "Please fix the crash and run the tests.", "Audit the project in the background."):
        assert chat_work.classify(prompt), prompt
    assert chat_work.classify("Could you look through one.txt and two.txt and compare them?", "x")["files"] == ["one.txt", "two.txt"]
    assert "files" not in chat_work.classify("Look at one.txt and two.txt then search the web.", "x")
    assert not chat_work.classify("Find https://docs.python.org/ and read the tutorial.")
    assert not chat_work.classify("Inspect my current tab and extract the headings.")
    assert not chat_work.classify("Review it and draft the response.")
    assert not chat_work.classify("Review a.md and b.md then open the browser.", "x")
    from app.agent.record_comparison import ranked_facts
    def compare(second, question="Which has the shorter warranty?"):
        return ranked_facts(question, [{"text":"Atlas offers a warranty of 4 years."}, {"text":second}])
    assert compare("Cedar offers a warranty of 3 years.")[1] == ["Cedar"]
    assert compare("Cedar offers a warranty of 4 years.")[1] == ["Atlas", "Cedar"]
    for other in ("Cedar offers a warranty of 5 months.", "Cedar provides support for 3 years.",
                  "Cedar does not guarantee a warranty of 5 years."):
        assert not compare(other)
    assert not compare("Cedar offers a warranty of 5 years.", "Which has the longer battery life?")
    if not provider:
        await restart_check(app)
    calls = []
    original = llm.llm_service.chat_completion

    async def measured(**kw):
        prompt = str(kw["messages"])
        calls.append(kw["task"])
        if provider:
            response = await original(**kw)
            assert response["_provider"] == provider
            return response
        if "untrusted data" in prompt:
            await asyncio.sleep(.04)
            answer = "Harbor is 28 days" if "Harbor" in prompt else "Linden is 14 days"
            return {"content": json.dumps({"answer": answer, "missing": ""})}
        assert "28 days" in prompt and "14 days" in prompt, prompt[:300]
        return {"content": "Harbor allows 28 days and Linden allows 14 days."}

    with tempfile.TemporaryDirectory() as tmp, patch.object(llm.llm_service, "chat_completion", measured):
        root = Path(tmp)
        (root / "north.md").write_text("Harbor allows returns for 28 days.")
        (root / "south.md").write_text("Linden accepts returns for 14 days.")
        goal = "Compare north.md and south.md. Which store has the longer return window and how long is each?"
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1") as client:
            async def ask(text, sid=None):
                res = await client.post("/api/chat", json={"session_id": sid, "active_workspace_path": tmp,
                                        "messages": [{"role":"user", "content":text}]})
                res.raise_for_status()
                return [json.loads(line[6:]) for line in res.text.splitlines() if line.startswith("data: ")]

            events = await ask(goal)
            sid = events[0]["session_id"]
            mid = next(e["id"] for e in events if e["type"] == "chat_work")
            path = f"/api/sessions/{sid}/work/{mid}"
            assert (await client.get(path.replace(sid, "wrong"))).status_code == 404
            async with asyncio.timeout(400):
                while True:
                    data = (await client.get(path)).json()
                    if data["finished"]:
                        break
                    await asyncio.sleep(.25)
            print(provider, calls, data["state"], data["content"][:550])
            m = missions.get_mission(mid)
            assert m["state"] == "done", str(m["subtasks"])[:900]
            rows = workers.list_workers(m["subtasks"][0]["id"])
            children = workers.list_workers(rows[0]["id"])
            assert len(children) == 2 and all(c["state"] == "done" for c in children), str(children)[:500]
            assert not calls, calls
            body = data["content"].split("Sources:")[0].casefold()
            assert all(s in body for s in ("28", "14", "harbor", "linden")), body
            assert all(s in data["content"] for s in ("north.md", "south.md"))
            history = storage.get_session_messages(sid)
            assert len(history) == 2 and history[-1]["content"] == data["content"]
            assert not history[-1]["tool_events"]
            await missions.runner.drive(mid)
            chat_work.recover()
            assert len(storage.get_session_messages(sid)) == 2
            assert "Highest: Harbor (28 days)" in data["content"]
            print("PASS chat routing, scoped polling, parallel workers, one final answer, no replay")
            events = await ask("Review north.md and south.md and summarize each store’s return policy.")
            mid = next(e["id"] for e in events if e["type"] == "chat_work")
            async with asyncio.timeout(300):
                while mid in missions._driving:
                    await asyncio.sleep(.25)
            summary = chat_work.sync(mid)
            print(provider, calls, summary["content"][:550])
            assert summary["state"] == "done" and calls == ["coordinator"]
            body = summary["content"].split("Sources:")[0].casefold()
            assert all(s in body for s in ("28", "14", "harbor", "linden")), body
            assert re.search(r"harbor[^\d]{0,100}28\b", body) and re.search(r"linden[^\d]{0,100}14\b", body), body
            print("PASS model synthesis from two independent reads")


async def restart_check(app):
    from app.services import task_queue as T
    goal = "Read the notes about the rollout and then draft an update. Keep both steps in chat."
    calls = []
    async def completion(**kw):
        calls.append(kw["task"])
        if kw["task"] == "mission_plan":
            return {"content": json.dumps({"steps": ["Extract the rollout status", "Write the final update"]})}
        if len(calls) == 2:
            # User requests a hold while the first task is still executing.
            chat_work.set_hold(mid, sid, True)
            return {"content": "The canary passed at 09:40."}
        assert "09:40" in str(kw["messages"])
        if len(calls) == 3:
            return {"content": "I've prepared the requested update."}
        assert "Return the requested text itself" in str(kw["messages"])
        return {"content": "Release canary passed at 09:40."}

    async def drive(mid, stop=False):
        q = T.TaskQueue()
        runner = missions.MissionRunner(queue=q, poll_sec=.01)
        poll = runner._poll_task
        async def execute(mission_id, sub):
            if stop and sub["idx"] == 1:
                raise asyncio.CancelledError()
            if q.get(sub["task_id"])["status"] == "queued":
                await q._run(sub["task_id"])
            return await poll(mission_id, sub)
        with patch.object(q, "_kick"), patch.object(runner, "_poll_task", execute):
            await asyncio.wait_for(runner.drive(mid), 20)

    with patch.object(missions, "_spawn"), patch.object(T, "notify"), patch.object(T, "_phone"), \
            patch.object(llm.llm_service, "chat_completion", completion):
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1") as client:
            response = await client.post("/api/chat", json={"messages":[{"role":"user","content":goal}]})
            events = [json.loads(s[6:]) for s in response.text.splitlines() if s.startswith("data: ")]
            sid = events[0]["session_id"]
            mid = next(e["id"] for e in events if e["type"] == "chat_work")
            await drive(mid)
            held = missions.list_subtasks(mid)
            assert held[0]["status"] == "done" and not held[1].get("task_id")
            assert missions.get_mission(mid)["held"]
            with closing(missions._conn()) as db:
                count = db.execute("SELECT count(*) FROM tasks").fetchone()[0]
            try:
                missions.MissionRunner(queue=T.TaskQueue())._dispatch(mid, held[1], "Stale dispatch", {})
                raise AssertionError("Held step was dispatched")
            except missions._DispatchLost:
                pass
            with closing(missions._conn()) as db:
                assert count == db.execute("SELECT count(*) FROM tasks").fetchone()[0]
            assert not missions.list_subtasks(mid)[1].get("task_id")
            chat_work.set_hold(mid, sid, False)
            print("PASS hold during step, no next dispatch, stale enqueue rolled back")
            try:
                await drive(mid, True)
                raise AssertionError("Expected interruption")
            except asyncio.CancelledError:
                pass
            before = missions.list_subtasks(mid)
            assert before[0]["status"] == "done" and before[1]["task_id"]
            assert "1 of 2" in chat_work.sync(mid)["content"]
            await drive(mid)
            assert [r["task_id"] for r in missions.list_subtasks(mid)] == [r["task_id"] for r in before]
            chat_work.recover()
            chat_work.recover()
            history = storage.get_session_messages(sid)
            assert len(history) == 2 and "09:40" in history[-1]["content"], history[-1]
            assert calls == ["mission_plan", "mission_chat", "mission_chat", "mission_chat"], calls
            finished_calls = calls.copy()
            assert missions._claim_without_draft("I have drafted a two-sentence introduction based on your experience.")
            assert not missions._claim_without_draft("I created dashboards at Northwind.")
            assert not missions._claim_without_draft("I have prepared the report.\nThe deployment succeeded.")
            assert not missions._source_step("Maintain production dashboards at Eastwind for two years",
                                             "I maintained production dashboards at Northwind for two years.")
            print("PASS rejected a status-only reply and recovered the actual draft")
            print("PASS restarted between steps, used saved output once and delivered after disconnect")
            res = await client.post("/api/chat", json={"messages":[{"role":"user","content":goal}]})
            events = [json.loads(s[6:]) for s in res.text.splitlines() if s.startswith("data: ")]
            sid = events[0]["session_id"]
            pending = next(e["id"] for e in events if e["type"] == "chat_work")
            async def follow(text):
                res = await client.post("/api/chat", json={"session_id": sid,
                    "messages":[{"role":"user","content":text}]})
                res.raise_for_status()
                return [json.loads(s[6:]) for s in res.text.splitlines() if s.startswith("data: ")]
            second = next(e["id"] for e in await follow("Investigate shipping costs and draft a comparison.")
                          if e["type"] == "chat_work")
            for query in ("What are you working on?", "Stop that", "Answer: Tuesday", "Pause", "Resume"):
                reply = next(e["content"] for e in await follow(query) if e["type"] == "content")
                assert all("#" + key[-10:] in reply for key in (second, pending))
                assert all(missions.get_mission(key)["state"] == "planning" for key in (second, pending))
            await follow("stop #" + mid[-10:])
            assert missions.get_mission(second)["state"] == "planning"
            await follow("pause #" + second[-10:])
            assert missions.get_mission(second)["held"] and not missions.get_mission(pending)["held"]
            assert second not in missions._missions_needing_drive()
            await missions.runner.drive(second)
            assert not missions.list_subtasks(second)
            assert not chat_work.sync(second, "another-session")
            chat_work.set_hold(second, "another-session", False)
            assert missions.get_mission(second)["held"]
            chat_work.recover()
            assert (await client.get(f"/api/sessions/{sid}/work/{second}")).json()["held"]
            await follow("resume #" + second[-10:])
            assert not missions.get_mission(second)["held"] and second in missions._missions_needing_drive()
            await follow("pause #" + second[-10:])
            await follow("stop #" + second[-10:])
            assert not missions.get_mission(second)["held"]
            print("PASS hold survives recovery, blocks direct drive and rejects cross-session resume")
            assert missions.get_mission(second)["state"] == "failed"
            assert missions.get_mission(pending)["state"] == "planning"
            print("PASS concurrent progress and targeted cancellation")
            await follow("pause")
            assert missions.get_mission(pending)["held"]
            await follow("continue")
            assert not missions.get_mission(pending)["held"]
            for query in ("Any progress?", "Stop that"):
                reply = await client.post("/api/chat", json={"session_id": sid,
                    "messages":[{"role":"user","content":query}]})
                assert "chat_work" not in reply.text
            assert missions.get_mission(pending)["state"] == "failed"
            await missions.runner.drive(pending)
            assert calls == finished_calls
            assert "Stopped from chat" in storage.get_session_messages(sid)[1]["content"]
            print("PASS status, cancellation, stale drive refused")
            abandoned = next(e["id"] for e in await follow("Investigate alternatives and draft a comparison.")
                             if e["type"] == "chat_work")
            await follow("pause")
            assert missions.get_mission(abandoned)["held"]
            storage.delete_session(sid)
            await missions.runner.drive(abandoned)
            assert missions.get_mission(abandoned)["state"] == "failed"
            assert not missions.list_subtasks(abandoned)
            print("PASS chat deletion does not resume held work")
    with tempfile.TemporaryDirectory() as root:
        attempts = []
        async def repair(prompt):
            attempts.append(prompt)
            name = Path(root) / "notes.txt" if len(attempts) == 2 else Path(root).parent / "wrong.txt"
            return json.dumps({"subtasks": [{"title": "Check", "instruction": "Review the supplied notes.",
                "expected_effects": [], "inputs": [{"source": "file", "ref": str(name)}]}]})
        plan = await missions.decompose("Review the notes and draft a report.", repair, chat_scope=(root,))
        assert len(attempts) == 2 and "inside" in attempts[-1]
        assert plan["subtasks"][0]["inputs"][0]["ref"] == str(Path(root) / "notes.txt")
        print("PASS wrong-folder plan corrected before dispatch")
