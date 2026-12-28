"""Read prices after a fixture signs into the public Sauce Labs practice shop. No cart actions."""
import asyncio
import socket
from contextlib import closing
from decimal import Decimal
from pathlib import Path
from unittest.mock import AsyncMock, patch

import httpx
from run_job_constraints import tmp
from app import main
from app.services import browser_sandbox as bs, storage, run_mode, llm
from app.services.browser_run import run_browser_steps


async def fixture_login(sb):
    # Only the public training fixture can read these advertised demo values.
    values = (await sb.evaluate_js(r"""(() => {
        if (location.href!=='https://www.saucedemo.com/' ||
            document.title!=='Swag Labs' || !document.querySelector('#login-button')) return null;
        const group = document.querySelector('#login_credentials'), info=document.querySelector('.login_password');
        if (!group?.innerText.includes('Accepted usernames') || !info?.innerText.includes('Password for all users')) return null;
        const names=group.innerText.split(/\s+/);
        if (!names.includes('standard_user')) return null;
        return ['standard_user', info.innerText.trim().split(/\s+/).pop()];
    })()""")).get("result")
    assert values and len(values)==2 and all(values)
    for selector,value in zip(("#user-name","#password"),values):
        assert sb.current_url=="https://www.saucedemo.com/"
        assert (await sb.type_text(selector,value)).get("success")
    step = await run_browser_steps(sb,[dict(action="click",target="#login-button",once=True,
                                  expect={"url_contains":"/inventory.html"})],owner="practice",max_recoveries=0)
    assert step["status"]=="completed"


async def run():
    storage.init_db()
    run_mode.desktop_state(True)
    sid=storage.create_session("Catalog test")["id"]
    with socket.socket() as sock:
        sock.bind(("127.0.0.1",0))
        sb=bs.BrowserSandboxService(port=sock.getsockname()[1],data_dir=str(Path(tmp.name)/"catalog"))
    base="https://www.saucedemo.com/"
    target=base+"inventory.html"
    async def ask(text):
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=main.app),base_url="http://127.0.0.1") as client:
            response=await asyncio.wait_for(client.post("/api/chat",json=dict(session_id=sid,
                messages=[dict(role="user",content=text)])),90)
            response.raise_for_status()
        return storage.get_session_messages(sid)[-1]["content"]
    async def reference():
        # Independent ground truth, using the site's own explicit test hooks.
        data=(await sb.evaluate_js("""(() => ({
            rows:[...document.querySelectorAll('.inventory_item')].map(node=>[
               node.querySelector('.inventory_item_name').innerText,
               node.querySelector('.inventory_item_price').innerText]),
            cart:document.querySelector('.shopping_cart_link')?.innerText,
            add:document.querySelectorAll('button[data-test^="add-to-cart"]').length
        }))()""")).get("result")
        assert data["cart"]=="" and len(data["rows"])==data["add"]>=4
        return sorted((Decimal(value[1:]),name) for name,value in data["rows"])
    try:
        with patch.object(bs,"browser_sandbox_service",sb),patch.object(bs,"load_user_profile",return_value={}), \
             patch.object(bs.credential_vault,"describe_login",return_value=None), \
             patch.object(llm.llm_service,"chat_completion",AsyncMock(side_effect=AssertionError("Unexpected model call"))) as model:
            initial=await ask(f"Open {target} and tell me which two products are cheapest and what they cost together.")
            print("Handoff",(sb.latest_mission or {}).get("status"),sb.current_url==base,flush=True)
            assert sb.current_url==base and sb.latest_mission.get("signin_return") and "sign in" in initial.lower()
            tab=sb.active_tab_id
            model.assert_not_called()
            await fixture_login(sb)
            assert sb.current_url==target
            rows=await reference()
            assert (await sb.manage_tabs("new",url="about:blank"))["success"]
            assert sb.active_tab_id!=tab
            result=await ask("I'm signed in now, continue")
            print("Readback",(sb.latest_mission or {}).get("status"),result[:165],flush=True)
            assert sb.active_tab_id==tab and sb.current_url==target
            assert sb.latest_mission["status"]=="completed" and not sb.claimed_tab_id
            assert all(name in result and f"${v:.2f}" in result for v,name in rows[:2])
            assert f"${rows[0][0]+rows[1][0]:.2f}" in result and str(len(rows)) in result
            assert rows==await reference()
            model.assert_not_called()
            assert not any(s["action"] in ("click","type","submit") for s in sb.latest_mission["steps"])
            print("PASS authenticated practice catalog, correct tab, two lowest prices and sum, unchanged empty cart")
            step=await run_browser_steps(sb,[dict(action="click",target="#react-burger-menu-btn"),
                dict(action="wait",target="#logout_sidebar_link"),
                dict(action="click",target="#logout_sidebar_link",once=True)],owner="fixture-logout",max_recoveries=0)
            assert step["status"]=="completed"
            await sb.navigate(target)
            assert sb.current_url==base
            model.assert_not_called()
            with closing(storage.get_db_connection()) as db:
                assert not db.execute("SELECT 1 FROM chat_signin_wait WHERE session_id=?",(sid,)).fetchone()
            print("PASS verified logout, consumed handoff and no model use")
    finally:
        await asyncio.to_thread(sb.close)


asyncio.run(run())
