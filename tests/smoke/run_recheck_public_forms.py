"""Recheck the three discovered job titles and URLs recorded in an open-search run."""
import ast
import asyncio
import sys
from pathlib import Path

from run_job_constraints import tmp
from app.services import job_inspection, web_watch


async def recheck():
    lines = Path(sys.argv[1]).read_text(encoding="utf8").splitlines()
    jobs = ast.literal_eval(next(s for s in lines if s.startswith("[(")))
    urls = ast.literal_eval(next(s for s in lines if s.startswith("['https://")))
    assert len(urls) == 3 and len(jobs) >= 3
    for (_,company,title),url in zip(jobs,urls):
        assert job_inspection.supported(url)
        result = await asyncio.wait_for(web_watch.observe(url,form=dict(url=url,title=title)),timeout=60)
        labels = result["required"]
        print(company, result["count"], labels, flush=True)
        if company == "Supermove":
            assert "Why Supermove / this position?" in labels
        assert labels and all(not x.startswith("cards[") and not x.endswith(("*","✱")) for x in labels)
    print("PASS three fresh public form reads without internal field keys")


asyncio.run(recheck())
