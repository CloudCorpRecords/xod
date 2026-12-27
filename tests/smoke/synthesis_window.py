"""Probe the final answer envelope with synthetic data only."""
from unittest.mock import patch
from app.agent.evidence import EvidenceBoard
from app.agent import planner_context as pc, synthesis_context as sc
from app.services.llm import llm_service


async def exercise(provider):
    query = "What are the pickup codes for Cedar and Maple?"
    board = EvidenceBoard(query)
    noise = "Archived unrelated delivery receipt.\n" * 900
    for name, code in (("Cedar", "7294"), ("Maple", "4862")):
        board.update_from_tool("fs_read_workspace_file", {}, {
            "file_path":name + ".txt", "content":noise + f"{name} pickup code is {code}.\n" + noise})
    board.update_from_tool("computer_read_file", {"filepath":"backup.txt"},
                           {"success":False, "error":"Backup unavailable"})
    summary = board.to_compact_summary()
    assert "7294" in summary and "4862" in summary
    messages = [dict(role="system", content="Answer the question from the supplied sources."),
                dict(role="assistant", content=noise),
                dict(role="user", content=summary + "\n" + query)]
    with patch.object(pc, "limits", return_value=(1024, 192, 192, provider!="fireworks")):
        fitted, tokens = sc.fit(messages, board, query, query, "Only give the two codes, Cedar first.")
        prompt = fitted[-1]["content"]
        assert all(v in prompt for v in ("Cedar first","7294","4862","Cedar.txt","Maple.txt",
                                         "FAILED","Backup unavailable", query))
        assert pc.cost(fitted) + tokens + 192 <= 1024
        assert messages[1]["content"] == noise
        for length in (200, 500, 1200):
            item = EvidenceBoard(query)
            item.update_from_tool("browser_observe", {}, {"url":"https://example.test/demo",
                "text":"猫" * length + "\nCedar pickup code is 1234.\n" + "🌲" * length})
            compact, budget = sc.fit(messages, item, query, query)
            assert "1234" in compact[-1]["content"] and pc.cost(compact) + budget + 192 <= 1024
        try:
            sc.fit(messages, board, query, noise)
        except ValueError:
            pass
        else:
            raise AssertionError("oversized constraints silently dropped")
        print("PASS source coverage, failed check, Unicode, oversized constraints",pc.cost(messages),"to",pc.cost(fitted))
    browser = EvidenceBoard(query)
    for title, code in (("Cedar","7294"), ("Maple","4862")):
        browser.update_from_tool("browser_observe", {}, {"url":"https://example.test/" + title,
            "text":noise + f"{title} pickup code is {code}.\n" + noise})
    assert "7294" in browser.sources[0]["snippet"] and "4862" in browser.sources[1]["snippet"]
    candidates = [{"function":{"name":"read", "parameters":{"required":["path"],
                   "properties":{"path":{"type":"string"}}}}}]
    with patch.object(pc, "limits", return_value=(1024,192,192,False)):
        turns, budget, schemas = sc.followup("Check progress", board, query, candidates,"No writes.", 900)
        assert pc.cost(turns) + budget + 192 <= 1024
        assert all(v in turns[-1]["content"] for v in ("Backup unavailable","No writes.","read(path)",query))
        decision = dict(action="tool_call", tool_name="read",tool_args={"path":"check.txt"})
        assert sc.valid_action(decision, schemas)
        for bad in (dict(tool_name="write"),dict(tool_args={}),dict(tool_args={"path":3}),dict(tool_args=None)):
            assert not sc.valid_action(dict(decision, **bad), schemas)
        print("PASS follow-up limits, failure visibility, tool allowlist, argument checks and earlier browser source")
    if provider:
        answer = ""
        async for event in llm_service.stream_chat_completion(
                messages=fitted, max_tokens=tokens, temperature=0, think=False):
            assert event.get("type") != "error", str(event)[:150]
            if event.get("type") == "content":
                answer += event.get("content","")
        print("Answer",provider,answer[:150])
        assert 0 <= answer.find("7294") < answer.find("4862")
