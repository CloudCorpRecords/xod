"""Read-only integration. Resolve current listings from chat, inspect blank forms in isolated Chrome."""
import asyncio
import socket
import sys
from pathlib import Path
from unittest.mock import AsyncMock, patch
from urllib.parse import urlsplit

import httpx
from run_job_constraints import tmp
from app import main
from app.services import activity, job_hunt, run_mode, storage
from app.services.browser_run import run_browser_steps
from app.services.browser_sandbox import BrowserSandboxService

BOARDS = {
    ("ashby", "cohere"): "jobs.ashbyhq.com",
    ("lever", "palantir"): "jobs.lever.co",
    ("greenhouse", "gitlab"): "job-boards.greenhouse.io",
}


async def listing(client, board, host):
    sid = storage.create_session("Public openings")["id"]
    token = activity.origin.set("chat:" + sid)
    try:
        with patch.object(job_hunt, "discover", AsyncMock(return_value=({board}, []))), \
             patch.object(job_hunt, "practice_jobs", return_value=[]):
            r = await client.post("/api/chat", json={"session_id": sid, "messages": [
                {"role": "user", "content": "Find software engineer jobs"}]})
            r.raise_for_status()
        view = job_hunt.last()
        assert view and view["boards_checked"] == 1
        for job in view["jobs"]:
            url = urlsplit(job.get("apply_url") or job["url"])
            if url.scheme == "https" and url.netloc == host and url.path.startswith("/"+board[1]+"/"):
                return job
        raise AssertionError(f"No eligible {host} links in {len(view['jobs'])} chat results")
    finally:
        activity.origin.reset(token)


EMAIL = 'input[type="email"],input[name="email"],input#email,input[autocomplete="email"]'


async def inspect(sb, job, host):
    url = job.get("apply_url") or job["url"]
    print("Opening", host, job["title"], url, flush=True)
    rec = await asyncio.wait_for(run_browser_steps(sb, [
        {"action": "navigate", "url": url},
        {"action": "wait", "target": EMAIL},
    ], owner="live-readonly", max_recoveries=1), 65)
    assert urlsplit(rec["final_url"]).netloc == host
    data = (await sb.evaluate_js("""(() => ({
        title: document.title, text: document.body.innerText.slice(0,1500),
        visible: [...document.querySelectorAll('input,textarea,select')].filter(e=>e.getClientRects().length).length,
        resume: !!document.querySelector('input[type=file]'),
        email: [...document.querySelectorAll('EMAIL_CONTROL')].some(e=>e.getClientRects().length)
    }))()""".replace("EMAIL_CONTROL", EMAIL))).get("result")
    assert data, rec["status"]
    combined = " ".join((data.pop("text")+" "+data["title"]).lower().split())
    print("readback", data, rec["status"], flush=True)
    assert " ".join(job["title"].lower().split()) in combined
    assert data["visible"] >= 3 and data["resume"] and data["email"]
    assert rec["status"] == "completed"
    if "--coverage" in sys.argv:
        from app.services import job_context
        # Evaluate the mapping in Python only. Never fill an employer's page.
        print("Scrolled", host, await job_context.reveal_contact(sb), flush=True)
        await asyncio.sleep(.4)
        fields = (await sb.observe(max_results=70)).get("elements",[])
        labels = [(e.get("tag"),e.get("type"),e.get("label","")[:48],e.get("is_in_viewport"))
                  for e in fields if e.get("tag") in ("input","select","textarea")]
        print("Controls",host,labels[:15],flush=True)
        profile = {key:"synthetic" for key in ("full_name","first_name","last_name","email","phone",
                                                 "location","linkedin","github","years_of_experience")}
        matches = job_context.entries(fields,profile)
        keys = {key for _,key,_ in matches}
        print("Matches",host,sorted(keys),flush=True)
        assert "email" in keys and ("full_name" in keys or {"first_name","last_name"} <= keys), keys


async def run():
    storage.init_db()
    run_mode.desktop_state(True)
    with socket.socket() as sock:
        sock.bind(("127.0.0.1",0))
        sb = BrowserSandboxService(port=sock.getsockname()[1], data_dir=str(Path(tmp.name)/"forms"),
                                   session_id="blank-forms")
    sb.handle_captcha_internal = AsyncMock(side_effect=AssertionError("Unexpected verification attempt"))
    failures = []
    try:
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=main.app), base_url="http://127.0.0.1") as client:
            for board, host in BOARDS.items():
                try:
                    job = await asyncio.wait_for(listing(client, board, host), 90)
                    await inspect(sb, job, host)
                    print("PASS", host, flush=True)
                except Exception as exc:
                    failures.append((host, repr(exc)))
                    print("FAIL", failures[-1], flush=True)
    finally:
        await asyncio.to_thread(sb.close)
    sb.handle_captcha_internal.assert_not_called()
    assert not failures, failures


asyncio.run(run())
