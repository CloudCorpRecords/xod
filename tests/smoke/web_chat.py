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

    gap = "--gap" in sys.argv
    if gap:
        from app.agent import search_coverage as coverage
        targets = coverage.subjects(question)
        assert targets == {"Harbor":"Harbor return policies","Linden":"Linden return policies"}
        for suffix in (" Search only once.", " Don’t send extra queries.", " No further searches.",
                       " Use my private notes.", " Only on example.org.", " At most one search."):
            assert not coverage.subjects(question + suffix), suffix
        assert coverage.subjects("Compare free trials for North Star and Pine Cone.") == {
            "North Star":"North Star free trials", "Pine Cone":"Pine Cone free trials"}
        assert coverage.subjects("alpha vs beta: monthly prices") == {
            "alpha":"alpha monthly prices", "beta":"beta monthly prices"}
        generic = dict(title="Harbor vs Linden", content="Harbor accepts returns for 28 days.")
        wrong = dict(title="Linden",content="Shipping takes 5 days. See store for return policies.")
        page_hit = dict(title="Linden",content="Linden accepts returns for 14 days.")
        assert coverage.missing(targets,question,[generic, wrong]) == {"Linden":"Linden return policies"}
        assert coverage.prioritized(targets,question,[wrong,page_hit,generic]) == [generic,page_hit,wrong]
        print("PASS mixed headlines, irrelevant quantities, source order and restricted requests")
    fail_followup = False
    all_missing = False
    async def search(q, *args):
        calls.append(q)
        if gap:
            if all_missing:
                return dict(provider="browser", results=[dict(title="Unverified",url=linden,snippet="60 days")])
            if "harbor" in q.lower():
                return dict(provider="browser", results=[
                    dict(title="Harbor", url=harbor, snippet="Outdated deadline 90 days"),
                    dict(title="Linden", url=linden, snippet="Old preview says 60 days")])
            if fail_followup:
                return dict(provider="browser", results=[], error="Provider unavailable")
            return dict(provider="browser", results=[dict(title="Linden", url=linden)])
        return dict(provider="browser", results=[
            dict(title="Harbor", url=harbor, snippet="Outdated deadline 90 days"),
            dict(title="Linden", url=linden, content=noise+"Linden allows returns within 14 days.\n"+noise),
            dict(title="Offers", url="https://offers.example/sale", snippet="Holiday offers. " * 40)])

    async def page(url, *args, **kwargs):
        reads.append(url)
        if not all_missing and gap and url == linden and "harbor" not in calls[-1].lower():
            return dict(ok=True, url=url, content=noise+"Linden allows returns within 14 days.\n"+noise)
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
        elif fail_followup:
            yield dict(type="content",content="Harbor allows 28 days [1].")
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
                if gap:
                    successful = calls.copy(), reads.copy(), prompts.copy()
                    fail_followup = True
                    count = len(calls)
                    response = await client.post("/api/chat", json={"messages":[dict(role="user",content=question)]})
                    response.raise_for_status()
                    failed = [json.loads(line[6:]) for line in response.text.splitlines() if line.startswith("data: ")]
                    partial = "".join(e.get("content","") for e in failed if e["type"]=="content")
                    assert len(calls) == count+2 and "confirm" in partial and "Linden" in partial, partial
                    body = prompts[-1]["messages"][-1]["content"]
                    assert "Unverified: Linden" in body and "60 days" not in body and "28 days" in body, body
                    assert any(e["type"]=="tool_result" and e.get("id")=="fast_gap_1" and
                               e["data"].get("error")=="Provider unavailable" for e in failed), [e["type"] for e in failed]
                    print("PASS exhausted retry leaves missing source explicit and withholds stale preview")
                    limited = question + " Search only once."
                    count = len(calls)
                    limited_response = await client.post("/api/chat",json={"messages":[dict(role="user",content=limited)]})
                    limited_response.raise_for_status()
                    assert len(calls) == count+1
                    print("PASS single-search constraint")
                    all_missing = True
                    count, requests = len(calls), len(prompts)
                    unavailable = await client.post("/api/chat", json={"messages":[dict(role="user",content=question)]})
                    unavailable.raise_for_status()
                    data = [json.loads(line[6:]) for line in unavailable.text.splitlines() if line.startswith("data: ")]
                    result = "".join(e.get("content","") for e in data if e["type"]=="content")
                    assert len(calls) == count+3 and len(prompts) == requests, (calls[count:],result)
                    assert "confirm" in result and "60 days" not in result and "http" not in result
                    print("PASS no accessible pages ends after one retry per subject without inventing a result")
                    calls, reads, prompts = successful
    if gap:
        assert len(calls)==(2 if provider else 6), calls
        assert all("linden" in q.lower() and "return" in q.lower() and "harbor" not in q.lower()
                   and "60" not in q for q in calls[1::2]), calls
        assert reads.count(harbor)==len(calls)//2 and reads.count(linden)==len(calls), reads
        assert all("60 days" not in str(kw["messages"]) for kw in prompts)
        print("PASS recovered missing comparison via focused search", calls[:2])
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
    print("PASS chat API, bounded prefill and answer")
    if "--follow" in sys.argv:
        sid = next(e["session_id"] for e in events if e["type"] == "session_info")
        await follow(app, sid, provider)


async def follow(app, sid, provider):
    from app.services import setup_wizard, storage
    import os
    if "--switch-to-local" in sys.argv:
        assert setup_wizard.choose("underkeel","llama3.2:1b",os.environ["XOD_UNDERKEEL_URL"]+"/v1",how="you")["success"]
        assert llm.llm_service.get_endpoint_info()["provider"]=="underkeel"
        provider = "underkeel"
    real = llm.llm_service.chat_completion
    models, searches, replies_seen = [], [], []
    async def answer(**kwargs):
        models.append(kwargs)
        if provider and kwargs.get("task") == "thread_answer":
            result = await real(**kwargs)
            replies_seen.append(result.get("_provider"))
            print("Live follow-up",provider,str(result["content"])[:100])
            return result
        return {"content":"not in any evidence"}
    async def stream(**kwargs):
        yield dict(type="content",content="No source")
    async def unavailable(*args, **kw):
        searches.append(args)
        return dict(results=[],error="offline")
    async def ask(q):
        response = await client.post("/api/chat",json={"session_id":sid,"messages":[dict(role="user",content=q)]})
        response.raise_for_status()
        events = [json.loads(line[6:]) for line in response.text.splitlines() if line.startswith("data: ")]
        assert not any(e["type"] in ("error","tool_call") for e in events), [e["type"] for e in events]
        return "".join(e["content"] for e in events if e["type"]=="content")
    with patch.object(search_providers,"search_for_chat",unavailable), patch.object(web_reader,"search",unavailable), \
            patch.object(llm.llm_service,"chat_completion",answer), patch.object(llm.llm_service,"stream_chat_completion",stream):
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),base_url="http://127.0.0.1") as client:
            longer = await ask("Which one gives me more time?")
            assert longer.startswith("Harbor gives you 14 days more.") and all(
                domain in longer for domain in ("harbor.example","linden.example")), longer[:200]
            first = await ask("What about the first one?")
            assert "28 days" in first and "harbor.example" in first and "14 days" not in first, first[:180]
            second = await ask("What about the other one?")
            assert "14 days" in second and "linden.example" in second and "28 days" not in second, second[:180]
    if provider:
        assert replies_seen == [provider,provider], replies_seen
    assert not searches and [kw["task"] for kw in models]==["thread_answer"]*2, (searches,len(models))
    for call, expected, excluded in zip(models, ["28 days","14 days"], ["14 days","28 days"]):
        body = str(call["messages"])
        assert expected in body and excluded not in body and "90 days" not in body and len(body)<900, body[:140]
    print("PASS same-session comparison, duration arithmetic and follow-ups without history replay or another search")
    from app.agent import comparison_reply as replies
    history = storage.get_session_messages(sid)
    q, a = history[:2]
    def replay(text, prior=None, shown=None):
        session = storage.create_session("test comparison")["id"]
        for record in prior if prior is not None else [q, a]:
            storage.add_message(session,record["role"],record["content"],tool_events=record.get("tool_events"))
        turn = storage.add_message(session, "user",text)
        visible = (shown or []) + [dict(role="user",content=text)]
        return replies.select(session,turn["id"],text,visible)
    assert replay("And the other one?")["notice"] == "Which did you mean, Harbor or Linden?"
    assert replay("Which is shorter?")["winner"]=="Linden"
    assert replay("And Harbor?")["name"] == "Harbor"
    assert not replay("What about the first one?", [])
    assert not replay("What about the first one?", shown=[dict(role="assistant",content="Different comparison")])
    assert not replay("What about the first one?",[q,a,dict(role="user",content="Stop"),dict(role="assistant",content="Ok")])
    assert not replay("Check the latest for the second one")
    with patch.object(replies,"time") as clock:
        clock.time.return_value=q["created_at"]+7200
        assert not replay("What about the first one?")
    import copy
    # Use the actual latest turn for the replay/identity check.
    other = storage.add_message(sid,"user","And the other one?")
    assert replies.select(sid,other["id"],other["content"],[other])["name"] == "Harbor"
    assert not replies.select(sid,"unrelated",other["content"],[other])
    assert not replies.select("other-session",other["id"],other["content"],[other])
    conflict = copy.deepcopy(a)
    event = next(e for e in conflict["tool_events"] if e["type"]=="tool_result" and e["id"]=="fast_0")
    event["data"]["results"].append(dict(url="https://harbor.example/alternate",content="Harbor allows returns within 90 days."))
    assert "reliably" in replay("Which one gives me more time?",[q,conflict])["notice"]
    assert "single supporting" in replay("What about the first one?",[q,conflict])["notice"]
    print("PASS ambiguous, conflicting, missing, unrelated and mismatched history")
