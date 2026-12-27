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
    await compare_pages(provider)


async def compare_pages(provider):
    query = "How many days do Harbor and Linden allow for returns? Give both store names and deadlines."
    board = EvidenceBoard(query)
    noise = "Store hours and directions.\n" * 140
    harbor = "https://harbor.example/returns"
    linden = "https://linden.example/returns"
    hits = [dict(title="Other store", url=f"https://directory.example/{i}", snippet=noise[:300])
            for i in range(14)]
    hits.extend([dict(url=harbor, title="Harbor terms", snippet="Harbor returns within 90 days.",
                      content=noise + "Harbor allows returns within 28 days.\n" + noise),
                 dict(url=linden, title="Linden terms", snippet="Linden returns within 60 days.")])
    board.update_from_tool("web_search", {"query":query}, {"results":hits, "pages_read":1})
    board.update_from_tool("web_scrape", {"url":linden}, dict(url=linden, title="Linden terms",
                           content=noise + "Linden allows returns within 14 days.\n" + noise))
    assert all(any(s["url"] == url and days in s["snippet"] for s in board.sources)
               for url, days in ((harbor, "28 days"), (linden, "14 days"))), "page reads lost behind search snippets"
    messages = [dict(role="system", content="Answer briefly using verified page text."),
                dict(role="user", content=noise + query)]
    with patch.object(pc, "limits", return_value=(1024,192,192,provider!="fireworks")):
        fitted, reserve = sc.fit(messages, board, query, query)
        follow, budget, _ = sc.followup("Decide whether additional research is needed.", board, query, [], "", 192)
        for prompt, tokens in ((fitted, reserve), (follow, budget)):
            body = prompt[-1]["content"]
            assert all(value in body for value in (harbor, linden, "28 days", "14 days")), body[:450]
            assert "90 days" not in body and "60 days" not in body
            assert pc.cost(prompt) + tokens + 192 <= 1024
    if provider:
        reply = await llm_service.chat_completion(messages=fitted, max_tokens=reserve, temperature=0, think=False)
        assert reply["_provider"] == provider
        result = reply["content"].lower()
        print("Return terms", provider, result[:140])
        assert all(word in result for word in ("harbor", "linden", "28", "14"))
        assert "90" not in result and "60" not in result
    print("PASS page text supersedes snippets across follow-up and final answer")
    board.update_from_tool("web_search", {}, {"results":[dict(url=linden, snippet="Wrong: 99 days")]})
    board.update_from_tool("web_scrape", {}, {"url":harbor, "content":"Harbor allows returns within 21 days."})
    board.update_from_tool("web_search", {}, {"results":[dict(url=f"https://other.example/{i}",
                           content="Store hours and special offers.") for i in range(28)]})
    with patch.object(pc, "limits", return_value=(1024,192,192,True)):
        compact, reserve = sc.fit(messages, board, query, query)
        follow, budget, _ = sc.followup("Check the evidence", board, query, [], "", 192)
        for prompt, tokens in ((compact, reserve), (follow, budget)):
            body = prompt[-1]["content"]
            assert all(x in body for x in (harbor, linden, "21 days", "14 days")), body
            assert not any(x in body for x in ("99 days", "28 days")), body
            assert pc.cost(prompt) + tokens + 192 <= 1024
        assert "page excerpts omitted" in compact[-1]["content"]
    print("PASS repeated reads, source ranking and explicit omissions under pressure")
