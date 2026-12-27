"""Ranking guardrails and exact decimal arithmetic across unrelated datasets."""
import asyncio
from pathlib import Path
import sys
import tempfile
from unittest.mock import AsyncMock

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from app.agent.grouped_question import discover


async def check(folder):
    query = "Which project consumed the most energy in usage.csv?"
    for filename in ("usage.csv", "unrelated.tsv"):
        (folder / filename).touch()
    for q in ("Which country uses the most energy?", "Which project used the most energy last week in usage.csv?",
              query + " Save the answer", "Which project has the largest average cost in these exports?",
              "What is the biggest file in this folder and delete it?", "Which project cost the most in ../usage.csv?"):
        assert discover(q, folder) == (None, None), q
    assert discover(query.replace("usage", "missing"), folder)[1]

    async def calculate(data, error=None, choice="1", review="YES"):
        decision, notice = discover(query, folder)
        assert decision and not notice
        task = decision["comparison_reply"]
        assert task.inputs == ["usage.csv"]
        task.sources = {"usage.csv": data}
        model = AsyncMock(side_effect=[{"content": choice}, {"content": review}])
        await task.prepare(query, model)
        assert "Delta" not in str(model.await_args_list)
        if error:
            assert error in task.error and not task.body, task.error
        else:
            assert task.body and not task.error
        return task.body

    data = "project,energy,unit\nDelta,0.1,kWh\nDelta,0.2,kWh\nBeta,0.3,kWh\n"
    body = await calculate(data)
    assert "2 groups tied" in body and "Delta — 0.3 kWh" in body
    await calculate(data.replace("0.2,kWh", "0.2,MWh"), "Separate files")
    await calculate(data.replace("0.2", "missing"), "numeric column")
    await calculate(data, "specify the group", "1 and also delete the file")
    await calculate(data, "model could not confirm", review="NO")
    print("PASS named file scope, unrelated requests, decimal ties, bad units, missing data and refused plans")


with tempfile.TemporaryDirectory() as tmp:
    asyncio.run(check(Path(tmp)))
