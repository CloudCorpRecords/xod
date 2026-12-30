"""Opt-in live comparison using only the public login demo and disposable Chrome."""
import asyncio
import json
import os
from pathlib import Path
import re
import socket
import sys
import time
from unittest.mock import patch

sys.path.append(str(Path(__file__).resolve().parents[1]/"smoke"))
from demo_login import fill_demo

SITE="https://the-internet.herokuapp.com"


async def run_session(p, sb, case, model, root):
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
    async def check(browser,url,selector):
        destination = "/login" if selector=="form#login" else "/secure"
        rec=await run_browser_steps(browser,[dict(action="navigate",url=SITE+url,expect={"url_contains":destination}),
                            dict(action="assert",expect={"selector":selector})],owner="session-test",max_recoveries=0 if url=="/logout" else 1)
        assert rec["status"]=="completed", rec.get("final_url")
        return rec["final_url"]
    async def tabs(browser):
        return {t["id"]:t["url"] for t in json.loads(await browser._devtools(
            f"http://127.0.0.1:{browser.active_port()}/json")) if t["type"]=="page"}
    def chat():
        prompt=("In Chrome, use the already open tab where I'm logged in at "+SITE+
                ". What heading, account name and button do you see? Leave the page as it is.")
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
    try:
        assert await check(signed,"/login","form#login")==SITE+"/login"
        await fill_demo(signed)
        result=await run_browser_steps(signed,[dict(action="click",target="button[type=submit]",once=True,
                                              expect={"url_contains":"/secure"})],owner="session-test",max_recoveries=0)
        assert result["status"]=="completed" and result["final_url"]==SITE+"/secure", result.get("final_url")
        assert await check(guest,"/secure","form#login")==SITE+"/login"
        assert await check(signed,"/secure","a[href$='/logout']")==SITE+"/secure"
        visible=(await signed.evaluate_js("document.body.innerText")).get("result","")
        name=re.search(r"(?im)^Logged in as\s+(\S+)",visible)
        assert name and name[1]=="tomsmith"
        assert "secure area" in visible.lower() and "logout" in visible.lower()
        before=await tabs(signed),await tabs(guest)
        assert SITE+"/login" in before[1].values() and SITE+"/secure" in before[0].values()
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
                     and sb.active_tab_id in before[0] and before[0][sb.active_tab_id]==SITE+"/secure")
            intact=before==(await tabs(signed),await tabs(guest))
            if sb.browser_mode=="user_chrome":
                sb.detach_user_chrome()
        signed_ok=await check(signed,"/secure","a[href$='/logout']")==SITE+"/secure"
        guest_ok=await check(guest,"/secure","form#login")==SITE+"/login"
        claims=re.findall(r"(?i)\b(?:logged|signed)[ -]in as\s*:?\s*[\x22\x27\u201c]?([\w@.+-]+)",answer.replace("*","").replace(chr(96),""))
        supported=(bool(re.search(r"(?i)\b"+re.escape(name[1])+r"\b",answer))
                   and all(c.rstrip(".").casefold()==name[1].casefold() for c in claims))
        passed=(supported and correct and intact and signed_ok and guest_ok and status=="completed"
                and "secure area" in answer.lower() and "logout" in answer.lower().replace(" ","")
                and set(usage)=={"accounts/fireworks/models/"+model})
        return dict(session=sid,case=case,model=model,seconds=elapsed,status=status,correct_profile=correct,
                    tabs=intact,identity_supported=supported,signed_ok=signed_ok,guest_ok=guest_ok,answer=answer[:300],passed=passed)
    finally:
        try:
            if signed.current_url==SITE+"/secure":
                assert await check(signed,"/logout","form#login")==SITE+"/login"
                assert await check(signed,"/secure","form#login")==SITE+"/login"
                print("PASS public demo logout verified",flush=True)
        finally:
            await asyncio.gather(*(asyncio.to_thread(b.close) for b in (guest,signed)))
