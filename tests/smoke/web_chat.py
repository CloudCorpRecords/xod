"""Chat API, concurrent page reads, citations and a bounded model request."""
import asyncio
import json
import re
import sys
import time
from unittest.mock import patch
import httpx
from app.services import search_providers, web_reader, llm
from app.agent import planner_context as pc


async def exercise(app, provider):
    from app.agent.synthesis_context import fit_search
    base = [dict(role="system",content="Use only the pages provided."),
            dict(role="user",content="Older question" * 500),
            dict(role="assistant",content="Older answer" * 500),
            dict(role="user",content="Keep both deadlines. No personal details.\n")]
    blocks = ["[1] https://example.test/" + "a"*4000 + "\nNo room",
              "[2] https://example.test/terms\n" + "猫" * 900 + "\nHarbor returns within 28 days.\n" + "🌲" * 900,
              "[3] https://example.test/deadline\nLinden returns within 14 days."]
    fitted, tokens, visible = fit_search(base,blocks,"Harbor Linden returns",2400,(1024,192,192,True))
    assert visible == {2,3} and len(fitted)==2 and pc.cost(fitted)+tokens+192<=1024
    assert all(s in fitted[-1]["content"] for s in ("No personal details", "[2]", "[3]", "28 days", "14 days"))
    try:
        fit_search(base,blocks,"Harbor",2400,(256,128,64,True))
    except ValueError:
        pass
    else:
        raise AssertionError("insufficient budget")
    print("PASS Unicode, retained constraints, oversized URL, stable source indices and tiny budget")
    question = "Compare Harbor and Linden return policies. How many days does each store allow for returns?"
    harbor, linden = "https://harbor.example/returns", "https://linden.example/returns"
    noise = "Weekly newsletter and other promotions.\n" * 75
    calls, reads, prompts, warm = [], [], [], []

    async def search(q, *args):
        calls.append(q)
        return dict(provider="browser", results=[
            dict(title="Harbor", url=harbor, snippet="Outdated deadline 90 days"),
            dict(title="Linden", url=linden, content=noise+"Linden allows returns within 14 days.\n"+noise),
            dict(title="Offers", url="https://offers.example/sale", snippet="Holiday offers. " * 40)])

    async def page(url, *args, **kwargs):
        reads.append(url)
        if url != harbor:
            return dict(ok=False)
        await asyncio.sleep(.02)
        return dict(ok=True, url=url, content=noise+"Harbor allows returns within 28 days.\n"+noise)

    stream = llm.llm_service.stream_chat_completion
    async def record(**kw):
        prompts.append(kw)
        print("Model input estimate", pc.cost(kw["messages"]), "output", kw["max_tokens"], flush=True)
        if provider:
            timing = "--cpu-timing" in sys.argv
            if timing:
                assert provider == "underkeel"
                kw["temperature"] = 0
                started, first = time.monotonic(), None
            async for event in stream(**kw):
                if timing and first is None and event.get("type") == "content" and event.get("content"):
                    first = time.monotonic() - started
                yield event
            if timing:
                import os
                total = time.monotonic() - started
                async with httpx.AsyncClient(trust_env=False) as status_client:
                    status = (await status_client.get(os.environ["XOD_UNDERKEEL_URL"] + "/api/status")).json()
                assert first and status["last_prefill_ms"] > 0 and status["prefix_hits"] == 0, str(list(status))
                print("CPU_TIMING", json.dumps(dict(first_s=round(first,3), total_s=round(total,3),
                      prefill_ms=status["last_prefill_ms"], execution=status.get("execution_path"),
                      model=status["loaded_model"], quant=status["quant"])),flush=True)
        elif len(prompts) == 2:
            yield dict(type="content",content="Harbor 28 days [1]. Linden 14 days [2].")
        elif len(prompts) == 5:
            yield dict(type="content",content="Harbor 28 days. Linden 14 days.")

    async def prefill(messages):
        warm.append(messages)
        return True

    with patch.object(search_providers, "search_for_chat", search), patch.object(web_reader,"search",search), \
            patch.object(web_reader,"read_page",page), patch.object(llm.llm_service,"prefill",prefill), \
            patch.object(pc,"limits",return_value=(1024,192,192,provider!="fireworks")), \
            patch.object(llm.llm_service,"stream_chat_completion",record):
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1") as client:
            response = await client.post("/api/chat", json={"messages":[dict(role="user",content=question)]})
            response.raise_for_status()
            events = [json.loads(line[6:]) for line in response.text.splitlines() if line.startswith("data: ")]
            if not provider:
                empty = await client.post("/api/chat", json={"messages":[dict(role="user",content=question)]})
                empty.raise_for_status()
                errors = [json.loads(line[6:]) for line in empty.text.splitlines() if line.startswith("data: ")]
                assert any(e["type"]=="error" and "two attempts" in e["content"] for e in errors), str(errors[-3:])[:300]
                print("PASS empty retries report an error")
                plain = await client.post("/api/chat", json={"messages":[dict(role="user",content=question)]})
                plain.raise_for_status()
                parts = [json.loads(line[6:]) for line in plain.text.splitlines() if line.startswith("data: ")]
                text = "".join(e.get("content","") for e in parts if e["type"]=="content")
                assert harbor in text and linden in text and "offers.example" not in text, text
                print("PASS missing citations use opened pages without unrelated previews")
    assert calls and harbor in reads and linden in reads, (calls,reads,[e["type"] for e in events])
    assert not any(e["type"]=="error" for e in events), str(events[-3:])[:350]
    assert len(prompts)==(1 if provider else 5), len(prompts)
    for kw in prompts:
        assert pc.cost(kw["messages"]) + kw["max_tokens"] + 192 <= 1024
        body = kw["messages"][-1]["content"]
        assert all(v in body for v in (harbor,linden,question,"28 days","14 days")), body[:500]
        assert "90 days" not in body and body.index(harbor) < body.index(linden)
    assert all(pc.cost(m) <= 640 for m in warm)
    answer = "".join(e.get("content","") for e in events if e.get("type")=="content")
    print("Answer", provider, answer[:260])
    for name,days in (("Harbor",28),("Linden",14)):
        assert re.search(rf"{name}\D{{0,65}}{days}\b",answer,re.I), answer[:180]
    if not provider:
        assert "[1] [Harbor](" + harbor in answer and "[2] [Linden](" + linden in answer
    print("PASS chat API, provider content after failed reread, bounded prefill and answer")
