"""Real chat search with no seeded employers, mock responses or personal data."""
import asyncio
import os
import json
import httpx
from contextlib import closing
from pathlib import Path
import subprocess
import sys
import tempfile

if len(sys.argv) == 1:
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        for phase in ("start", "restart", "handoff"):
            subprocess.run([sys.executable, "-B", "-X", "utf8", __file__, tmp, phase], check=True, timeout=380)
    sys.exit(0)

root = Path(sys.argv[1])
os.environ.update(XOD_DATA_DIR=str(root/"db"), XOD_SPEECH="off", XOD_NO_UPDATE_CHECK="1",
                  PYTHON_KEYRING_BACKEND="keyring.backends.null.Keyring")
sys.path.insert(0,str(Path(__file__).resolve().parents[2]))
from app import paths
paths.DEV_ENV_PATH = root/"absent.env"
from app import main
from app.services import activity, job_constraints, job_hunt, run_mode, storage, missions


async def run():
    assert not os.getenv("XOD_DEMO_BOARD") and not os.getenv("XOD_DEMO_ONLY")
    storage.init_db()
    run_mode.desktop_state(True)
    missions.start()
    marker = root/"checkpoint.json"
    starting = sys.argv[2] == "start"
    if starting:
        sid = storage.create_session("Open search")["id"]
    else:
        sid,mid,pid,first = json.loads(marker.read_text())
        assert pid != os.getpid()

    def samples():
        with closing(missions._conn()) as db:
            row = db.execute("SELECT samples FROM web_watches WHERE mission=?", (mid,)).fetchone()
            return json.loads(row[0])
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=main.app), base_url="http://127.0.0.1") as client:
        async def ask(text):
            prior = storage.get_session_messages(sid)
            messages = [{"role":m["role"],"content":m["content"]} for m in prior]
            messages.append({"role":"user","content":text})
            response = await asyncio.wait_for(client.post("/api/chat", json={"session_id":sid,"messages":messages}),180)
            response.raise_for_status()
            return response.text
        token = activity.origin.set("chat:"+sid)
        try:
            if sys.argv[2] == "handoff":
                # Resolve the actual chat route in a third process. Do not
                # enqueue any tasks or supply applicant data on public sites.
                from app.agent import jobs
                from app.services import job_inspection
                query = "Draft the verified ones using my earlier chats"
                decision = jobs.route(query, [])
                assert decision["mode"] == "checked" and decision.get("targets"), decision
                selected = job_inspection.resolve(job_hunt.last(),decision["targets"])
                expected = [s["url"] for s in samples() if s.get("form")]
                assert expected and [j.get("apply_url") or j["url"] for j in selected] == expected
                other = storage.create_session("Other search")["id"]
                different = activity.origin.set("chat:"+other)
                try:
                    assert jobs.route(query,[{"role":"assistant","content":jobs.MARK},
                                             {"role":"user","content":query}]).get("error")
                finally:
                    activity.origin.reset(different)
                print("PASS third backend resolved",len(expected),"verified public URLs and rejected a different chat")
                return
            if starting:
                body = await ask("Find me remote software engineer jobs")
                view = job_hunt.last()
                assert view, body[-500:]
                print("Boards",view["boards_checked"],"jobs",len(view["jobs"]),"companies",view["companies"])
                print([(j["provider"],j["company"],j["title"]) for j in view["jobs"][:4]])
                assert view["companies"] >= 2 and all(not j.get("practice") for j in view["jobs"])
                assert all(job_constraints.remote(j) for j in view["jobs"])
                print([j.get("apply_url") for j in view["jobs"][:3]])
                events = await ask("What do I need to apply to the first three?")
                mid = next((json.loads(line[6:])["id"] for line in events.splitlines()
                            if line.startswith("data: ") and '"chat_work"' in line), None)
                assert mid,events[-500:]
                async with asyncio.timeout(100):
                    while not samples():
                        await asyncio.sleep(.1)
                await ask("Pause it")
                assert missions.get_mission(mid)["held"]
                async with asyncio.timeout(60):
                    while mid in missions._driving:
                        await asyncio.sleep(.1)
                first = samples()
                assert len(first) == 1, first
                marker.write_text(json.dumps([sid,mid,os.getpid(),first]))
                print("PASS paused after one live check",flush=True)
                return
            assert missions.get_mission(mid)["held"]
            await asyncio.sleep(3)
            assert mid not in missions._missions_needing_drive() and samples() == first
            await ask("Resume it")
            assert not missions.get_mission(mid)["held"]
            for _ in range(180):
                r = await client.get(f"/api/sessions/{sid}/work/{mid}")
                r.raise_for_status()
                status = r.json()
                if status["finished"]:
                    break
                await asyncio.sleep(1)
            print(status)
            assert status["state"] == "done"
            assert "Checked 3 of 3" in status["content"] and "email field present" in status["content"]
            rows = samples()
            assert len(rows) == 3 and rows[:1] == first
            assert len({r["url"] for r in rows}) == 3
            print("PASS unseeded discovery, fresh backend, preserved receipt and three distinct postings")
        finally:
            activity.origin.reset(token)


asyncio.run(run())
