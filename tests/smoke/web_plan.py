"""Real planner, web tool and final answer. Only the search transport is a fixture."""
from unittest.mock import patch
import re
import time

from app.agent import planner_context as pc, synthesis_context as sc, tools
from app.agent.evidence import EvidenceBoard
from app.agent.researcher import AgenticResearcher
from app.services import web_reader, llm


async def exercise(provider):
    assert provider
    query = "Look up Harbor and Linden online. How many days does each store allow for returns?"
    stores = {"Harbor": 28, "Linden": 14}
    engine = AgenticResearcher()
    board = EvidenceBoard(query)
    engine.thread_reference = ""
    calls = []

    async def search(query, **kwargs):
        calls.append(query)
        noise = "Weekly newsletter and other promotions.\n" * 90
        rows = [dict(title=key, url="https://" + key.lower() + ".example/returns",
                     snippet="Old return deadline 90 days", content=noise +
                     f"{key} allows returns within {value} days.\n" + noise)
                for key, value in stores.items() if key.lower() in query.lower()]
        assert rows, query
        return dict(provider="browser", results=rows, pages_read=len(rows))

    with patch.object(pc, "limits", return_value=(2048,256,384,provider!="fireworks")), \
            patch.object(web_reader, "search_and_read", search), \
            patch.object(tools.tavily_client, "search", search), \
            patch.object(tools.you_client, "search", search), \
            patch.object(tools.you_client, "is_configured", return_value=True):
        started = time.monotonic()
        events = [ev async for ev in engine.deliberate_and_plan(query)]
        print("Planner seconds", round(time.monotonic() - started, 1), flush=True)
        plan = next((ev["deliberation"] for ev in events if ev["type"] == "deliberation_complete"), {})
        steps = plan.get("plan_steps", [])
        print("Plan", provider, str(steps)[:420], flush=True)
        assert steps, str(events[-1])[:240]
        for step in steps:
            for name, args in zip(step["tools"], step["tool_args"]):
                assert name in {"web_search", "tavily_search", "you_search"} and len(calls) < 4, name
                result = await tools.execute_tool(name, args)
                assert result.get("pages_read"), str(result)[:150]
                board.update_from_tool(name, args, result)
        assert len(board.web_pages) == 2, calls
        messages = [dict(role="system", content="Answer the user in two lines. Use the page text only."),
                    dict(role="user", content="\n".join(board.web_pages.values()) + "\n" + query)]
        with patch.object(pc, "limits", return_value=(1024,192,192,provider!="fireworks")):
            prompt, tokens = sc.fit(messages, board, query, query)
        assert pc.cost(prompt) + tokens + 192 <= 1024
        assert "90 days" not in str(prompt)
        response = await llm.llm_service.chat_completion(messages=prompt, temperature=0, max_tokens=tokens, think=False)
        answer = response["content"]
        print("Answer", provider, answer[:160])
        assert response["_provider"] == provider
        for store, value in stores.items():
            assert re.search(rf"{store}\D{{0,60}}{value}\b", answer, re.I), answer[:200]
        print("PASS model planned or verified searches, executed web tool and compared both page reads")
