"""Live paginated comparison through chat with an independent DOM oracle."""
import asyncio
import socket
from decimal import Decimal
from pathlib import Path
from unittest.mock import AsyncMock, patch

import httpx
from run_job_constraints import tmp
from app import main
from app.services import browser_sandbox as bs, storage, run_mode, llm
async def run():
    storage.init_db()
    run_mode.desktop_state(True)
    sid=storage.create_session("Catalog test")["id"]
    with socket.socket() as sock:
        sock.bind(("127.0.0.1",0))
        sb=bs.BrowserSandboxService(port=sock.getsockname()[1],data_dir=str(Path(tmp.name)/"catalog"))
    target="https://books.toscrape.com/"
    rows=[]
    pages=[]
    navigate=sb.navigate
    async def observe(url,**kwargs):
        result=await navigate(url,**kwargs)
        await sb._wait_for_page_ready()
        data=(await sb.evaluate_js("""[...document.querySelectorAll('.product_pod')].map(e=>[
          e.querySelector('h3 a').title,e.querySelector('.price_color').innerText])""")).get("result")
        pages.append(sb.current_url)
        rows.extend((Decimal(value[1:]),name) for name,value in data)
        return result
    sb.navigate=observe
    async def ask(text):
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=main.app),base_url="http://127.0.0.1") as client:
            response=await asyncio.wait_for(client.post("/api/chat",json=dict(session_id=sid,
                messages=[dict(role="user",content=text)])),90)
            response.raise_for_status()
        return storage.get_session_messages(sid)[-1]["content"]
    try:
        with patch.object(bs,"browser_sandbox_service",sb),patch.object(bs,"load_user_profile",return_value={}), \
             patch.object(bs.credential_vault,"describe_login",return_value=None), \
             patch.object(llm.llm_service,"chat_completion",AsyncMock(side_effect=AssertionError("Unexpected model call"))) as model:
            answer=await ask(f"Can you find the three cheapest products across the first three pages on {target} and add up their prices?")
            print(pages,answer[:500],flush=True)
            assert pages==[target,target+"catalogue/page-2.html",target+"catalogue/page-3.html"]
            assert len(rows)==60 and "60 listings across 3 pages" in answer
            winners=sorted(rows)[:3]
            displayed = answer.replace(r"\#", "#")
            for price,name in winners:
                page = rows.index((price,name))//20+1
                assert f"{name} — £{price:.2f} (page {page})" in displayed
            assert f"£{sum(price for price,_ in winners):.2f}" in answer
            assert sb.latest_mission["status"]=="completed" and not sb.claimed_tab_id
            model.assert_not_called()
            print("PASS independent 60-price ranking, total, page sequence, claim released")
    finally:
        await asyncio.to_thread(sb.close)


asyncio.run(run())
