"""A fresh child writes a synthetic file and dies before recording its result."""
import os
import subprocess
import sys
from pathlib import Path
from unittest.mock import patch

from app.agent import tools, synthesis_context as sc, planner_context as pc
from app.agent.evidence import EvidenceBoard
from app.services import outcomes, activity
from app.services.llm import llm_service


async def exercise(provider):
    script = Path(__file__).resolve().parents[1] / "task_inbox" / "run_dispatch_crash_test.py"
    key = "dispatch-demo"
    origin = "task:" + key
    root = Path(os.environ["XOD_DATA_DIR"])
    child = subprocess.run([sys.executable,"-B",str(script),"--child","--single",key], timeout=90)
    assert child.returncode == 73
    assert not outcomes.history(origin)
    assert not outcomes.recover_dispatches(origin)
    assert outcomes.history(origin)[-1]["outcome"]==outcomes.CONFIRMED
    token = activity.origin.set(origin)
    try:
        path = root / (key + ".txt")
        before = path.stat().st_mtime_ns
        data = await tools.execute_tool("computer_read_file", {"filepath":path.name},
                                        active_workspace_path=str(root), reviewed=True)
        assert data.get("content") and "4738" in data["content"]
        query = "What is the Maple pickup code? Reply with just the code."
        board = EvidenceBoard(query)
        board.update_from_tool("computer_read_file",{},dict(name="receipt.txt", content=data["content"]))
        prompt = [dict(role="system",content="Use only the receipt below."),
                  dict(role="user",content=board.to_compact_summary()+"\n"+query)]
        with patch.object(pc,"limits",return_value=(1024,192,128,provider!="fireworks")):
            messages, budget = sc.fit(prompt,board,query,query,output=24)
        assert str(root) not in str(messages) and pc.cost(messages)+budget+192 <= 1024
        if provider:
            reply = await llm_service.chat_completion(messages=messages, temperature=0, max_tokens=budget, think=False)
            assert reply["_provider"]==provider
            text = reply["content"]
            print("Recovered answer",provider,text[:75])
            assert "4738" in text and "5391" not in text
        assert path.stat().st_mtime_ns==before
        print("PASS recovered destination read and unchanged")
    finally:
        activity.origin.reset(token)
