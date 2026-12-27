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
