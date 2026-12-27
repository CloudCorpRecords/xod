"""Bounded live planning with optional isolated text-only execution."""
import asyncio
import sys
from unittest.mock import patch
from app.agent import planner_context as pc
from app.services import missions as M, llm


async def exercise(provider):
    assert provider
    goal = ("I'm applying for a Python role. First find relevant experience in these notes: "
            "I maintained Python dashboards at Northwind for two years. "
            "Then use that result to draft a two-sentence introduction. "
            "Keep both steps in chat. No files or submissions.")
    calls = []
    original = llm.llm_service.chat_completion

    async def measured(**kw):
        assert goal in kw["messages"][0]["content"]
        assert not kw.get("tools")
        assert pc.cost(kw["messages"]) + kw["max_tokens"] <= 1792
        assert kw["max_tokens"] <= 512
        response = await original(**kw)
        assert response.get("_provider") == provider, response.get("_provider")
        calls.append(response.get("_finish_reason"))
        print(provider, calls, response.get("content", "")[:850])
        return response

    with patch.object(pc, "limits", return_value=(2048, 256, 512, provider == "underkeel")), \
            patch.object(llm.llm_service, "chat_completion", measured):
        if "--execute" in sys.argv:
            from app.services import task_queue as T
            queue = T.TaskQueue()
            runner = M.MissionRunner(queue=queue, poll_sec=.01)
            with patch.object(M, "_spawn"), patch.object(queue, "_kick"), \
                    patch.object(T, "notify"), patch.object(T, "_phone"):
                mid = M.create_mission(goal)["id"]
                assert await runner._plan(M.get_mission(mid))
                plan = M.get_mission(mid)["plan"]
                assert plan["chat_only"]
                driver = asyncio.create_task(asyncio.wait_for(runner.drive(mid), timeout=900))
                while not driver.done():
                    await asyncio.sleep(.05)
                    for sub in M.list_subtasks(mid):
                        if sub.get("task_id"):
                            task = queue.get(sub["task_id"])
                            assert task["mode"] == "mission_chat"
                            if task["status"] == "queued":
                                await queue._run(task["id"])
                await driver
                mission = M.get_mission(mid)
                assert mission["state"] == "done", mission.get("failure_reason")
                final = mission["subtasks"][-1]["claimed"].lower()
                assert final == ("i maintained python dashboards at northwind for two years. "
                                 "i’d like to bring that experience to this role."), final
                print("Source-preserving draft:", final)
                print("PASS chat-only execution, grounded draft through persisted queue")
        else:
            plan = await M.decompose(goal, M._default_ask)
    steps = plan["subtasks"]
    assert calls and len(steps) >= 2 and not any(s["expected_effects"] for s in steps)
    assert any({"source": "prior_step", "ref": "1"} in s["inputs"] for s in steps[1:])
    print("PASS", provider, "2048 context, complete dependent plan", len(steps))
