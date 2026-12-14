"""
The JIT sub-agent swarm (app/agent/swarm.py) with scripted models and fake tools:
multi-hop chaining over fed-back tool results, blocked-tool feedback to the model,
model-stream errors surfacing as error results (never fake success), hop-budget
exhaustion reported as partial, per-agent timeouts, one bad spec not killing the
swarm, and cancellation of workers when the consumer stops reading. No real model.

  python tests/smoke/run_swarm_harness_test.py
"""
import asyncio
import json
import os
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
os.environ.setdefault("XOD_SPEECH", "off")  # tests never reach the speakers
sys.path.insert(0, str(ROOT))
TMP = tempfile.mkdtemp(prefix="xod-swarm-")
os.environ["XOD_DATA_DIR"] = os.path.join(TMP, "data")

from app.agent import swarm  # noqa: E402
from app.agent.swarm import SubAgent, SubAgentSpec, SwarmCoordinator  # noqa: E402

failures, passed = [], 0


def check(name, ok, detail=""):
    global passed
    if ok:
        passed += 1
        print(f"  ✓ {name}")
    else:
        failures.append(name)
        print(f"  ✗ {name}  {str(detail)[:300]}")


# ------------------------------------------------------------------ fakes
def fake_endpoint(tier="local", model_override=None):
    return {"tier_resolved": "local", "model": "fake-model", "tier_display": "Local Fake"}


def tc(name, args=None, i=0):
    return {"id": f"call_{name}_{i}", "type": "function",
            "function": {"name": name, "arguments": json.dumps(args or {})}}


def scripted_llm(script):
    """script: list of steps; each step is (tool_calls, content) or a callable
    taking messages and returning (tool_calls, content). Steps are consumed in
    order per agent instance; the last step repeats."""
    state = {"i": 0, "seen_messages": []}

    async def fake_deliberate_stream(messages, tools=None, tool_choice="auto",
                                     temperature=0.2, endpoint_override=None):
        state["seen_messages"].append([dict(m) for m in messages])
        step = script[min(state["i"], len(script) - 1)]
        state["i"] += 1
        calls, content = step(messages) if callable(step) else step
        yield {"type": "deliberation_complete", "tool_calls": calls, "content": content}

    return fake_deliberate_stream, state


TOOL_RESULTS = {
    "fs_list_workspace_files": {"total_files": 3, "subpath": ""},
    "fs_read_workspace_file": {"total_lines": 10, "size_bytes": 100},
    "fs_search_workspace": {"total_matches": 2},
}
tool_calls_made = []


async def fake_execute_tool(name, args, active_workspace_path=None):
    tool_calls_made.append((name, args))
    return dict(TOOL_RESULTS.get(name, {"ok": True}))


def install(llm_fake, endpoint_fake=fake_endpoint):
    swarm.llm_service.resolve_endpoint_for_tier = endpoint_fake
    swarm.llm_service.deliberate_stream = llm_fake
    swarm.execute_tool = fake_execute_tool


def spec(tools, max_hops=2, sid="sub_test", name="Test Agent"):
    return SubAgentSpec(id=sid, name=name, role="Tester", objective="Do the test thing",
                        tools=tools, tier="local", max_hops=max_hops)


async def run_one(sp, llm_fake):
    install(llm_fake)
    agent = SubAgent(sp)
    q = asyncio.Queue()
    result = await agent.execute(q)
    events = []
    while not q.empty():
        events.append(q.get_nowait())
    return result, events


# ------------------------------------------------------------------ T1 multi-hop chaining
print("T1 sub-agent chains dependent tool steps over fed-back results")
del tool_calls_made[:]


def hop2(m):
    # Only reachable if hop 1's tool result was fed back into the messages.
    tool_msgs = [x for x in m if x.get("role") == "tool"]
    assert tool_msgs and "total_files" in tool_msgs[0]["content"], "tool result not fed back"
    return [tc("fs_read_workspace_file", {"path": "config.py"}, 1)], ""


llm, state = scripted_llm([
    ([tc("fs_list_workspace_files", {}, 0)], ""),
    hop2,
    ([], "Read the config: it is 10 lines."),
])
res, _ = asyncio.run(run_one(spec(["fs_list_workspace_files", "fs_read_workspace_file"], max_hops=4), llm))
check("completed after chaining", res.status == "completed", res.status)
check("findings are the model's own synthesis", res.findings == "Read the config: it is 10 lines.", res.findings)
check("both tools executed in order", [c[0] for c in tool_calls_made] == ["fs_list_workspace_files", "fs_read_workspace_file"], tool_calls_made)
check("three deliberations happened", state["i"] == 3, state["i"])

# ------------------------------------------------------------------ T2 blocked tool feedback
print("T2 a tool outside the pruned space is reported back, not silently dropped")
del tool_calls_made[:]


def after_block(m):
    tool_msgs = [x for x in m if x.get("role") == "tool"]
    assert tool_msgs and "not available to this agent" in tool_msgs[0]["content"], tool_msgs
    return [], "Understood, staying in my lane."


llm, _ = scripted_llm([
    ([tc("computer_run_command", {"command": "ls"}, 0)], ""),
    after_block,
])
res, _ = asyncio.run(run_one(spec(["fs_read_workspace_file"]), llm))
check("agent recovered inside its action space", res.status == "completed" and res.findings == "Understood, staying in my lane.", (res.status, res.findings))
check("blocked tool never executed", tool_calls_made == [], tool_calls_made)

print("T2b blocked calls with no budget left are partial, never a fake completion")
llm, _ = scripted_llm([([tc("computer_run_command", {"command": "ls"}, 0)], "")])
res, _ = asyncio.run(run_one(spec(["fs_read_workspace_file"], max_hops=1), llm))
check("status is partial", res.status == "partial", res.status)
check("findings do not claim verified observations", "verified observations" not in res.findings, res.findings)

# ------------------------------------------------------------------ T3 stream error is an error
print("T3 a model-stream error event becomes an error result")


async def error_llm(messages, tools=None, tool_choice="auto", temperature=0.2, endpoint_override=None):
    yield {"type": "error", "content": "Missing API key for FAKE. Please open Settings."}


res, events = asyncio.run(run_one(spec(["fs_read_workspace_file"]), error_llm))
check("status is error", res.status == "error", res.status)
check("error carries the stream's message", res.error and "Missing API key" in res.error, res.error)
check("an error status event was emitted", any(e.get("status") == "error" for e in events), events)

# ------------------------------------------------------------------ T4 hop exhaustion is partial
print("T4 running out of hops after tool use is partial with the evidence gathered")
del tool_calls_made[:]
llm, _ = scripted_llm([([tc("fs_list_workspace_files", {}, 0)], "")])
res, _ = asyncio.run(run_one(spec(["fs_list_workspace_files"], max_hops=1), llm))
check("status is partial", res.status == "partial", res.status)
check("findings carry the gathered evidence", "Partial findings" in res.findings and "Listed 3 files" in res.findings, res.findings)

# ------------------------------------------------------------------ T5 timeout + bad spec isolation
print("T5 one hung agent times out and one bad spec errors; the swarm still completes")


async def mixed_llm(messages, tools=None, tool_choice="auto", temperature=0.2, endpoint_override=None):
    system = messages[0]["content"]
    if "Hang Agent" in system:
        await asyncio.sleep(60)
        yield {"type": "deliberation_complete", "tool_calls": [], "content": "too late"}
    else:
        yield {"type": "deliberation_complete", "tool_calls": [], "content": "Fast findings."}


# Bad-spec isolation needs construction to fail for one spec only: patch the
# SubAgent constructor path by tier via resolve_endpoint_for_tier.
def flaky_endpoint(tier="local", model_override=None):
    if tier == "broken":
        raise RuntimeError("endpoint resolution exploded")
    return fake_endpoint(tier, model_override)


install(mixed_llm, endpoint_fake=flaky_endpoint)
swarm.AGENT_TIMEOUT_SEC = 0.5
specs = [
    SubAgentSpec(id="sub_fast", name="Fast Agent", role="Tester", objective="Be fast",
                 tools=["fs_read_workspace_file"], tier="local"),
    SubAgentSpec(id="sub_hang", name="Hang Agent", role="Tester", objective="Hang",
                 tools=["fs_read_workspace_file"], tier="local"),
    SubAgentSpec(id="sub_bad", name="Bad Agent", role="Tester", objective="Break",
                 tools=["fs_read_workspace_file"], tier="broken"),
]


async def run_swarm():
    coord = SwarmCoordinator()
    events = []
    async for ev in coord.run_swarm_stream(specs):
        events.append(ev)
    return events


t0 = time.time()
events = asyncio.run(run_swarm())
elapsed = time.time() - t0
complete = [e for e in events if e.get("type") == "swarm_complete"]
check("swarm_complete arrived", len(complete) == 1, [e.get("type") for e in events])
check("swarm was not stalled by the hung agent", elapsed < 10, elapsed)
by_id = {r["id"]: r for r in complete[0]["results"]} if complete else {}
check("fast agent completed", by_id.get("sub_fast", {}).get("status") == "completed", by_id)
check("hung agent timed out", by_id.get("sub_hang", {}).get("status") == "timeout", by_id)
check("bad spec is an error result, not a crashed stream", by_id.get("sub_bad", {}).get("status") == "error", by_id)
swarm.AGENT_TIMEOUT_SEC = 180.0

# ------------------------------------------------------------------ T6 consumer cancellation
print("T6 closing the stream cancels the workers (no orphaned sub-agents)")
cancelled = {"hit": False}


async def hang_llm(messages, tools=None, tool_choice="auto", temperature=0.2, endpoint_override=None):
    try:
        await asyncio.sleep(60)
        yield {"type": "deliberation_complete", "tool_calls": [], "content": "too late"}
    except asyncio.CancelledError:
        cancelled["hit"] = True
        raise


install(hang_llm, endpoint_fake=fake_endpoint)
specs = [SubAgentSpec(id="sub_solo", name="Solo Agent", role="Tester", objective="Hang",
                      tools=["fs_read_workspace_file"], tier="local")]


async def consume_two_and_close():
    coord = SwarmCoordinator()
    gen = coord.run_swarm_stream(specs)
    first = await gen.__anext__()   # swarm_plan
    second = await gen.__anext__()  # worker started, stream is inside the drain loop
    await gen.aclose()
    await asyncio.sleep(0.3)
    return first, second


first, second = asyncio.run(consume_two_and_close())
check("first event is the swarm plan", first.get("type") == "swarm_plan", first.get("type"))
check("second event is the worker starting", second.get("type") == "subagent_status" and second.get("status") == "running", second)
check("the hung worker was cancelled", cancelled["hit"] is True, cancelled)

# ------------------------------------------------------------------ summary
print(f"\n{passed} passed, {len(failures)} failed")
if failures:
    print("FAILED:", ", ".join(failures))
    sys.exit(1)
