"""Run the research loop against scripted tool outcomes in an isolated smoke profile."""
import json
from unittest.mock import patch
from app.agent import planner_context as pc, researcher as rs
from app.services.llm import llm_service


async def exercise():
    question = "Compare the pickup codes for Cedar and Maple."
    name = "computer_read_file"
    candidates = [{"function":{"name":name,"parameters":{"required":["filepath"],
                   "properties":{"filepath":{"type":"string"}}}}}]
    async def planner(**kwargs):
        yield dict(type="deliberation_complete",deliberation=dict(decision="execute_plan", task_focus="computer",
            plan_steps=[dict(title="Inspect receipts", tools=[name]*3, tool_args=[
                dict(filepath=key) for key in ("backup","Cedar","Maple")])]))
    async def tool(tool, args, *rest):
        key = args["filepath"]
        seen.append(key)
        if key == "backup":
            data = dict(error="Backup unavailable", success=False)
        elif key == "archive":
            data = dict(needs_approval=True, message="Review required")
        else:
            data = dict(name=key, content=("Archived note.\n"*700 + key + " pickup code is " +
                        ("7294" if key=="Cedar" else "4862") + ".\n" + "Old receipt.\n"*500))
        yield dict(type="_final",tool=tool,args=args,result=data,shown=False)
    async def decision(**kw):
        if kw.get("task") != "react_step":
            return dict(content="{}")
        checks.append(kw)
        return dict(content=json.dumps(dict(action="tool_call", tool_name=name if held else "disabled",
                                             tool_args=dict(filepath="archive"))))
    async def stream(**kw):
        prompts.append(kw)
        yield dict(type="content",content="Checked receipts.")
    for held in (True,False):
        seen, checks, prompts = [], [], []
        engine = rs.AgenticResearcher()
        engine._planner_example = None
        engine.thread_reference = "Do not change receipts."
        with patch.object(pc,"limits",return_value=(2048,256,512,True)), patch.object(
                engine,"deliberate_and_plan",planner), patch.object(engine,"_run_tool_healing",tool), patch.object(
                engine,"_fast_lane_ok",return_value=False), patch.object(engine,"_maybe_prefetch",return_value=None), patch.object(
                rs,"select_tools_for_query",return_value=candidates), patch.object(
                llm_service,"chat_completion",decision), patch.object(llm_service,"stream_chat_completion",stream):
            events = [e async for e in engine.run_research_stream([dict(role="user",content=question)])]
        assert len(checks)==1, ([e["type"] for e in events],seen)
        assert all(v in checks[0]["messages"][-1]["content"] for v in ("Backup unavailable","Do not change receipts."))
        assert seen == ["backup","Cedar","Maple"] + (["archive"] if held else [])
        assert any(e["type"]=="approval_hold" for e in events) == held
        assert len(prompts)==int(not held)
        if not held:
            assert all(v in prompts[0]["messages"][-1]["content"] for v in ("7294","4862","Backup unavailable"))
        for kw in prompts + checks:
            assert pc.cost(kw["messages"]) + kw["max_tokens"] + 256 <= 2048
        print("PASS research loop", "approval paused" if held else "disabled follow-up blocked, both facts delivered to synthesis")
