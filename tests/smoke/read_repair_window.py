"""Real workspace discovery and readback, using only synthetic files."""
import tempfile
from pathlib import Path
from unittest.mock import patch
from app.agent import researcher as rs, read_repair as rr, planner_context as pc
from app.agent.evidence import EvidenceBoard
from app.services.llm import llm_service


async def exercise(provider):
    from app.agent.healing import Repairer
    from app.agent.tools import TOOL_DEFINITIONS
    from app.services.filesystem import filesystem_service
    import json
    goal = "Review reports. " + "Keep it local. " * 40 + "No external requests."
    repair = Repairer(None, goal, TOOL_DEFINITIONS, TOOL_DEFINITIONS)
    valid = dict(action="retry", tool_name=rr.SEARCH, tool_args={"query":"Cedar"})
    with patch.object(pc,"limits",return_value=(2048,256,512,False)):
        for decision in (valid, dict(valid,tool_name="web_search"), dict(valid,tool_args={"query":3}),
                         dict(valid,tool_name="fs_write_workspace_file",tool_args={"filepath":"x","content":"y"})):
            with patch.object(llm_service,"chat_completion",return_value={"content":json.dumps(decision)}) as model:
                actual = await repair._ask_model(rr.SEARCH, {"query":"order"}, "empty",
                                                 dict(kind="empty",hint="try another term"), [])
                assert (actual["action"]=="retry") == (decision==valid)
                kw = model.call_args.kwargs
                prompt = kw["messages"][-1]["content"]
                assert goal in prompt and "web_search" not in prompt
                assert pc.cost(kw["messages"]) + kw["max_tokens"] + 256 <= 2048
    with patch.object(pc,"limits",return_value=(512,128,256,True)), patch.object(
            llm_service,"chat_completion") as model:
        actual = await repair._ask_model(rr.SEARCH, {"query":"order"}, "empty",
                                         dict(kind="empty",hint="try again"), [])
        assert not model.called and actual["action"]=="give_up"
    print("PASS general repair preserved late constraints, rejected unoffered tools, invalid args and oversize")
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp).resolve()
        missing = filesystem_service.search_filesystem(str(root / "missing"), "test")
        assert missing.get("error") and not missing["results"]
        query = "What is the pickup code in Maple's receipt.txt?"
        for folder, code in (("Cedar","7294"), ("Maple","4862")):
            (root / folder).mkdir()
            (root / folder / "receipt.txt").write_text(
                "Old order.\n"*300 + f"{folder} pickup code is {code}.\n" + "Note.\n"*300, encoding="utf8")
        (root / "note.txt").write_text("receipt.txt", encoding="utf8")
        engine = rs.AgenticResearcher()
        original = llm_service.chat_completion
        requests = []
        async def select(**kw):
            requests.append(kw)
            text = kw["messages"][0]["content"]
            assert kw["task"] == "repair" and "Maple/receipt.txt" in text
            assert str(root) not in text and "7294" not in text and "4862" not in text
            answer = await original(**kw) if provider else {"content":"YES"}
            print("Selection",provider, answer.get("content"), pc.cost(kw["messages"]))
            return answer
        async def run(goal):
            return [ev async for ev in engine._run_tool_healing(rr.READ, {"filepath":"receipt.txt"},
                    "r1",goal,str(root))]
        with patch.object(llm_service,"chat_completion",select), patch.object(
                pc,"limits",return_value=(2048,256,512,provider!="fireworks")):
            events = await run(query)
        print("Tool sequence",[(e["type"],e.get("name")) for e in events])
        final = events[-1]
        assert final["type"] == "_final" and final["result"].get("file_path") == "Maple/receipt.txt", list(final["result"])
        assert len(requests)==1
        assert [ev["name"] for ev in events if ev["type"]=="tool_call"] == [rr.SEARCH,rr.READ]
        search = next(ev["data"] for ev in events if ev.get("name")==rr.SEARCH and ev["type"]=="tool_result")
        search_board = EvidenceBoard(query)
        search_board.update_from_tool(rr.SEARCH, {"query":"receipt.txt"}, search)
        assert "Maple" in search_board.to_compact_summary() and len(search["results"])==2
        search_board.update_from_tool(rr.READ,{"filepath":"missing.txt"},{"error":"File not found"})
        assert len(search_board.sources)==1
        board = EvidenceBoard(query)
        board.update_from_tool(rr.READ, final["args"], final["result"])
        summary = board.to_compact_summary()
        assert "4862" in summary and "7294" not in summary
        print("PASS missing read recovered and code verified from file")
        if provider:
            response = await original(messages=[dict(role="user",content=query + "\n" +
                summary + "\nReturn only the code.")],temperature=0, max_tokens=32,think=False)
            print("Readback",response.get("content","")[:65])
            assert "4862" in response["content"] and "7294" not in response["content"]
        for goal, answer in ((query,"1"),(query,"9"),(query,"2 or 1"),("Read receipt.txt","2"),
                             ("Read only receipt.txt","2"),("Read Maple/receipt.txt","2"),
                             ("Read Maple's other-receipt.txt","2")):
            with patch.object(pc,"limits",return_value=(2048,256,512,False)), patch.object(
                    llm_service,"chat_completion",return_value={"content":answer}):
                events = await run(goal)
            assert events[-1]["result"].get("error") and not any(e.get("type")=="tool_call" and
                    e.get("name")==rr.READ for e in events)
        with patch.object(pc,"limits",return_value=(2048,256,512,True)), patch.object(
                llm_service,"chat_completion",return_value={"content":"YES\nNO"}):
            assert not await rr.choose(query, ["Cedar/receipt.txt","Maple/receipt.txt"])
        print("PASS ambiguous, conflicting, invalid and restricted choices did not trigger reads")
