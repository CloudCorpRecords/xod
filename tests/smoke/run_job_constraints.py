"""Replay job groups through production filters and check the chat handler."""
import asyncio, os, sys, tempfile
from pathlib import Path
from unittest.mock import AsyncMock, patch
tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
os.environ.update(XOD_DATA_DIR=tmp.name, XOD_NO_UPDATE_CHECK="1", XOD_SPEECH="off",
                  PYTHON_KEYRING_BACKEND="keyring.backends.null.Keyring")
sys.path.insert(0,str(Path(__file__).resolve().parents[2]))
from app import paths
paths.DEV_ENV_PATH = Path(tmp.name) / "absent.env"
from app.agent import jobs
from app.services import job_hunt, job_constraints, storage
from continuous_shortlist import batch

query = "Find the highest paying remote Python developer jobs requiring at most 3 years of experience"


def listing(r):
    return dict(title=r["stack"]+" Developer", remote=r["mode"]=="remote", workplace=r["mode"],
                location="United States", company=r["id"], company_slug=r["id"], provider="Fixture",
                url="https://example.org/"+r["id"], summary=f"Requires {r['years']} years of experience.",
                pay="$%dk per year" % r["pay"], age_days=1)


async def run():
    storage.init_db()
    desc = job_hunt._description("About us. "*110 + "<li>Minimum of 6 years of experience.</li>")
    assert len(desc["summary"]) <= 700 and desc["required_years"] == 6
    assert not job_constraints.apply([dict(desc,remote=True,pay="$150k")],query)[0]
    remote = dict(company="A",remote=True,location="Remote",title="Software Engineer",match=1)
    both = [remote,dict(remote,remote=False,location="Boston")]
    assert job_constraints.apply(both,"Find remote software engineer jobs")[0] == [remote]
    for mixed in ("remote or hybrid","remote preferred","onsite or remote","prefer remote"):
        assert job_constraints.apply(both,mixed)[0] == both
    ties = [dict(remote,company=x) for x in "AAABBC"]
    ties.append(dict(remote,company="D",match=.6))
    assert [j["company"] for j in job_hunt.rank(ties,{})] == list("ABCABAD")
    assert job_constraints.required_years("5+ years of engineering experience running systems") == 5
    assert job_constraints.required_years("7 years of professional software development experience") == 7
    assert job_constraints.required_years("3 years of engineering experience preferred") is None
    spec = job_hunt.understand(query)
    assert spec["role"]=="Python Developer", spec
    score = job_hunt.title_matcher(spec["role"],spec["aliases"])
    for n in range(269):
        group = batch(n)
        reference = sorted([j for j in group if j["mode"] == "remote" and j["stack"] == "Python"
                            and j["years"] <= 3], key=lambda j:(-j["pay"],j["years"],j["id"]))
        rows = [listing(j) for j in group]
        ordered, notes = job_constraints.apply([j for j in rows if score(j["title"]) >= .85],query)
        assert [j["company"] for j in ordered]==[j["id"] for j in reference], (n,ordered,reference)
    print("PASS 269 deterministic group rankings, including empty groups")
    example = dict(rows[0],company="Match",remote=True,workplace="Remote",summary="Requires 3+ years.",
                   title="Python Developer",pay="$120,000–$160,000")
    rejected = [dict(example, company=str(i), **kw) for i,kw in enumerate([
        dict(pay="$180,000", pay_interval="monthly"),dict(pay="$180/hr"),dict(pay="CAD $180,000"),dict(summary="Founded 2 years ago."),
        dict(summary="Requires 4 years of experience."),dict(summary="Requires 2 years. Requires 6 years."),
        dict(workplace="Hybrid"),dict(location="Not remote"),dict(pay=""),
        dict(title="Java Developer")])]
    assert jobs.route(query,[])["mode"]=="find"
    with patch.object(job_hunt,"discover",AsyncMock(return_value=({("board","demo")},[]))), \
         patch.object(job_hunt,"fetch_board",AsyncMock(return_value=rejected+[example])), \
         patch.object(job_hunt,"practice_jobs",return_value=[]):
        import httpx
        from app import main
        from app.services import run_mode
        run_mode.desktop_state(True)
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=main.app),
                                     base_url="http://127.0.0.1") as client:
            response = await asyncio.wait_for(client.post("/api/chat", json={
                "messages":[{"role":"user","content":query}]}), 45)
            response.raise_for_status()
    result = job_hunt.last()
    assert [j["company"] for j in result["jobs"]]==["Match"],result
    assert "Filters applied" in response.text and "Match" in response.text
    print("PASS job chat route, stored shortlist and exclusions for missing or contradictory evidence")


if __name__ == "__main__":
    asyncio.run(run())
