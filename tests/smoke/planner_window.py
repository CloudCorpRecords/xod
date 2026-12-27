"""Exercise planning and optionally dispatch verified read-only checks with --execute."""
from unittest.mock import patch
from app.agent import planner_context as pc
from app.agent.researcher import AgenticResearcher
from app.services import llm


async def exercise(provider):
    catalog = {"web_search":{"properties":{"query":{"type":"string"}}, "required":["query"]}}
    def lookup(text, prefix=""):
        return pc.lookup_proposal([{"content":"system " * 80}, {"content":prefix+"USER OBJECTIVE: "+text}], text, catalog)
    request = "Look up Harbor and Linden online. How many days does each store allow for returns?"
    assert lookup(request) and not lookup(request,"No network. ")
    for denied in ("Look up my account online", "Look up Harbor online then email the results",
                   "Look up Harbor online without opening pages", "Look up Harbor online and save it",
                   "Look up person@example.test online", "Find local files", "Look up Harbor in our inbox"):
        assert not lookup(denied), denied
    check, plan = lookup(request)
    step = plan["plan_steps"][0]
    assert step["tools"] == ["web_search"]
    assert all(word in step["tool_args"][0]["query"] for word in ("Harbor", "Linden", "returns"))
    assert "YES or NO" in check[0]["content"]
    print("PASS explicit online lookup boundaries and subject coverage")
    query = "Check CPU load and free disk space, then list my background jobs."
    engine = AgenticResearcher()
    engine.thread_reference = "Read only. Never stop a process.\n"
    stream = llm.llm_service.stream_chat_completion
    expected = ["computer_inspect_system", "computer_list_jobs"]
    requests = []
    original = llm.llm_service.chat_completion
    async def verify(**kw):
        requests.append(kw)
        assert kw["task"] == "planner_verify"
        text = kw["messages"][0]["content"]
        assert query in text and "Never stop" in text
        assert "computer inspect system" in text and "computer list jobs" in text
        result = await original(**kw) if provider else {"content":"YES"}
        print("Verification", result.get("_provider"), result.get("content"), pc.cost(kw["messages"]))
        return result
    async def capture(**kw):
        seen = kw["messages"]
        print("Prompt", seen[0]["content"], "estimate", pc.cost(seen), "output", kw["max_tokens"])
        assert query in seen[-1]["content"] and "Never stop" in seen[-1]["content"]
        assert pc.cost(seen) + kw["max_tokens"] + 256 <= 2048
        assert all(name in seen[0]["content"] for name in expected)
        assert "computer_run_command" not in seen[0]["content"]
        assert "computer_kill_process" not in seen[0]["content"]
        requests.append(kw)
        if provider:
            raw = ""
            async for event in stream(**kw):
                if event.get("type")=="content":
                    raw += event.get("content","")
                yield event
            print("Planner output", raw[:400])
        else:
            yield {"type":"content","content":'{"steps":["computer_inspect_system","computer_list_jobs"]}'}

    with patch.object(pc,"limits",return_value=(2048,256,512,provider!="fireworks")), patch.object(
            llm.llm_service,"stream_chat_completion",capture), patch.object(
            llm.llm_service,"chat_completion",verify):
        events = [ev async for ev in engine.deliberate_and_plan(query)]
    result = next((ev["deliberation"] for ev in events if ev["type"]=="deliberation_complete"), None)
    assert result, events[-2:]
    assert [s["tools"][0] for s in result["plan_steps"]] == expected, result
    print("PASS two-step plan", provider, "requests", len(requests))
    import sys
    if "--execute" in sys.argv:
        from host_execution import exercise as execute
        await execute(query, result)
    offered = {"read":{"required":["path"], "properties":{"path":{}}}}
    for invalid in ('{"steps":["read"]}', '{"steps":["unknown"]}', '{"steps":[{"tool":"read","args":{"path":"a"}}',
                    '{"steps":[{"tool":"read","args":{"path":"a","extra":1}}]}'):
        assert pc.parse(invalid, offered) is None, invalid
    offered["read"]["properties"]["path"] = {"type":"string"}
    assert not pc.parse('{"steps":[{"tool":"read","args":{"path":4}}]}', offered)
    assert pc.parse('{"steps":[{"tool":"read","args":{"path":"demo.txt"}}]}', offered)
    assert not pc.parse('{"steps":[{"tool":"read","args":{"path":"a"}},"not_enabled"]}', offered)
    print("PASS rejected truncated plans, disabled tools and invalid arguments")
    messages = [dict(role="system", content="Large " * 2000 + "\n   - web_search: Look up webpages.\nCONTEXT:"),
                dict(role="user", content="Search the web for delivery estimates")]
    with patch.object(pc,"limits",return_value=(2048,256,512,False)):
        fitted, output, choices = pc.fit(messages, messages[-1]["content"], None, 1500)
        assert "web_search" in choices and pc.cost(fitted) + output + 256 <= 2048
        assert fitted[-1] == messages[-1]
        try:
            pc.fit([messages[0], dict(role="user", content="Oversized " * 2000)], "Search the web", None, 1500)
        except ValueError:
            pass
        else:
            raise AssertionError("lost objective")
    print("PASS cloud window and oversized objective")

    tools = {"computer_list_jobs":{}, "computer_inspect_system":{}}
    sample = [{"role":"system","content":"Plan read-only operations using only these registered tools.\ncomputer_list_jobs() List background jobs.\n"
               "computer_inspect_system() CPU load and disk space."},
              {"role":"user","content":query}]
    assert not pc.read_proposal(sample, query, tools, True)  # "disk space" alone does not establish free space
    sample[0]["content"] = sample[0]["content"].replace("disk space", "free disk space")
    assert pc.read_proposal(sample, query, tools, True)
    assert not pc.read_proposal(sample, query + " Check all GPU temperatures.", tools, True)
    assert not pc.read_proposal(sample, query + " Stop the jobs.", tools, True)
    assert not pc.read_proposal(sample, query, {"computer_list_jobs":{}}, True)
    assert not pc.read_proposal(sample, query, tools, False)
    assert not pc.read_proposal(sample, query, {**tools, "computer_list_jobs":{"required":["path"]}}, True)
    print("PASS verification shortcut refuses unmatched work, mutations, missing tools and required arguments")
