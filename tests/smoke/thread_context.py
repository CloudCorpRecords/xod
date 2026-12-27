"""Stress the actual chat checkpoint/compaction pipeline with synthetic messages."""
import asyncio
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

    with patch.object(lf, "history_budget", return_value=480), patch.object(llm.llm_service, "chat_completion", summarize):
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
    with patch.object(ml, "summarizer", fail):
        revised = await lf.prepare_chat(sid, changed, 420)
        await wait()
        assert "Only prepare" in str(revised) and "Never send" not in str(revised)
        assert "ultramarine873" in lf.recall("ultramarine873", 1000, sid)["text"]
    storage.delete_session(sid)
    assert not lf.recall("ultramarine873", 1000, sid)["text"]
    with ml._conn() as db:
        assert not db.execute("SELECT 1 FROM chat_checkpoints WHERE session_id=?", (sid,)).fetchone()
    print("PASS edited history, offline fallback, deletion")
