"""Exercise planning races and result delivery in disposable SQLite."""
import asyncio
import json
import os
from pathlib import Path
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))


def step(title, *refs):
    return dict(title=title, instruction="Summarize the supplied " + title,
                expected_effects=[], inputs=[dict(source="prior_step", ref=r) for r in refs])


async def check():
    from app.services import missions as M, task_queue as T
    M._spawn = lambda mid: None
    queue = T.TaskQueue()
    raw = {"subtasks": [step("notes"), step("notes"), step("criteria"),
                        step("match", "02"), step("match", "1"),
                        step("review", "1", "2", "3", "4", "5")]}

    async def valid(prompt):
        return json.dumps(raw)

    winner = M.MissionRunner(queue=queue, ask=valid)
    errors = []
    for case in ("invalid", "timeout", "late_success"):
        mission = M.create_mission("Review the project notes against the criteria.")
        started, release = asyncio.Event(), asyncio.Event()

        async def delayed(prompt):
            started.set()
            await release.wait()
            if case == "timeout":
                raise TimeoutError("simulated provider outage")
            return await valid(prompt) if case == "late_success" else "{}"

        other = M.MissionRunner(queue=queue, ask=delayed)
        pending = asyncio.create_task(other._plan(mission))
        await asyncio.wait_for(started.wait(), 5)
        mid = mission["id"]
        if case == "late_success":
            M._save_mission(mid, state="failed", failure_reason="stopped")
        else:
            assert await winner._plan(mission)
        release.set()
        await pending
        current = M.get_mission(mid)
        rows = M.list_subtasks(mid)
        if case == "late_success":
            if current["state"] != "failed" or rows:
                errors.append("late plan revived stopped mission")
            continue
        if current["state"] != "running" or current.get("failure_reason"):
            errors.append(case + " overwrote winning plan")
        if len(rows) != 4:
            errors.append("wrong dependency graph")
            continue
        for row in rows[:3]:
            M._save_subtask(row["id"], status="done", claimed="verified-" + row["title"])
        assert await other._plan(M.get_mission(mid))
        for row, expected in [(rows[2], ["1"]), (rows[3], ["1", "2", "3"])]:
            request, delivery, error = M.assemble_step(mid, row)
            assert not error, error
            refs = [r["ref"] for r in current["plan"]["subtasks"][row["idx"]]["inputs"]]
            assert refs == expected, refs
            for ref in expected:
                assert "verified-" + rows[int(ref)-1]["title"] in request
    assert not errors, errors

    from unittest.mock import patch
    from app.agent import planner_context as pc
    from app.services import llm
    complete = json.dumps({"subtasks": [step("notes"), step("review", "1")]})
    for bad, reason in [(complete[:-2], "stop"), (complete, "length")]:
        with patch.object(pc, "limits", return_value=(2048, 256, 512, True)), \
                patch.object(llm.llm_service, "chat_completion", side_effect=[
                    {"content": bad, "_finish_reason": reason}, {"content": complete}]) as model:
            result = await M.decompose("Check résumé details.", M._default_ask)
            assert len(result["subtasks"]) == 2 and model.await_count == 2
            for call in model.await_args_list:
                kw = call.kwargs
                assert "résumé" in kw["messages"][0]["content"]
                assert pc.cost(kw["messages"]) + kw["max_tokens"] <= 1792
            try:
                await M.decompose("資料" * 3000, M._default_ask)
            except M.PlanRejected:
                assert model.await_count == 2
            else:
                raise AssertionError("oversized goal reached inference")
    print("PASS partial JSON, length stop, bounded retry and oversized goal")
    with patch.object(T, "notify"), patch.object(T, "_phone"), patch.object(queue, "_kick"):
        for reply in ({"content": "partial", "_finish_reason": "length"},
                      {"content": "call", "tool_calls": [{"name": "computer_write_file"}]},
                      {"content": "Complete answer."}):
            task = queue.create("Respond in chat only", mode="mission_chat")
            with patch.object(llm.llm_service, "chat_completion", return_value=reply) as model:
                await queue._run(task["id"])
                assert not model.await_args.kwargs.get("tools")
                result = queue.get(task["id"])
                assert result["status"] == ("done" if len(reply) == 1 else "failed"), result["status"]
    print("PASS text-only queue accepts complete answers and rejects tool calls and cutoffs")
    from app.services.job_context import introduction_source
    role = "I am applying for a nursing position. Write a 2-sentence intro. "
    fact = "I led the night shift at Cedar Clinic."
    assert introduction_source(role + fact) == fact
    assert not introduction_source(role + fact + " I taught anatomy.")
    assert not introduction_source(role + "Example: " + fact)
    assert not introduction_source("Summarize my notes. " + fact)
    print("PASS source quote, multiple statements, examples, unrelated goals")
    from app.services import job_context as J, storage, user_memory
    storage.init_db()
    goal = "Use our previous conversations to write a short intro for a logistics role."
    assert J.recall_introduction(goal)
    assert not J.recall_introduction("Don't use our previous conversations to write an intro for a logistics role.")
    assert not J.recall_introduction(goal + " Then submit the application.")
    assert not J.recall_introduction("Draft a short intro for a logistics role.")
    assert not J.recall_introduction("How can I use my previous chats to write an intro for a logistics role?")
    assert not J.recall_introduction("Write an intro for a logistics role. I had lunch with my previous chats open.")
    first = storage.create_session("Relevant")["id"]
    second = storage.create_session("Distractions")["id"]
    fact = "I coordinated logistics for Central Hospital."
    storage.add_message(first, "user", fact)
    storage.add_message(second, "assistant", "I managed logistics at City Hall.")
    storage.add_message(second, "user", "I managed clinics at City Hall.")
    storage.add_message(second, "user", "I managed logistics at City Hall. Email the report.")
    assert J.experience_quote(goal) == fact
    draft = "Fill out this job application for a logistics role using my other chats and leave it open."
    extra, sources, quote = J.draft_details({}, draft)
    assert quote == fact and sources["relevant_experience"] == "your earlier chat"
    for unrelated in (draft.replace("logistics", "nursing"), draft.replace("using my other chats", ""),
                      draft.replace("and leave it open", ""), draft.replace("using", "never using")):
        assert J.draft_details({}, unrelated)[2] is None, unrelated
    field = {"index": 8, "tag": "textarea", "label": "Briefly describe your relevant experience"}
    assert J.entries([field], {}, work_quote=quote) == [(field, "relevant_experience", fact)]
    assert not J.entries([field], {"relevant_experience": fact})
    for change in (dict(label="Experience with Python?"), dict(label="Why are you leaving?"),
                   dict(is_disabled=True), dict(is_in_viewport=False), dict(tag="input")):
        assert not J.entries([{**field, **change}], {}, work_quote=quote)
    assert not J.entries([field, dict(field, index=9)], {}, work_quote=quote)
    assert not J.entries([field, dict(tag="input", type="password")], {}, work_quote=quote)
    print("PASS explicit draft scope, matching role, exact field, duplicate and disabled controls")
    user_memory.settings({"recall": False})
    assert J.experience_quote(goal) is None
    assert J.draft_details({}, draft)[2] is None
    user_memory.settings({"recall": True, "learn": False})
    assert J.experience_quote(goal) is None
    user_memory.settings({"learn": True})
    storage.add_message(second, "user", "I coordinated logistics for City Hall.")
    assert J.experience_quote(goal) is None
    async def drive_once(mid):
        local_queue = T.TaskQueue()
        driver = M.MissionRunner(queue=local_queue, poll_sec=.01)
        poll = driver._poll_task

        async def execute(mission_id, sub):
            task = local_queue.get(sub["task_id"])
            assert task["mode"] == "mission_chat"
            if task["status"] == "queued":
                await local_queue._run(task["id"])
            return await poll(mission_id, sub)

        with patch.object(local_queue, "_kick"), patch.object(driver, "_poll_task", execute):
            await asyncio.wait_for(driver.drive(mid), timeout=15)
        return M.get_mission(mid)

    with patch.object(T, "notify"), patch.object(T, "_phone"), patch.object(queue, "_kick"), \
            patch.object(llm.llm_service, "chat_completion", return_value={
                "content": json.dumps({"steps": ["Find work experience", "Draft an introduction"]})}) as model:
        mid = M.create_mission(goal)["id"]
        paused = await drive_once(mid)
        assert paused["state"] == "paused", paused.get("failure_reason")
        tid = paused["subtasks"][0]["task_id"]
        assert queue.get(tid)["waiting_detail"]["experience_question"]
        M._save_subtask(paused["subtasks"][0]["id"], paused_at=1)
        assert (await drive_once(mid))["state"] == "paused"
        assert not queue.answer(tid, "Choose for me")["success"]
        assert queue.answer(tid, fact)["success"]
        assert not queue.answer(tid, "I worked at City Hall.")["success"]
        done = await drive_once(mid)
        assert done["state"] == "done", done.get("failure_reason")
        assert done["subtasks"][-1]["claimed"].startswith(fact)
        model.assert_not_awaited()
        print("PASS conflicting sources, persistent question, exact answer and resumed draft")
    storage.delete_session(second)
    assert J.experience_quote(goal) == fact
    correction = storage.create_session("Correction")["id"]
    storage.add_message(correction, "user", "I never managed logistics.")
    assert J.experience_quote(goal) is None
    storage.delete_session(correction)
    storage.delete_session(first)
    assert J.experience_quote(goal) is None
    print("PASS prior chats, user attribution, opt-out, conflicting history and deletion")
    for ref in ("²", "9" * 5000, "0", "2"):
        assert M.validate_plan({"subtasks": [step("notes"), step("review", ref)]})[0] is None
    print("PASS planning races, transitive aliases, stored dependency delivery, malformed references")


if __name__ == "__main__":
    if "--child" in sys.argv:
        asyncio.run(check())
        sys.exit()
    import subprocess
    with tempfile.TemporaryDirectory() as folder:
        os.environ.update(HOME=folder, USERPROFILE=folder, XOD_DATA_DIR=folder,
                          XOD_NO_UPDATE_CHECK="1", XOD_SPEECH="off",
                          PYTHON_KEYRING_BACKEND="keyring.backends.null.Keyring")
        subprocess.run([sys.executable, "-B", __file__, "--child"], check=True)
