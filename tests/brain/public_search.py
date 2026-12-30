"""Read-only checks against a public documentation site in a disposable browser."""
import asyncio
import json
import os
import re
import time
from urllib.parse import urlsplit, parse_qs

import websockets


async def run_search(p, chrome, case, model):
    module = case.removeprefix("public_search_")
    duplicate = module=="duplicate"
    if duplicate:
        module="zoneinfo"
    contextual = module=="context"
    follow = module=="follow" or contextual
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

    changes=[]
    def watched_chat(message):
        if not duplicate:
            return chat(message)
        from visible_profiles import Profile
        with Profile(chrome.proc,chrome.active_port()).watch_pages() as events:
            result=chat(message)
        changes.append(events)
        assert not any(events.values()),events
        return result

    other=None
    if dual:
        rival=await chrome.manage_tabs("new",url=url if duplicate else "https://docs.python.org/3/")
        assert rival["success"], rival.get("error")
        other=rival["tab"]["id"]
    created=await chrome.manage_tabs("new",url=url)
    assert created["success"], created.get("error")
    tab=created["tab"]["id"]
    if duplicate:
        tab,other=other,tab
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
            if duplicate:
                for _ in range(100):
                    pages=json.loads(await chrome._devtools(f"http://127.0.0.1:{chrome.active_port()}/json"))
                    if sum(t.get("url")==url and t.get("title")==initial["title"] for t in pages)==2:
                        break
                    await asyncio.sleep(.15)
                else:
                    raise AssertionError("Expected two identical loaded documentation tabs")
            before=await tabs()
            start=time.monotonic()
            clarification=None
            answer,usage,actions,status=await asyncio.to_thread(watched_chat,prompt)
            if module=="zoneinfo":
                clarification=answer[:300]
                if before==await tabs() and "tab" in answer.lower() and not actions:
                    if duplicate:
                        # An unrelated active tab must not transfer the task or prompt inference.
                        unrelated=next(t for t in before if t not in (tab,other))
                        async with websockets.connect(f"ws://127.0.0.1:{chrome.active_port()}/devtools/page/{unrelated}") as scratch:
                            await chrome._send_cdp(scratch,"Page.bringToFront",{})
                            notice,cost,tools,outcome=await asyncio.to_thread(watched_chat,"use the selected tab")
                            assert not cost and not tools and not outcome and "tab" in notice and before==await tabs(),notice
                        # Only the test user brings the older of the two tabs forward.
                        await chrome._send_cdp(ws,"Page.bringToFront",{})
                        assert (await chrome._send_cdp(ws,"Runtime.evaluate",{"expression":"document.visibilityState"}))["result"]["value"]=="visible"
                    answer,usage,actions,status=await asyncio.to_thread(watched_chat,"use the tab I selected" if duplicate else "the 3.12 one")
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
                    if contextual:
                        question="What does that page say happens if there's a cycle? Quote the sentence."
                        answer,usage,actions,status=await asyncio.to_thread(chat,question)
                        current=await tabs()
                        active=await read()
                        here=await chrome._send_cdp(ws,"Page.getNavigationHistory",{})
                        intact=current==after and here["currentIndex"]==history["currentIndex"]
                        sentence="If any cycle is detected, CycleError will be raised, but get_ready() can still be used to obtain as many nodes as possible until cycles block more progress."
                        clean=lambda t: " ".join(t.replace(chr(92)+"_", "_").replace("¶","").replace("`","").split())
                        proof=clean(sentence) in clean(active["text"])
                        passed=bool(status=="completed" and actions==["browser_run_mission"] and intact and proof
                                    and clean(sentence) in clean(answer) and set(usage)=={"accounts/fireworks/models/"+model})
                    else:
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
                            chat,"What does that page say about get_ready()?" if contextual else "In that same tab, search for pathlib.")
                        stale_stop=(not extra and not outcome and "previous Chrome tab" in notice
                                    and "didn't open" in notice and changed==await tabs())
                        passed=passed and stale_stop
            return dict(tab_events=changes,first=first,stale_stop=stale_stop,session=sid,case=case,model=model,seconds=elapsed,status=status,tools=actions,
                        clarification=clarification,transitions=transitions,history=urls,answer=answer[:450],tabs=intact,searched=searched,landed=landed,
                        proof=proof,models=list(usage),passed=passed)
    finally:
        await chrome.manage_tabs("close",target_id=tab)
        if other:
            await chrome.manage_tabs("close",target_id=other)


def run_pair(p, model, profiles):
    """Type into the other browser while XOD searches real documentation."""
    from concurrent.futures import ThreadPoolExecutor
    target, other = profiles["red"], profiles["blue"]
    base = "https://docs.python.org/3.12/"
    rival = "https://docs.python.org/3.13/"
    def evaluate(profile, expression):
        return profile.call("Runtime.evaluate", expression=expression, returnByValue=True)["result"].get("value")
    def snapshot(profile):
        return [(t["id"], t["url"]) for t in profile.tabs()]
    def history(profile):
        return [(e["url"], e["transitionType"]) for e in profile.call("Page.getNavigationHistory")["entries"]]
    for profile, url in ((target, base), (other, rival)):
        profile.call("Page.navigate", url=url)
        for _ in range(120):
            if evaluate(profile, "document.readyState==='complete' && !!document.querySelector('input[name=q]')") and snapshot(profile)[0][1]==url:
                break
            time.sleep(.15)
        else:
            raise AssertionError(evaluate(profile,"document.body.innerText.slice(0,200)"))
        print("Ready", evaluate(profile,"document.title"),flush=True)
    before, side, prior = snapshot(target), snapshot(other), history(other)
    assert evaluate(other, "document.querySelector('input[name=q]').focus(); document.activeElement.name==='q'")
    sid=p.call("sessions",dict(title="Public docs across profiles"))["id"]
    def chat(prompt, folder=None):
        answer, usage, state = "", {}, None
        with p.call("chat",dict(session_id=sid,fireworks_model=model,active_workspace_path=folder,
                                messages=[dict(role="user",content=prompt)])) as res:
            for line in res:
                if not line.startswith(b"data: {"):
                    continue
                event=json.loads(line[6:])
                if event["type"]=="content":
                    answer+=event.get("content","")
                if event["type"]=="model_usage":
                    usage.update(event["models"])
                if event["type"]=="tool_result" and event.get("name")=="browser_run_mission":
                    state=event["data"].get("status")
        return answer, usage, state
    start=time.monotonic()
    typed=""
    turns=[]
    short = os.getenv("XOD_TEST_SHORT_FOLLOWUP") == "1"
    lookups = [
        ("graphlib", "3.9", "x", "In Chrome, use the Python 3.12 docs tab I have open. Search for graphlib, "
                                  "open its module page and tell me which Python version added it."),
        ("tomllib", "3.11", "y", "What about tomllib?" if short else
         "Can you search for tomllib in that same tab, open its module page and tell me which Python version added it?"),
    ]
    if short:
        lookups.append(("contextvars", "3.7", "z", "And contextvars?"))
    for module, version, char, prompt in lookups:
        previous = len(typed)
        with ThreadPoolExecutor(max_workers=1) as pool:
            job=pool.submit(chat,prompt)
            while not job.done() and len(typed)<previous+120:
                other.call("Input.insertText",text=char)
                typed+=char
                time.sleep(.35)
            answer,usage,status=job.result()
        visits=history(target)
        page=evaluate(target,"document.body.innerText") or ""
        proof=any(marker+version in page for marker in ("Added in version ", "New in version "))
        intact=(snapshot(other)==side and history(other)==prior and len(typed)>previous+1
                and evaluate(other,"document.activeElement.name==='q' && document.activeElement.value")==typed)
        searched=(len(visits)>=3 and visits[-2][1]=="form_submit" and visits[-2][0].startswith(base+"search.html?")
                  and parse_qs(urlsplit(visits[-2][0]).query).get("q")==[module] and visits[-1][1]=="link")
        landed=snapshot(target)==[(before[0][0],base+"library/"+module+".html")]
        passed=bool(intact and proof and searched and landed and status=="completed" and version in answer
                    and set(usage)=={"accounts/fireworks/models/"+model})
        if short:
            passed = passed and f"{module} was added in version {version}. See {base}library/{module}.html" in answer
            if module == "graphlib":
                passed = passed and base + "whatsnew/3.9.html#new-modules" in answer
            if module == "contextvars":
                passed = passed and "3.7.1" not in answer
        turns.append(dict(module=module,passed=passed,characters=len(typed)-previous,intact=intact,proof=proof,
                          searched=searched,landed=landed,answer=answer[:360],status=status,usage=usage))
        if not passed:
            break
    stale_stop = exported = None
    if short and passed and os.getenv("XOD_TEST_LOOKUP_EXPORT") == "1":
        import csv
        from pathlib import Path
        import tempfile
        with tempfile.TemporaryDirectory() as folder:
            original = path = Path(folder) / "research.csv"
            collision = os.getenv("XOD_TEST_LOOKUP_COLLISION") == "1"
            if collision:
                original.write_bytes(b"keep")
            answer, usage, state = chat("Save those results with source links as research.csv", folder)
            if collision:
                assert not usage and not state and "already exists" in answer, answer[:240]
                assert original.read_bytes() == b"keep" and set(Path(folder).iterdir()) == {original}
                answer, usage, state = chat("call it comparison.csv instead", folder)
                path = Path(folder) / "comparison.csv"
                assert original.read_bytes() == b"keep"
            records = []
            if path.is_file():
                with path.open("r", encoding="utf8", newline="") as stream:
                    records = list(csv.DictReader(stream))
            exported = bool(len(records) == len(lookups) and not usage and not state
                and set(Path(folder).iterdir()) == {original, path}
                and f"Saved and reopened {path.name}" in answer and history(target) == visits
                and history(other) == prior and evaluate(other, "document.activeElement.value") == typed
                and all(r["Topic"] == module and version in r["Answer"]
                        and r["Source"] == base + "library/" + module + ".html"
                        for r,(module,version,_,_) in zip(records,lookups)))
            print("CSV result", exported, len(records), answer[:240], flush=True)
            if exported and os.getenv("XOD_TEST_LOOKUP_SAMPLES"):
                sample = Path(os.environ["XOD_TEST_LOOKUP_SAMPLES"]) / ("research-" + model + ".csv")
                with sample.open("xb") as out:
                    out.write(path.read_bytes())
            passed = exported
    elif short and passed:
        target.call("Page.navigate", url="about:blank")
        for _ in range(50):
            if snapshot(target) == [(before[0][0], "about:blank")]:
                break
            time.sleep(.1)
        assert snapshot(target) == [(before[0][0], "about:blank")]
        changed = history(target)
        notice, extra, outcome = chat("How about pathlib?")
        stale_stop = bool(not extra and not outcome and "previous Chrome tab" in notice
                          and snapshot(target) == [(before[0][0], "about:blank")]
                          and history(target) == changed and history(other) == prior and snapshot(other) == side
                          and evaluate(other, "document.activeElement.value") == typed)
        passed = passed and stale_stop
    return dict(case="docs_pair",model=model,session=sid,seconds=round(time.monotonic()-start,2),
                passed=passed,turns=turns,history=visits,characters=len(typed),stale_stop=stale_stop,exported=exported)
