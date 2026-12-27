"""Stress the actual chat checkpoint/compaction pipeline with synthetic messages."""
import asyncio
import time
from unittest.mock import patch

from app.services import llm, storage, memory_layers as ml, longform_context as lf


async def exercise(provider=None):
    sid = storage.create_session("Context stress")["id"]
    rows = [{"role":"system", "content":"Keep the original application open."}]
    for i in range(70):
        rows.append({"role": "user" if i % 2 == 0 else "assistant",
                     "content": f"Turn {i}. " + "synthetic background " * 45})
    rows[7]["content"] = "Never send an application. Leave it open for review."
    rows[24]["content"] = "Project ultramarine873 is on the east coast."
    rows.append({"role":"user","content":"Continue the draft."})
    from app.services import long_execution
    with patch.object(long_execution, "load", return_value={"enabled":False}), patch.object(
            long_execution, "endpoint", side_effect=[{"provider":"fireworks", "context_length":64000},
                                                   {"provider":"underkeel", "context_length":1024},
                                                   {"provider":"fireworks", "context_length":2048}]):
        assert [lf.history_budget() for _ in range(3)] == [24000, 512, 1024]
        print("PASS provider swap recomputes history budget from each advertised context")
    original = llm.llm_service.chat_completion
    calls = []
    release = asyncio.Event()
    async def summarize(**kw):
        assert kw["task"] == "checkpoint"
        size = sum(map(lf._cost, kw["messages"]))
        assert size <= 480 and kw["max_tokens"] <= 160, size
        assert "Never send" in str(kw["messages"])
        await release.wait()
        if provider:
            reply = await original(**kw)
            assert reply.get("_provider") == provider and reply.get("content"), str(reply)[:90]
        else:
            reply = {"content":"Older summary omitting all restrictions."}
        calls.append(size)
        return reply

    async def wait():
        for _ in range(2400):
            if sid not in ml._refreshing_sessions:
                return
            await asyncio.sleep(.1)
        raise AssertionError("checkpoint did not finish")

    def verify(fitted):
        assert fitted[0] == rows[0] and fitted[-1] == rows[-1]
        assert sum(map(lf._cost, fitted)) <= 480
        assert "Never send an application" in lf.render_messages(fitted)
        assert "ultramarine873" in lf.recall("ultramarine873", 1000, sid)["text"]

    with patch.object(lf, "_local_context", return_value=False), patch.object(
            lf, "history_budget", return_value=480), patch.object(llm.llm_service, "chat_completion", summarize):
        cold = await asyncio.wait_for(lf.prepare_chat(sid, rows), 5)
        verify(cold)
        assert not calls and sid in ml._refreshing_sessions
        release.set()
        await wait()
        assert len(calls) == 1, calls
        warm = await lf.prepare_chat(sid, rows)
        verify(warm)
        assert sid not in ml._refreshing_sessions
        print("PASS cold + warm, model", provider, "checkpoint input estimate", calls[0], "archive and constraints intact")
    changed = [*rows]
    changed[7] = dict(role="user", content="Only prepare a local report.")
    async def fail(*args):
        raise RuntimeError("simulated offline")
    with patch.object(lf, "_local_context", return_value=False), patch.object(ml, "summarizer", fail):
        revised = await lf.prepare_chat(sid, changed, 420)
        await wait()
        assert "Only prepare" in str(revised) and "Never send" not in str(revised)
        assert "ultramarine873" in lf.recall("ultramarine873", 1000, sid)["text"]
    storage.delete_session(sid)
    assert not lf.recall("ultramarine873", 1000, sid)["text"]
    with ml._conn() as db:
        assert not db.execute("SELECT 1 FROM chat_checkpoints WHERE session_id=?", (sid,)).fetchone()
    print("PASS edited history, offline fallback, deletion")


async def latency(provider):
    """Measure contention on one warmed inference server. No real conversations."""
    sid = storage.create_session("Model contention")["id"]
    rows = [{"role":"user" if i % 2 == 0 else "assistant",
             "content":f"Round {i} of inventory review. " + "Packing labels were checked. " * 18}
            for i in range(70)]
    rows[0]["content"] = "Prepare the delivery manifest."
    rows[12]["content"] = "Never send the manifest."
    rows[33]["content"] = "For Halcyon247 the selected color was violet."
    rows.append({"role":"user", "content":"What color was selected for Halcyon247? Reply with just the color."})
    original = llm.llm_service.chat_completion
    async def short():
        before = time.monotonic()
        response = await original(messages=[{"role":"user","content":"Reply YES."}],
                                  temperature=0, max_tokens=4, think=False)
        assert response.get("_provider") == provider and response.get("content")
        return time.monotonic() - before
    if provider:
        await short()
        print("Idle seconds", round(await short(), 2))
    calls = []
    async def measure(**kw):
        calls.append(kw["task"])
        if not provider:
            return {"content":"Summary only"}
        kw["max_tokens"] = min(32, kw["max_tokens"])
        return await original(**kw)
    with patch.object(llm.llm_service, "chat_completion", measure), patch.object(lf, "history_budget", return_value=320):
        started = time.monotonic()
        fitted = await lf.prepare_chat(sid, rows)
        print("Fit seconds", round(time.monotonic()-started, 3), "context calls", calls,
              "contains answer", "violet" in str(fitted))
        if provider:
            await asyncio.sleep(.5)
            print("Foreground seconds", round(await short(), 2), "still summarizing", sid in ml._refreshing_sessions)
        for _ in range(1800):
            if sid not in ml._refreshing_sessions:
                break
            await asyncio.sleep(.1)
        assert sid not in ml._refreshing_sessions
        assert "violet" in str(fitted) and "Never send the manifest." in str(fitted)
        assert sum(map(lf._cost, fitted)) <= 320
        if provider == "underkeel":
            assert not calls, calls
        if provider:
            result = await original(messages=fitted, temperature=0, max_tokens=10, think=False)
            assert result.get("_provider") == provider
            print("Answer", result.get("content", "")[:80])
            assert "violet" in result.get("content", "").lower()
        print("PASS relevant fact, original constraint and current request in compact context")


async def chat_recall(app, provider):
    import httpx
    import json
    from app.agent.researcher import AgenticResearcher

    history = [{"role":"user" if i % 2 == 0 else "assistant",
                "content":f"Inventory round {i}. " + "Packing labels checked. " * 10}
               for i in range(70)]
    history[0]["content"] = "Prepare the delivery manifest."
    history[12]["content"] = "Never send the manifest."
    history[33]["content"] = "For Halcyon247 the selected color was violet."
    history[58]["content"] = "The selected color for Borealis42 was yellow."
    query = "What color was selected for Halcyon247? Reply with just the color."
    history.append({"role":"user", "content":query})
    calls = []
    real = llm.llm_service.chat_completion
    async def completion(**kw):
        text = str(kw["messages"])
        print("Call",kw.get("task"),len(text),"chars, fact present:", "violet" in text)
        if kw.get("task") == "checkpoint":
            return {"content":"Earlier inventory checks."}
        calls.append(kw)
        if provider and kw.get("task") == "thread_answer":
            result = await real(**kw)
            assert result["_provider"] == provider
            print("Reply",provider,result.get("content","")[:60])
            return result
        return {"content":"violet" if "violet" in text else "Unknown"}
    streams = []
    async def stream(**kw):
        streams.append(kw)
        text = str(kw["messages"])
        print("Stream", kw.get("task"),len(text),"chars, fact present:", "violet" in text)
        if kw.get("task") == "planner":
            content = json.dumps({"decision":"direct_answer", "direct_response":"Inventory context present.",
                                  "plan_steps":[], "thought":"", "task_focus":"general"})
        else:
            content = "Inventory context present."
        yield {"type":"content","content":content}
    started = time.monotonic()
    with patch.object(lf,"history_budget",return_value=1200), patch.object(
            AgenticResearcher, "_maybe_prefetch", return_value=None) as prefetch, patch.object(
            llm.llm_service,"chat_completion",completion), patch.object(llm.llm_service,"stream_chat_completion",stream):
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),base_url="http://127.0.0.1") as client:
            response = await client.post("/api/chat",json={"messages":history})
            response.raise_for_status()
            events = [json.loads(line[6:]) for line in response.text.splitlines() if line.startswith("data: ")]
            reply = "".join(e.get("content","") for e in events if e["type"]=="content")
            print("Answer",reply[:100],"seconds",round(time.monotonic()-started,2))
            assert reply.lower().strip(". ") == "violet", str(events)[-400:]
            assert len(calls) == 1 and calls[0]["task"] == "thread_answer" and not prefetch.called
            assert "yellow" not in str(calls[0]["messages"]) and "Packing labels" not in str(calls[0]["messages"])
            print("PASS chat endpoint recovered the specific answer without web prefetch")
            if provider:
                return
            from app.agent import thread_answer
            for other in ("What color was selected for Halcyon247? Send it to the team.",
                          "What is the current color of Halcyon247?", "Please update the color for Halcyon247.",
                          "Who won the match?", "What password was selected for Halcyon247?"):
                assert not thread_answer.select(history[:-1]+[dict(role="user",content=other)])
            for conflict in ("The color for Halcyon247 was black.", "Actually use orange for Halcyon247."):
                assert not thread_answer.select(history[:-1]+[dict(role="user",content=conflict),history[-1]])
            assert not thread_answer.select([dict(role="tool", content=history[33]["content"]), history[-1]])
            async def invented(**kw):
                return {"content":"orange"}
            with patch.object(llm.llm_service, "chat_completion", invented):
                fallback = await thread_answer.answer(query, history[33]["content"])
                assert "violet" in fallback and "orange" not in fallback
            print("PASS actions, conflict, corrections, unsupported answer and tool data")
            streams.clear()
            other = "How does the Halcyon247 choice affect our manifest?"
            turns = history[:-1] + [dict(role="user",content=other)]
            response = await client.post("/api/chat",json={"messages":turns})
            assert streams and streams[0]["task"] == "router", response.text[-400:]
            assert not prefetch.called
            researcher = AgenticResearcher()
            researcher.thread_reference = lf.window_reference(turns)
            plan = [ev async for ev in researcher.deliberate_and_plan(other, history[:-1])]
            assert any(ev.get("type") == "deliberation_complete" for ev in plan), plan[-1:]
            assert streams[-1]["task"] == "planner"
            for call in (streams[0], streams[-1]):
                prompt = call["messages"][-1]["content"]
                assert "Never send the manifest." in prompt and "violet" in prompt and other in prompt, prompt[-800:]
            print("PASS router and planner carry earlier constraints and evidence")
