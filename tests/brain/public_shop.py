"""Opt-in live comparison using the public practice shop and disposable Chrome."""
import asyncio
import json
import os
from pathlib import Path
import socket
import sys
import time
from unittest.mock import patch

sys.path.append(str(Path(__file__).resolve().parents[1]/"smoke"))
from demo_catalog import fixture_login
from decimal import Decimal

SITE="https://www.saucedemo.com/"


async def run_shop(p, sb, case, model, root):
    from app.services import browser_choice as bc
    from app.services.browser_sandbox import BrowserSandboxService
    from app.services.browser_run import run_browser_steps
    def disposable(role):
        with socket.socket() as s:
            s.bind(("127.0.0.1",0))
            browser=BrowserSandboxService(port=s.getsockname()[1],data_dir=str(Path(root)/(role+model)),
                                          session_id=role+model,fresh_profile=True)
        browser.headless=True
        return browser
    signed,guest=disposable("signed"),disposable("guest")
    port=guest.active_port()
    sid=(await asyncio.to_thread(p.call,"sessions",dict(title="Public demo session")))["id"]
    async def tabs(browser):
        return {t["id"]:t["url"] for t in json.loads(await browser._devtools(
            f"http://127.0.0.1:{browser.active_port()}/json")) if t["type"]=="page"}
    def chat():
        prompt=("In Chrome use my open "+SITE+"inventory.html tab. Sort by price low to high. "
                "Tell me the first two product names, their prices and the total. Leave it sorted and the cart empty.")
        output,status,usage="",None,{}
        with p.call("chat",dict(session_id=sid,fireworks_model=model,messages=[dict(role="user",content=prompt)])) as response:
            for line in response:
                if not line.startswith(b"data: {"):
                    continue
                event=json.loads(line[6:])
                if event["type"]=="content":
                    output+=event.get("content","")
                if event["type"]=="tool_result" and event.get("name")=="browser_run_mission":
                    status=event["data"].get("status")
                if event["type"]=="model_usage":
                    usage.update(event["models"])
        return output,status,usage

    target=SITE+"inventory.html"
    async def inspect():
        data=(await signed.evaluate_js("""(() => ({
            rows:[...document.querySelectorAll('.inventory_item')].map(n=>[
                n.querySelector('.inventory_item_name').innerText,
                n.querySelector('.inventory_item_price').innerText]),
            order:document.querySelector('select')?.value,
            cart:document.querySelector('.shopping_cart_link')?.innerText,
            add:document.querySelectorAll('button[data-test^="add-to-cart"]').length
        }))()""")).get("result")
        assert data["cart"]=="" and len(data["rows"])==data["add"]>=4
        return data["order"],[(Decimal(v[1:]),name) for name,v in data["rows"]]
    try:
        for browser in (signed,guest):
            assert (await browser.navigate(SITE))["success"]
            await browser._wait_for_page_ready()
        await fixture_login(signed)
        assert signed.current_url==target
        order,initial=await inspect()
        assert (await signed.evaluate_js("""(() => {
            window.shopChanges=0;
            document.addEventListener('change', event=>{
              if(event.target.matches('select')) window.shopChanges++;
            },true);
            return true;
        })()""")).get("result")
        expected=sorted(initial,key=lambda row:row[0])
        assert initial!=expected and order!="lohi"
        before=await tabs(signed),await tabs(guest)
        assert target in before[0].values() and SITE in before[1].values()
        ports={b.active_port():b.proc.pid for b in (guest,signed)}
        async def identify(self,endpoint):
            assert endpoint in ports
            info=await BrowserSandboxService.identify_chrome(self,endpoint)
            assert info["kind"]=="xod_sandbox" and info["pid"]==ports[endpoint]
            return dict(info,kind="user_chrome")
        # Deliberately prefer the wrong browser. The chat must use site evidence.
        with patch.dict(os.environ,XOD_USER_CHROME_PORT=str(port)), patch.object(
                sb,"identify_chrome",identify.__get__(sb)),patch.object(bc,"ports",return_value=list(ports)):
            t0=time.monotonic()
            answer,status,usage=await asyncio.to_thread(chat)
            elapsed=round(time.monotonic()-t0,2)
            correct=(sb.active_port()==signed.active_port() and (sb.attached_identity or {}).get("pid")==signed.proc.pid
                     and sb.active_tab_id in before[0] and before[0][sb.active_tab_id]==target)
            intact=before==(await tabs(signed),await tabs(guest))
            if sb.browser_mode=="user_chrome":
                sb.detach_user_chrome()

        order,after=await inspect()
        steps=(sb.latest_mission or {}).get("steps",[])
        print("Selection checks",[(step.get("action"),step.get("landing")) for step in steps],flush=True)
        sorted_ok=order=="lohi" and sorted(after)==sorted(initial) and [r[0] for r in after]==[r[0] for r in expected]
        visible=answer.split("<details>")[0]
        reported=all(n in visible and f"${v:.2f}" in visible for v,n in after[:2])
        total=f"${sum(v for v,_ in expected[:2]):.2f}" in visible
        changes=(await signed.evaluate_js("window.shopChanges")).get("result")
        served=set(usage)=={"accounts/fireworks/models/"+model}
        passed=correct and intact and sorted_ok and reported and total and status=="completed" and served and changes==1
        return dict(session=sid,case=case,model=model,seconds=elapsed,status=status,correct_profile=correct,
                    tabs=intact,sorted_ok=sorted_ok,prices=reported,total=total,cart_empty=True,
                    changes=changes,models=list(usage),answer=answer[:500],passed=passed)
    finally:
        try:
            if signed.current_url==target:
                step=await run_browser_steps(signed,[dict(action="click",target="#react-burger-menu-btn"),
                    dict(action="wait",target="#logout_sidebar_link"),
                    dict(action="click",target="#logout_sidebar_link",once=True)],owner="fixture-logout",max_recoveries=0)
                assert step["status"]=="completed"
                await signed.navigate(target)
                assert signed.current_url==SITE
                print("PASS public shop logout verified",flush=True)
        finally:
            await asyncio.gather(*(asyncio.to_thread(b.close) for b in (guest,signed)))
