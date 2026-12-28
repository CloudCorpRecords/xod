"""One real chat with compact follow-ups, a new process and an intercepted dispatch."""
import asyncio
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
from unittest.mock import AsyncMock, patch

import httpx

if len(sys.argv)==1:
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as directory:
        for phase in ("search","revise","select","initial"):
            subprocess.run([sys.executable,"-B","-X","utf8",__file__,directory,phase],check=True,timeout=180)
    sys.exit()

root=Path(sys.argv[1])
os.environ.update(XOD_DATA_DIR=str(root),XOD_NO_UPDATE_CHECK="1",XOD_SPEECH="off",
                  PYTHON_KEYRING_BACKEND="keyring.backends.null.Keyring")
sys.path.insert(0,str(Path(__file__).resolve().parents[2]))
from app import paths
paths.DEV_ENV_PATH=root/"absent.env"
from app import main
from app.agent import jobs
from app.services import activity,storage,job_hunt,job_constraints,run_mode,llm


def listing(name,years,pay,mode="Remote"):
    return dict(title="Python Developer",provider="Fixture",company=name,company_slug=name,
                location="United States",workplace=mode,remote=mode=="Remote",
                summary=f"Requires {years} years of experience.",pay=pay,age_days=1,
                url="https://example.org/"+name)


async def run():
    storage.init_db()
    run_mode.desktop_state(True)
    phase=sys.argv[2]
    marker=root/"search.json"
    if phase=="search":
        sid=storage.create_session("Refine roles")["id"]
    else:
        sid,prior,pid=json.loads(marker.read_text())
        assert pid!=os.getpid()
    rows=[listing("Alpine",2,"$110k-$155k"),listing("Baker",3,"$125,000 per year"),
          listing("Coral",4,"$150k"),listing("Dover",2,"$200k","Onsite"),
          listing("Elm",2,"$175k CAD"),listing("Florida",3,"Up to $155k"),
          listing("Grove",2,"$160/hr"),listing("Hill",2,"")]
    def view():
        token=activity.origin.set("chat:"+sid)
        try:
            return job_hunt.last()
        finally:
            activity.origin.reset(token)
    with patch.object(job_hunt,"discover",AsyncMock(return_value=({("board","demo")},[]))) as find, \
         patch.object(job_hunt,"fetch_board",AsyncMock(return_value=rows)), \
         patch.object(job_hunt,"practice_jobs",return_value=[]),patch.object(job_hunt,"_resume_words",return_value=set()), \
         patch.object(jobs,"profile_status",return_value=dict(ready=True,missing=[])), \
         patch.object(jobs,"apply",AsyncMock(return_value=[])) as apply, \
         patch.object(llm.llm_service,"chat_completion",AsyncMock(side_effect=AssertionError("unexpected model"))) as model:
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=main.app),base_url="http://127.0.0.1") as client:
            async def ask(text):
                r=await client.post("/api/chat",json=dict(session_id=sid,messages=[dict(role="user",content=text)]))
                r.raise_for_status()
                print("User",text,flush=True)
                model.assert_not_called()
                return r.text
            def check(names):
                result=view()
                found=[j["company"] for j in result["jobs"]]
                assert found==names,(found,names,result.get("narrowed"))
                assert result["companies"]==len(names)
                if phase not in ("search","initial"):
                    assert result["search_id"]==prior
                apply.assert_not_called()
            if phase=="search":
                await ask("Find Python developer jobs")
                assert len(view()["jobs"])==8
                await ask("Go ahead and filter to remote ones")
                assert len(view()["jobs"])==7 and all(job_constraints.remote(r) for r in view()["jobs"])
                await ask("Only keep ones paying at least $120k and requiring at most 3 years, highest paying first")
                check(["Baker"])
                find.assert_awaited_once()
                print("PASS salary floor, remote, experience and ranking applied without dispatch")
            elif phase=="initial":
                await ask("Find me the highest paying remote Python developer jobs paying at least $120k and requiring at most 3 years")
                check(["Baker"])
                card=(await client.get("/api/jobs/last")).json()
                assert "all_jobs" not in card and "filters" not in card and len(card["jobs"])==1
                hidden=next(j for j in view()["all_jobs"] if j["company"]=="Alpine")
                assert not job_hunt.card_selection([hidden["id"]])[1]
                await ask("Actually, make it at least $100k")
                check(["Baker","Alpine"])
                assert view()["jobs"][1]["id"]==hidden["id"]
                await ask("Allow up to 4 years instead")
                check(["Coral","Baker","Alpine"])
                assert not job_hunt.card_selection([prior+"_j1"])[1]
                find.assert_awaited_once()
                print("PASS original constraints revised in place, retained remote, stale and hidden cards rejected")
            elif phase=="revise":
                await ask("Actually, make it at least $100k")
                check(["Baker","Alpine"])
                await ask("Allow up to 4 years instead")
                check(["Coral","Baker","Alpine"])
                await ask("At least $250k")
                check([])
                await ask("Make that $110k or more")
                check(["Coral","Baker","Alpine"])
                find.assert_not_called()
                print("PASS relaxed individual constraints after restart and recovered from empty result")
            else:
                for request in ["Apply to 1 and 99","Apply to all except Unknown","Apply to 2 and 2",
                                "Apply to the top 2 if they require at most 2 years",
                                "Apply to 1 only if it pays at least $175k",
                                "Apply to 2 if it pays at least $125k and includes insurance"]:
                    response=await ask(request)
                    assert ("started no applications" if " if " in request else "Which ones?") in response
                    apply.assert_not_called()
                for request,expected in [
                    ("Apply to all except Baker",["Coral","Alpine"]),
                    ("Apply to the first two jobs",["Coral","Baker"]),
                    ("Apply to the top 2 only if they require at most 4 years",["Coral","Baker"]),
                    ("Apply to 2 if it pays at least $125k",["Baker"]),
                    ("Go ahead and apply to the top two",["Coral","Baker"])]:
                    await ask(request)
                    apply.assert_awaited_once()
                    assert [j["company"] for j in apply.await_args.args[0]]==expected
                    apply.reset_mock()
                find.assert_not_called()
                print("PASS invalid and unsupported selections stopped, exclusions and conditions dispatched once each to test double")
            marker.write_text(json.dumps([sid,view()["search_id"],os.getpid()]))


asyncio.run(run())
