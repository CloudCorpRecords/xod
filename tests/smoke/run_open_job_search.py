"""Real chat search with no seeded employers, mock responses or personal data."""
import asyncio
import os
import json
import httpx
from run_job_constraints import tmp
from app import main
from app.services import activity, job_constraints, job_hunt, run_mode, storage, missions


async def run():
    assert not os.getenv("XOD_DEMO_BOARD") and not os.getenv("XOD_DEMO_ONLY")
    storage.init_db()
    run_mode.desktop_state(True)
    missions.start()
    sid = storage.create_session("Open search")["id"]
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
            print("PASS unseeded chat discovery to live browser readback")
        finally:
            activity.origin.reset(token)


asyncio.run(run())
