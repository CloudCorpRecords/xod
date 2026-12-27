"""Real host probes and failure injection. Never log or prompt with local readings."""
import json
from unittest.mock import patch
import httpx

from app import main
from app.agent import host_checks as hc, researcher
from app.services.llm import llm_service


async def exercise(query, result):
    for extra in (" and stop them", " except CPU load", " and email it", " tomorrow", " for my application"):
        assert not hc.resolve(query + extra)
    assert not hc.resolve("Do not check CPU load")
    assert not hc.render("disk", {"disk":{"free_gb":0,"total_gb":0}})
    assert hc.render("cpu", {"cpu_percent":0})
    assert "secret" not in hc.render("jobs", {"jobs":[dict(name="test",status="running",command="secret")]})
    real = researcher.execute_tool
    calls = {}
    async def probe(name, args, **kw):
        assert name in (hc.SYSTEM, hc.JOBS) and name not in calls and args == ({"summary_only":True} if name == hc.SYSTEM else {})
        calls[name] = None
        if name == failure:
            raise RuntimeError("secret")
        calls[name] = await real(name, args, **kw)
        return calls[name]

    failure = None
    groups = hc.resolve(query)
    assert groups and list(groups) == [hc.SYSTEM, hc.JOBS]
    for invalid in (result["plan_steps"][:1], result["plan_steps"][::-1],
                    [dict(result["plan_steps"][0], tool_args=[{"extra": True}]), result["plan_steps"][1]]):
        rejected = [e async for e in hc.stream(groups, probe, None, proposed=dict(result, plan_steps=invalid))]
        assert not calls and rejected[-1]["type"] == "done"
    events = [e async for e in hc.stream(groups, probe, None, proposed=result)]
    assert list(calls) == list(groups), (result, hc.plan(groups))
    print("Readings", [list(v)[:6] if isinstance(v, dict) else type(v).__name__ for v in calls.values()])
    assert sum(e.get("status")=="completed" for e in events) == 2, [e.get("status") for e in events]
    print("PASS planner steps executed through real tools")
    with patch.object(researcher, "execute_tool", probe), patch.object(
            researcher.AgenticResearcher, "_maybe_prefetch", return_value=None) as web, patch.object(
            llm_service,"chat_completion",side_effect=AssertionError()) as llm, patch.object(
            llm_service,"stream_chat_completion",side_effect=AssertionError()) as stream:
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=main.app), base_url="http://127.0.0.1") as client:
            for failure in (None, hc.JOBS, hc.SYSTEM):
                calls.clear()
                response = await client.post("/api/chat",json={"messages":[dict(role="user",content=query)]})
                response.raise_for_status()
                events = [json.loads(s[6:]) for s in response.text.splitlines() if s.startswith("data: ")]
                text = "".join(e["content"] for e in events if e["type"]=="content")
                assert list(calls) == list(groups), [e["type"] for e in events]
                assert not web.called and not llm.called and not stream.called and "secret" not in text
                assert sum(e.get("status")=="failed" for e in events) == int(bool(failure))
                if failure != hc.SYSTEM:
                    assert f'{calls[hc.SYSTEM]["cpu_percent"]}%' in text
                    assert f'{calls[hc.SYSTEM]["disk"]["free_gb"]} GiB free' in text
                else:
                    assert "Could not verify cpu" in text and "GiB" not in text
                if failure != hc.JOBS:
                    assert hc.render("jobs", calls[hc.JOBS]) in text
                else:
                    assert "Could not verify jobs" in text and "No XOD" not in text
                print("PASS /api/chat", failure or "all", "no web or inference")
