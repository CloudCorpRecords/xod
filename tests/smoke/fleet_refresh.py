"""Interrupt a real coordinator, update one source and check the next generation."""
import asyncio
from pathlib import Path
import tempfile
from unittest.mock import patch

from app.agent import tools, planner_context as pc
from app.services import workers as w
from app.services.llm import llm_service


async def exercise(provider):
    with tempfile.TemporaryDirectory() as folder:
        root = Path(folder)
        cedar = root / "cedar.txt"
        cedar.write_text("Cedar delivery reference 3041",encoding="utf8")
        (root / "maple.txt").write_text("Maple delivery reference 7824",encoding="utf8")
        requested = "Give both delivery references, Cedar first and Maple second."
        specs = [{"task":f"Check the {key} delivery reference"} for key in ("Cedar","Maple")]
        seen = []
        started = asyncio.Event()
        resume = False

        async def agent(brief, wid):
            name = "Cedar" if "Cedar" in w._task_from_brief(brief) else "Maple"
            if not resume and name=="Maple":
                await asyncio.Event().wait()
            args = {"query":name + " delivery reference"}
            yield {"type":"tool_call","name":"fs_search_workspace","id":wid,"args":args}
            data = await tools.execute_tool("fs_search_workspace",args,active_workspace_path=folder)
            yield {"type":"tool_result","name":"fs_search_workspace","id":wid,"data":data}
            if data.get("total_matches")!=1:
                yield {"type":"error","content":"Lookup failed"}
                return
            snippet = data["results"][0]["snippet"]
            seen.append(snippet)
            yield {"type":"content","content":snippet}
            started.set()

        chat = llm_service.chat_completion
        calls = []
        async def synthesis(messages, **kw):
            assert kw["task"]=="coordinator"
            calls.append(messages)
            body = str(messages)
            assert "Cedar delivery reference 3041" not in body and "6823" in body and "7824" in body and folder not in body
            assert pc.cost(messages)+kw["max_tokens"]+192<=1024
            if provider:
                response = await chat(messages=messages,**kw)
                assert response.get("_provider")==provider
                return response
            return {"content":"Cedar 6823, Maple 7824"}

        with patch.object(w,"agent",agent), patch.object(llm_service,"chat_completion",synthesis), patch.object(
                pc,"limits",return_value=(1024,192,192,provider!="fireworks")):
            run = asyncio.create_task(w.coordinate("fixture","Check both receipts",specs,timeout=45))
            try:
                async with asyncio.timeout(20):
                    await started.wait()
                    cid = w.list_workers("fixture")[-1]["id"]
                    while not any(r["state"]=="done" for r in w.list_workers(cid)):
                        await asyncio.sleep(.02)
            finally:
                run.cancel()
                await asyncio.gather(run,return_exceptions=True)
            assert w.get(cid)["state"]=="interrupted" and seen==["Cedar delivery reference 3041"]
            cedar.write_text("Cedar delivery reference 6823",encoding="utf8")
            resume = True
            result = await w.coordinate("fixture",requested,specs,reuse_from=cid,timeout=45)
        print("Outcome",result["outcome"],provider,result["synthesis"][:140],len(calls))
        assert len(calls)==1 and not result["reused"] and len(seen)==3 and result["outcome"]=="done",result["failures"]
        assert "3041" not in result["synthesis"] and "Cedar delivery reference 3041" not in str(result["evidence"])
        text = result["synthesis"]
        assert 0<=text.find("6823")<text.find("7824")
        print("PASS interrupted fleet refreshed source before synthesis")
