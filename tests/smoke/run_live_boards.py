"""Discover current public jobs through XOD and verify the live role and blank form.
Only reads pages. Never enters personal information or sends an application.
"""
import asyncio
import os
import re
import socket
import sys
import tempfile
from pathlib import Path
from urllib.parse import urlsplit

import httpx

tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
os.environ.update(XOD_DATA_DIR=tmp.name, XOD_NO_UPDATE_CHECK="1", XOD_SPEECH="off",
                  PYTHON_KEYRING_BACKEND="keyring.backends.null.Keyring")
sys.path.insert(0,str(Path(__file__).resolve().parents[2]))
from app import paths
paths.DEV_ENV_PATH=Path(tmp.name)/"absent.env"
from app.services import job_hunt, storage
from app.services.browser_run import run_browser_steps
from app.services.browser_sandbox import BrowserSandboxService

SOURCES = {"ashby":["notion","linear","openai"], "greenhouse":["gitlab","discord","figma"],
           "lever":["welocalize","spotify","palantir"]}
HOSTS = {"ashby":{"jobs.ashbyhq.com"}, "greenhouse":{"job-boards.greenhouse.io","boards.greenhouse.io"},
         "lever":{"jobs.lever.co"}}


async def pick(client, provider):
    for slug in SOURCES[provider]:
        rows = await job_hunt.fetch_board(client,provider,slug)
        candidates=[]
        for row in rows:
            url = urlsplit(row["apply_url"])
            if url.scheme != "https" or url.netloc not in HOSTS[provider] or not url.path.startswith("/"+slug+"/"):
                continue
            if re.search(r"\b(engineer|developer|designer|analyst|manager)\b",row["title"],re.I):
                candidates.append(row)
        print("Board",provider,slug,len(rows),"eligible paths",len(candidates),flush=True)
        if candidates:
            yield sorted(candidates,key=lambda r:r["age_days"] if r["age_days"] is not None else 9999)[0]


async def verify(sb, row):
    url = row["apply_url"]
    steps = [dict(action="navigate",url=url,expect={"url_contains":urlsplit(url).netloc}),
             dict(action="wait",target="input[type=file]", timeout_sec=10),
             dict(action="extract",name="form")]
    rec = await asyncio.wait_for(run_browser_steps(sb,steps,owner="public-boards",max_recoveries=1),70)
    final = urlsplit(rec.get("final_url") or "")
    wanted = urlsplit(url)
    if (rec["status"]!="completed" or final.netloc != wanted.netloc or
            final.path.rstrip("/") != wanted.path.rstrip("/")):
        print("Unverified page",wanted.netloc,rec["status"],len(rec.get("steps",[])),flush=True)
        return False
    # Inspect the rendered form separately from the jobs API. Never read values.
    info = (await sb.evaluate_js("""(() => {
        const controls = [...document.querySelectorAll('input,textarea,select')]
          .filter(e=>!['hidden','button','submit'].includes(e.type));
        return {url:location.href, label:document.title+' '+document.body.innerText.slice(0,4500),
                fields:controls.length, files:controls.filter(e=>e.type==='file').length,
                required:controls.filter(e=>e.required||e.getAttribute('aria-required')==='true').length}
    })()""")).get("result") or {}
    norm=lambda s:re.sub(r'[\W_]+',' ',s.casefold()).strip()
    if (info.get("url") != rec["final_url"] or norm(row["title"]) not in norm(info.get("label",""))
            or info.get("fields",0)<3):
        print("Role or field mismatch",url,info.get("fields"),flush=True)
        return False
    print("PASS live form",row["provider"],row["title"][:100],info["fields"],"controls",
          info["files"],"file inputs",info["required"],"required flags",url,flush=True)
    return True


async def run():
    storage.init_db()
    with socket.socket() as sock:
        sock.bind(("127.0.0.1",0))
        port=sock.getsockname()[1]
    sb=BrowserSandboxService(port=port,data_dir=tmp.name+"/chrome",session_id="boards")
    passed=[]
    try:
        async with httpx.AsyncClient(timeout=20) as client:
            for provider in SOURCES:
                async for row in pick(client,provider):
                    if await verify(sb,row):
                        passed.append(provider)
                        break
        print("Verified providers",passed,flush=True)
        assert len(passed)==len(SOURCES)
    finally:
        await asyncio.to_thread(sb.close)

asyncio.run(run())
