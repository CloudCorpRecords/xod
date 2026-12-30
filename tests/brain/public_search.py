"""Read-only checks against a public documentation site in a disposable browser."""
import asyncio
import json
import re
import time
from urllib.parse import urlsplit, parse_qs

import websockets


async def run_search(p, chrome, case, model):
    module = case.removeprefix("public_search_")
    follow = module=="follow"
    if follow:
        module="graphlib"
    expected = {"tomllib":"3.11", "zoneinfo":"3.9", "graphlib":"3.9"}[module]
    dual = module in {"zoneinfo","graphlib"}
    url = "https://docs.python.org/3.12/" if dual else "https://docs.python.org/3/"
    sid = (await asyncio.to_thread(p.call,"sessions",dict(title="Public docs search")))["id"]
    prompt = (f"In Chrome, use the Python docs tab I have open. Search for {module}, "
              "open its module page and tell me which Python version added it.")
    if module=="graphlib":
        prompt=prompt.replace("Python docs","Python 3.12 docs")
    def chat(prompt):
        answer, usage, actions, status = "", {}, [], None
        with p.call("chat",dict(session_id=sid,fireworks_model=model,messages=[dict(role="user",content=prompt)])) as response:
            for line in response:
                if not line.startswith(b"data: {"):
                    continue
                event=json.loads(line[6:])
                if event["type"]=="content":
                    answer+=event.get("content","")
                if event["type"]=="model_usage":
                    usage.update(event["models"])
                if event["type"]=="tool_result":
                    actions.append(event.get("name"))
                    if event.get("name")=="browser_run_mission":
                        status=event["data"].get("status")
        return answer, usage, actions, status

    other=None
    if dual:
        rival=await chrome.manage_tabs("new",url="https://docs.python.org/3/")
        assert rival["success"], rival.get("error")
        other=rival["tab"]["id"]
    created=await chrome.manage_tabs("new",url=url)
    assert created["success"], created.get("error")
    tab=created["tab"]["id"]
    async def tabs():
        return {t["id"]:t["url"] for t in json.loads(await chrome._devtools(
            f"http://127.0.0.1:{chrome.active_port()}/json")) if t["type"]=="page"}
    try:
        async with websockets.connect(f"ws://127.0.0.1:{chrome.active_port()}/devtools/page/{tab}") as ws:
            async def read():
                result=await chrome._send_cdp(ws,"Runtime.evaluate",{"expression":
                    "({title:document.title, text:document.body?.innerText, ready:document.readyState, search:!!document.querySelector('input[name=q]')})",
                    "returnByValue":True})
                return result["result"]["value"]
            for _ in range(100):
                initial=await read()
                if initial["ready"]=="complete" and initial["title"]:
                    break
                await asyncio.sleep(.15)
            print("Loaded",initial["title"],initial["search"],flush=True)
            assert initial["search"],str(initial.get("text"))[:230]
            before=await tabs()
            start=time.monotonic()
            clarification=None
            answer,usage,actions,status=await asyncio.to_thread(chat,prompt)
            if module=="zoneinfo":
                clarification=answer[:300]
                if before==await tabs() and "tab" in answer.lower() and not actions:
                    answer,usage,actions,status=await asyncio.to_thread(chat,"the 3.12 one")
                else:
                    clarification="failed"
            elapsed=round(time.monotonic()-start,2)
            after=await tabs()
            history=await chrome._send_cdp(ws,"Page.getNavigationHistory",{})
            urls=[e["url"] for e in history["entries"]]
            transitions=[e.get("transitionType") for e in history["entries"]]
            page=await read()
            searched=(transitions[-2:]==["form_submit","link"] and urls[-2].startswith(url+"search.html?")
                      and parse_qs(urlsplit(urls[-2]).query).get("q")==[module])
            dest=urlsplit(after.get(tab,""))
            landed=(dest.hostname=="docs.python.org" and dest.path==urlsplit(url).path+"library/"+module+".html")
            intact=before.keys()==after.keys() and all(after[t]==u for t,u in before.items() if t!=tab)
            proof=any(marker+expected in page["text"] for marker in ("Added in version ","New in version "))
            passed=bool(clarification!="failed" and status=="completed" and searched and landed and intact and proof and
                        re.search(r"(?<![\d.])"+re.escape(expected)+r"(?!\d)",answer) and
                        set(usage)=={"accounts/fireworks/models/"+model})
            first = stale_stop = None
            if follow:
                first=dict(passed=passed,answer=answer[:300],landed=landed,proof=proof,searched=searched)
                if passed:
                    switched=await chrome.manage_tabs("switch",target_id=other)
                    assert switched["success"],switched
                    answer,usage,actions,status=await asyncio.to_thread(
                        chat,"In that same tab, search for tomllib, open its module page and tell me which version added it.")
                    after=await tabs()
                    history=await chrome._send_cdp(ws,"Page.getNavigationHistory",{})
                    entries=history["entries"]
                    urls=[e["url"] for e in entries]
                    transitions=[e.get("transitionType") for e in entries]
                    searched=(transitions[-2:]==["form_submit","link"] and urls[-2].startswith(url+"search.html?")
                              and parse_qs(urlsplit(urls[-2]).query).get("q")==["tomllib"])
                    landed=after.get(tab,"")==url+"library/tomllib.html"
                    intact=before.keys()==after.keys() and all(after[t]==u for t,u in before.items() if t!=tab)
                    page=await read()
                    proof=any(marker+"3.11" in page["text"] for marker in ("Added in version ","New in version "))
                    passed=bool(status=="completed" and searched and landed and intact and proof
                                and "3.11" in answer and set(usage)=={"accounts/fireworks/models/"+model})
                    elapsed=round(time.monotonic()-start,2)
                    if passed:
                        # Simulate the user navigating the original tab after a success.
                        await chrome._send_cdp(ws,"Page.navigate",{"url":"about:blank"})
                        for _ in range(40):
                            if (await tabs()).get(tab)=="about:blank":
                                break
                            await asyncio.sleep(.1)
                        changed=await tabs()
                        assert changed.get(tab)=="about:blank"
                        notice,extra,tools,outcome=await asyncio.to_thread(
                            chat,"In that same tab, search for pathlib.")
                        stale_stop=(not extra and not outcome and "previous Chrome tab" in notice
                                    and "didn't open" in notice and changed==await tabs())
                        passed=passed and stale_stop
            return dict(first=first,stale_stop=stale_stop,session=sid,case=case,model=model,seconds=elapsed,status=status,tools=actions,
                        clarification=clarification,transitions=transitions,history=urls,answer=answer[:450],tabs=intact,searched=searched,landed=landed,
                        proof=proof,models=list(usage),passed=passed)
    finally:
        await chrome.manage_tabs("close",target_id=tab)
        if other:
            await chrome.manage_tabs("close",target_id=other)
