"""Opt-in live comparison using the public practice shop and disposable Chrome."""
from contextlib import nullcontext
import asyncio
import json
import os
import re
from pathlib import Path
import socket
import sys
import time
from unittest.mock import patch

sys.path.append(str(Path(__file__).resolve().parents[1]/"smoke"))
from demo_catalog import fixture_login
from decimal import Decimal

SITE="https://www.saucedemo.com/"


async def run_shop(p, sb, case, model, root, *, profiles=None, focus=None):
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
    cart_case=case in ("public_cart","public_cart_edit","public_cart_follow","public_cart_changed","public_cart_pending")
    edited=[]
    port=profiles["blue"].port if profiles else guest.active_port()
    sid=(await asyncio.to_thread(p.call,"sessions",dict(title="Public demo session")))["id"]
    async def tabs(browser):
        return {t["id"]:t["url"] for t in json.loads(await browser._devtools(
            f"http://127.0.0.1:{browser.active_port()}/json")) if t["type"]=="page"}
    def chat(follow=False):
        prompt=("In Chrome use my open "+SITE+"inventory.html tab. Sort by price low to high. "
                "Tell me the first two product names, their prices and the total. Leave it sorted and the cart empty.")
        if case=="public_named":
            prompt=("Use the Swag Labs tab where I'm signed in on Chrome. "
                    "What are the two cheapest products and how much are they together? Just look, don't change anything.")
        if case=="public_named_sort":
            prompt=("In Chrome use the Swag Labs tab I'm logged into. Sort by price low to high. "
                    "What are the first two products, their prices and the total?")
        if cart_case:
            prompt=("In Chrome use my open "+SITE+"inventory.html tab. Put the two cheapest products in my cart. "
                    "Open the cart and tell me what's in it and the total. Don't check out.")
        if follow=="confirm":
            prompt="go ahead"
        elif follow:
            prompt="Actually, remove the more expensive one. What's left and how much is it?"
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
        # Keep the public demo session in a separate temporary Chrome context.
        import websockets
        if profiles:
            for browser,profile in ((signed,profiles["red"]),(guest,profiles["blue"])):
                tab,=profile.tabs()
                info=await browser.identify_chrome(profile.port)
                assert info["pid"]==profile.proc.pid and info["profile_mode"]=="guest"
                result=await browser.adopt_user_chrome(port=profile.port,expected_instance=info["browser_instance"])
                assert result["success"],result.get("error")
                browser.active_tab_id=tab["id"]
        else:
            await signed.ensure_browser_running()
            version=json.loads(await signed._devtools(f"http://127.0.0.1:{signed.active_port()}/json/version"))
            async with websockets.connect(version["webSocketDebuggerUrl"]) as socket_ws:
                context=await signed._send_cdp(socket_ws,"Target.createBrowserContext")
                page=await signed._send_cdp(socket_ws,"Target.createTarget",{
                    "browserContextId":context["browserContextId"],"url":"about:blank"})
                signed.active_tab_id=page["targetId"]
        signed_tab=signed.active_tab_id
        for browser in (signed,guest):
            assert (await browser.navigate(SITE))["success"]
            await browser._wait_for_page_ready()
        async def verify_context():
            if profiles:
                assert signed.active_tab_id==signed_tab and set(await tabs(signed))=={signed_tab}
                return
            assert signed.active_tab_id==page["targetId"]
            async with websockets.connect(version["webSocketDebuggerUrl"]) as ws:
                info=await signed._send_cdp(ws,"Target.getTargetInfo",{"targetId":signed.active_tab_id})
                assert info["targetInfo"]["browserContextId"]==context["browserContextId"]
        await verify_context()
        await fixture_login(signed)
        if profiles:
            scan=await signed.observe()
            # Check the exact live control, including anchors without href.
            anchor=(await signed.evaluate_js("""document.querySelector('a.shopping_cart_link')
                       ?.getAttribute('data-xod-idx')""")).get("result")
            assert anchor and any(str(e["index"])==anchor and "cart" in (e.get("label") or "").lower()
                                  for e in scan["elements"])
        assert signed.current_url==target
        initial_order,initial=await inspect()
        assert (await signed.evaluate_js("""(() => {
            window.shopChanges=0;
            window.shopClicks=[];
            document.addEventListener('click', event=>{
              const el=event.target.closest('button,a');
              if(!el)return;
              const key=el.getAttribute('data-test')||el.id||el.innerText;
              if(/checkout|finish/i.test(key)){
                event.preventDefault();event.stopImmediatePropagation();window.shopClicks.push('blocked');
              }
              if(/^add-to-cart|^remove/.test(key)){
                window.shopClicks.push([key,el.closest('.inventory_item,.cart_item')?.querySelector('.inventory_item_name')?.innerText]);
              }
            },true);
            document.addEventListener('change', event=>{
              if(event.target.matches('select')) window.shopChanges++;
            },true);
            return true;
        })()""")).get("result")
        expected=sorted(initial,key=lambda row:row[0])
        assert initial!=expected and initial_order!="lohi"
        before=await tabs(signed),await tabs(guest)
        assert target in before[0].values() and SITE in before[1].values()
        ports=({p.port:p.proc.pid for p in profiles.values()} if profiles else
               {b.active_port():b.proc.pid for b in (guest,signed)})
        async def identify(self,endpoint):
            assert endpoint in ports
            info=await BrowserSandboxService.identify_chrome(self,endpoint)
            assert info["kind"]=="xod_sandbox" and info["pid"]==ports[endpoint]
            return dict(info,kind="user_chrome")
        if case in ("public_named","public_named_sort"):
            for browser in (signed,guest):
                tab=browser.active_tab_id
                marker=await bc.account_matches(browser,browser.active_port(),
                    dict(id=tab,url=browser.current_url),bc.SIGNED_IN_TAB)
                assert marker is (browser is signed), "unexpected session marker"
        # Deliberately prefer the wrong browser. The chat must use site evidence.
        identity=nullcontext() if profiles else patch.object(sb,"identify_chrome",identify.__get__(sb))
        discovery=nullcontext() if profiles else patch.object(bc,"ports",return_value=list(ports))
        with patch.dict(os.environ,XOD_USER_CHROME_PORT=str(port)), identity, discovery, focus or nullcontext():
            t0=time.monotonic()
            if case=="public_cart_edit":
                from app.services.llm import llm_service
                chat_model=llm_service.chat_completion
                async def change_during_planning(*args,**kwargs):
                    result=await chat_model(*args,**kwargs)
                    if not edited and sb.current_url==SITE+"cart.html" and kwargs.get("task")=="browser_step":
                        removed=(await signed.evaluate_js("""(() => {
                            const items=document.querySelectorAll('.cart_item');
                            if(location.href!=='https://www.saucedemo.com/cart.html'||items.length!==2) return false;
                            const button=items[0].querySelector('button[data-test^="remove-"]');
                            if(!button)return false;
                            button.click();
                            return true;
                        })()""")).get("result")
                        if removed:
                            edited.append(True)
                    return result
                with patch.object(llm_service,"chat_completion",change_during_planning):
                    answer,status,usage=await asyncio.to_thread(chat)
            else:
                answer,status,usage=await asyncio.to_thread(chat)
            first = None
            if case in ("public_cart_follow","public_cart_changed","public_cart_pending"):
                reply=answer.split("<details>")[0]
                amounts={f"${v:.2f}" for v,_ in expected[:2]} | {f"${sum(v for v,_ in expected[:2]):.2f}"}
                first = dict(answer=answer[:500],status=status,models=list(usage),
                             verified_total=set(re.findall(r"\$[0-9]+(?:\.[0-9]+)?",reply))==amounts
                             and all(n in reply for _,n in expected[:2]))
                if status=="completed" and sb.active_tab_id==signed_tab and sb.current_url==SITE+"cart.html":
                    first["rows"]=(await signed.evaluate_js("""[...document.querySelectorAll('.cart_item')].map(
                        n=>n.querySelector('.inventory_item_name').innerText).sort()""")).get("result")
                    if first["rows"]==sorted(n for _,n in expected[:2]):
                        async def manual_edit():
                            assert (await signed.evaluate_js("""(() => {
                                const button=document.querySelector('.cart_item button[data-test^="remove-"]');
                                if (!button) return false;
                                button.click();
                                return true;
                            })()""")).get("result")
                            await asyncio.sleep(.3)
                        if profiles and case=="public_cart_follow":
                            first["scroll"]=(await signed.evaluate_js("""(() => {
                                window.scrollTo({top:document.documentElement.scrollHeight,behavior:'instant'});
                                return [...document.querySelectorAll('.cart_item button')].map(b=>b.getBoundingClientRect().bottom);
                            })()""")).get("result")
                        if case=="public_cart_changed":
                            await manual_edit()
                        answer,status,usage=await asyncio.to_thread(chat,True)
                        if case in ("public_cart_follow","public_cart_pending") and status=="needs_confirmation":
                            first["confirmation"]=answer[:300]
                            assert expected[1][1] in answer and "Confirm cart change" in answer and not usage
                            assert (await signed.evaluate_js("window.shopClicks.length")).get("result")==2
                            if case=="public_cart_pending":
                                await manual_edit()
                            answer,status,usage=await asyncio.to_thread(chat,"confirm")
            elapsed=round(time.monotonic()-t0,2)
            correct=(sb.active_port()==signed.active_port() and (sb.attached_identity or {}).get("pid")==ports[signed.active_port()]
                     and sb.active_tab_id in before[0] and before[0][sb.active_tab_id]==target)
            final_tabs=await tabs(signed),await tabs(guest)
            intact=before==final_tabs
            if cart_case:
                intact=(before[1]==final_tabs[1] and set(before[0])==set(final_tabs[0])
                        and final_tabs[0].get(sb.active_tab_id)==SITE+"cart.html")
            if sb.browser_mode=="user_chrome":
                sb.detach_user_chrome()

        if cart_case:
            evidence=(await signed.evaluate_js("""(() => ({
              clicks:window.shopClicks,
              rows:[...document.querySelectorAll('.cart_item')].map(n=>[
                n.querySelector('.inventory_item_name').innerText,
                n.querySelector('.inventory_item_price').innerText,
                n.querySelector('.cart_quantity').innerText])
            }))()""")).get("result")
            clicks=evidence.get("clicks") or []
            names=sorted(n for _,n in expected[:2])
            once=(len(clicks)==2 and all(isinstance(c,list) and c[0].startswith("add-to-cart") for c in clicks)
                  and sorted(c[1] or "" for c in clicks)==names)
            rows=sorted(evidence["rows"])
            wanted=sorted([[n,f"${v:.2f}","1"] for v,n in expected[:2]])
            cart=rows==wanted
            visible=answer.split("<details>")[0]
            reported=all(name in visible for name in names)
            total=f"${sum(v for v,_ in expected[:2]):.2f}" in visible
            served=set(usage)=={"accounts/fireworks/models/"+model}
            steps=(sb.latest_mission or {}).get("steps",[])
            print("Cart checks",[(step.get("action"),step.get("status"),step.get("landing")) for step in steps],flush=True)
            passed=correct and intact and cart and once and served and reported and total and status=="completed"
            verdict=(sb.latest_mission or {}).get("verdict") or {}
            if case=="public_cart_edit":
                passed=(correct and intact and served and edited==[True] and len(rows)==1 and rows[0] in wanted
                        and len(clicks)==3 and clicks[-1][0].startswith("remove-")
                        and status=="incomplete" and not total and verdict.get("reason")=="cart_changed"
                        and verdict.get("passed") is False and f"${sum(v for v,_ in expected[:2]):.2f}" not in answer)
            if case in ("public_cart_follow","public_cart_changed","public_cart_pending"):
                price, name = expected[0]
                once=(len(clicks)==3 and all(isinstance(c,list) for c in clicks)
                      and all(c[0].startswith("add-to-cart") for c in clicks[:2])
                      and sorted(c[1] for c in clicks[:2])==names
                      and clicks[2][0].startswith("remove-") and clicks[2][1]==expected[1][1])
                cart=rows==[[name,f"${price:.2f}","1"]]
                reported=name in visible
                total=f"${price:.2f}" in visible and f"${sum(v for v,_ in expected[:2]):.2f}" not in visible
                passed=(correct and intact and first["verified_total"] and first.get("rows")==names and first["models"]==["accounts/fireworks/models/"+model]
                        and (served or not usage) and "confirmation" in first
                        and once and cart and reported and total and status=="completed")
                if case in ("public_cart_changed","public_cart_pending"):
                    passed=(correct and intact and first.get("rows")==names
                            and first["models"]==["accounts/fireworks/models/"+model] and (served or not usage)
                            and (case!="public_cart_pending" or "confirmation" in first)
                            and len(clicks)==3 and all(isinstance(c,list) for c in clicks)
                            and all(c[0].startswith("add-to-cart") for c in clicks[:2])
                            and sorted(c[1] for c in clicks[:2])==names and clicks[-1][0].startswith("remove-")
                            and len(rows)==1 and rows[0] in wanted and status!="completed"
                            and ("cart changed" in visible.lower() or "previous chrome tab" in visible.lower()))
            return dict(session=sid,case=case,model=model,seconds=elapsed,status=status,correct_profile=correct,
                        tabs=intact,first=first,verdict=verdict.get("reason"),items=rows,cart=cart,clicks=clicks,once=once,names=reported,total=total,
                        models=list(usage),answer=answer[:650],edited=bool(edited),passed=bool(passed))
        order,after=await inspect()
        steps=(sb.latest_mission or {}).get("steps",[])
        print("Selection checks",[(step.get("action"),step.get("landing")) for step in steps],flush=True)
        sorted_ok=order=="lohi" and sorted(after)==sorted(initial) and [r[0] for r in after]==[r[0] for r in expected]
        visible=answer.split("<details>")[0]
        if case=="public_named":
            sorted_ok=initial==after and order==initial_order
        reported=all(n in visible and f"${v:.2f}" in visible for v,n in expected[:2])
        total=f"${sum(v for v,_ in expected[:2]):.2f}" in visible
        changes=(await signed.evaluate_js("window.shopChanges")).get("result")
        served=set(usage)=={"accounts/fireworks/models/"+model}
        if case=="public_named":
            served=(not usage and (sb.latest_mission or {}).get("verified_read")=="catalog"
                    and [s["action"] for s in steps]==["finish"])
        if case in ("public_named","public_named_sort"):
            total=total and set(re.findall(r"\$[0-9]+(?:\.[0-9]+)?",visible))==(
                {f"${v:.2f}" for v,_ in expected[:2]} | {f"${sum(v for v,_ in expected[:2]):.2f}"})
        passed=correct and intact and sorted_ok and reported and total and status=="completed" and served and changes==(0 if case=="public_named" else 1)
        return dict(session=sid,case=case,model=model,seconds=elapsed,status=status,correct_profile=correct,
                    tabs=intact,sorted_ok=sorted_ok,prices=reported,total=total,cart_empty=True,
                    changes=changes,verified_read=(sb.latest_mission or {}).get("verified_read"),models=list(usage),answer=answer[:500],passed=passed)
    finally:
        try:
            if signed.current_url in (target,SITE+"cart.html"):
                # The logout link exists while the sidebar is offscreen. Check
                # actual hit testing and stable geometry before the single click.
                menu=await run_browser_steps(signed,[dict(action="click",target="#react-burger-menu-btn")],
                    owner="fixture-menu",max_recoveries=0)
                assert menu["status"]=="completed",menu.get("steps")
                previous=None
                for _ in range(40):
                    rect=(await signed.evaluate_js("""(() => {
                        const link=document.querySelector('#logout_sidebar_link');
                        if(!link || link.closest('[aria-hidden=true]')) return null;
                        const r=link.getBoundingClientRect();
                        if(!link.contains(document.elementFromPoint(r.x+r.width/2,r.y+r.height/2)))return null;
                        return [r.x,r.y,r.width,r.height];
                    })()""")).get("result")
                    if rect and rect==previous:
                        break
                    previous=rect
                    await asyncio.sleep(.1)
                else:
                    raise AssertionError("Logout link never became stable and clickable")
                step=await run_browser_steps(signed,[dict(action="click",target="#logout_sidebar_link",once=True)],
                    owner="fixture-logout",max_recoveries=0)
                assert step["status"]=="completed",step.get("steps")
                assert (await signed.navigate(target))["success"]
                await verify_context()
                assert signed.current_url==SITE
                if profiles and cart_case:
                    # A pair is reused between models. Only reset the disposable
                    # practice site's local cart after confirmed logout.
                    assert profiles["red"].proc.pid==ports[signed.active_port()]
                    assert (await signed.evaluate_js("""(() => {
                        if(location.href!=="https://www.saucedemo.com/" || !document.querySelector("#login-button")) return false;
                        localStorage.removeItem("cart-contents");
                        return true;
                    })()""")).get("result")
                print("PASS public shop logout verified",flush=True)
        finally:
            if profiles:
                for browser in (signed,guest):
                    browser.detach_user_chrome()
            else:
                await asyncio.gather(*(asyncio.to_thread(b.close) for b in (guest,signed)))
