"""Check background tab creation against two real isolated Chrome storage contexts."""
import asyncio
import os
from pathlib import Path
import socket
import sys
import tempfile

ROOT=Path(__file__).resolve().parents[2]
BACKEND=Path(os.environ.get("XOD_BENCH_BACKEND",ROOT)).resolve()
sys.path.insert(0,str(BACKEND))


async def run(root):
    os.environ.update(XOD_DATA_DIR=str(root),XOD_NO_UPDATE_CHECK="1",XOD_SPEECH="off",
                      PYTHON_KEYRING_BACKEND="keyring.backends.null.Keyring")
    from app.services import browser_sandbox as bs
    assert Path(bs.__file__).resolve().parents[2]==BACKEND
    with socket.socket() as sock:
        sock.bind(("127.0.0.1",0))
        port=sock.getsockname()[1]
    sb=bs.BrowserSandboxService(port=port,data_dir=str(root/"chrome"),fresh_profile=True)
    sb.headless=True
    import json
    import websockets
    requests=[]
    async def serve(reader,writer):
        try:
            request=await reader.readuntil(b"\r\n\r\n")
        except (asyncio.IncompleteReadError, ConnectionResetError):  # Chrome can discard speculative connections.
            writer.close()
            return
        if request.startswith(b"GET /destination "):
            requests.append(next((line for line in request.splitlines() if line.lower().startswith(b"cookie:")),b""))
        writer.write(b"HTTP/1.1 200 OK\r\nContent-Type: text/html\r\nConnection: close\r\n\r\n<title>Destination</title><body>Ready</body>")
        await writer.drain()
        writer.close()
    server=await asyncio.start_server(serve,"127.0.0.1",0)
    url=f"http://127.0.0.1:{server.sockets[0].getsockname()[1]}/destination"
    token=bs.background_chrome.set("")
    try:
        await sb.ensure_browser_running()
        version=json.loads(await sb._devtools(f"http://127.0.0.1:{port}/json/version",2))
        async with websockets.connect(version["webSocketDebuggerUrl"]) as ws:
            async def call(method, **params):
                return await sb._send_cdp(ws,"Target."+method,params)
            async def context(target):
                return (await call("getTargetInfo",targetId=target))["targetInfo"]["browserContextId"]
            primary=next(t["targetId"] for t in (await call("getTargets"))["targetInfos"] if t["type"]=="page")
            isolated=(await call("createBrowserContext"))["browserContextId"]
            secondary=(await call("createTarget",url="about:blank",browserContextId=isolated))["targetId"]
            assert await context(primary)!=await context(secondary)
            for label,source in (("default",primary),("isolated",secondary)):
                await sb._send_cdp(ws,"Storage.setCookies",{"cookies":[{"name":"fixture","value":label,"url":url}],
                    **({"browserContextId":isolated} if source==secondary else {})})
                sb.active_tab_id=sb.claimed_tab_id=source
                sb.claim_owner="fixture"
                result=await sb.manage_tabs("new",url=url)
                assert result["success"],result
                child=result["tab"]["id"]
                assert sb.active_tab_id==sb.claimed_tab_id==child!=source
                assert await context(child)==await context(source),f"{label} crossed profile boundaries"
                assert requests[-1]==f"Cookie: fixture={label}".encode(),requests
                assert result["tab"]["title"]=="Destination"
                for _ in range(50):
                    info=(await call("getTargetInfo",targetId=child))["targetInfo"]
                    if info["url"]==url:
                        break
                    await asyncio.sleep(.05)
                assert info["url"]==url
                print("PASS",label,"target owns the requested URL",flush=True)
            from unittest.mock import patch
            send=sb._send_cdp
            async def force_default(ws,method,params=None,**kwargs):
                if method=="Target.createTarget":
                    params={k:v for k,v in params.items() if k!="browserContextId"}
                return await send(ws,method,params,**kwargs)
            async def target_ids():
                return {t["targetId"] for t in (await call("getTargets"))["targetInfos"] if t["type"]=="page"}

            before=await target_ids()
            with patch.object(sb,"_send_cdp",force_default):
                result=await sb.manage_tabs("new",url=url)
            assert not result["success"] and not result["retryable"]
            assert sb.claimed_tab_id==sb.active_tab_id==child
            assert len(requests)==2
            for _ in range(40):
                if await target_ids()==before:
                    break
                await asyncio.sleep(.05)
            else:
                raise AssertionError("Left a blank tab in the wrong profile")
            print("PASS misrouted blank removed before any destination request")
            failures=[]
            for mode in ("visible", "draft", "blank", "wrong-profile"):
                taken=[]
                async def take_over(sock,method,params=None,**kwargs):
                    if method!="Target.createTarget":
                        return await send(sock,method,params,**kwargs)
                    if mode=="wrong-profile":
                        params={k:v for k,v in params.items() if k!="browserContextId"}
                    result=await send(sock,method,params,**kwargs)
                    tab=result["targetId"]
                    taken.append(tab)
                    if mode=="visible":
                        await call("activateTarget",targetId=tab)
                    else:
                        async with websockets.connect(f"ws://127.0.0.1:{port}/devtools/page/{tab}") as page:
                            written=await send(page,"Runtime.evaluate",{"expression":
                                "document.body.innerHTML='<textarea>New work</textarea>';document.hidden"})
                            assert written["result"]["value"] is True, written
                    return result

                count=len(requests)
                with patch.object(sb,"_send_cdp",take_over):
                    result=await sb.manage_tabs("new",url="about:blank" if mode=="blank" else url)
                await asyncio.sleep(.25)
                live={t["targetId"]:t for t in (await call("getTargets"))["targetInfos"]}
                tab,=taken
                intact=tab in live and live[tab]["url"]=="about:blank"
                if intact and mode!="visible":
                    async with websockets.connect(f"ws://127.0.0.1:{port}/devtools/page/{tab}") as page:
                        read=await send(page,"Runtime.evaluate",{"expression":"document.querySelector('textarea')?.value"})
                        intact=read["result"].get("value")=="New work"
                ok=(intact and len(requests)==count and sb.claimed_tab_id==sb.active_tab_id==child
                    and not result["success"] and result.get("retryable") is False)
                print("PASS" if ok else "FAIL",mode,"preserved",intact,"requests",len(requests)-count,flush=True)
                if not ok:
                    failures.append(mode)
                sb.active_tab_id=sb.claimed_tab_id=child
                if tab in live:
                    await call("closeTarget",targetId=tab)
                    # Chrome acknowledges close before the tab disappears.
                    for _ in range(40):
                        if tab not in await target_ids():
                            break
                        await asyncio.sleep(.05)
                    else:
                        raise AssertionError("Temporary takeover tab did not close")
                    assert await target_ids()==before
                await call("activateTarget",targetId=secondary)
            assert not failures, failures
            sb.active_tab_id=sb.claimed_tab_id=None
            before=await target_ids()
            result=await sb.manage_tabs("new",url=url)
            assert not result["success"] and result.get("retryable") is False
            assert await target_ids()==before
            print("PASS ambiguous profile opened nothing")
            sb.active_tab_id=sb.claimed_tab_id="vanished"
            before=await target_ids()
            result=await sb.manage_tabs("new",url=url)
            assert not result["success"] and result.get("retryable") is False
            assert await target_ids()==before
            print("PASS missing source opened nothing")
            # Identical link in two profiles. Neither tab exposes an opener.
            sb.active_tab_id=sb.claimed_tab_id=secondary
            before=await target_ids()
            async def opened(**opts):
                new=(await call("createTarget",url=url,background=True,**opts))["targetId"]
                for _ in range(60):
                    info=(await call("getTargetInfo",targetId=new))["targetInfo"]
                    if info.get("url")==url:
                        assert not info.get("openerId")
                        return new
                    await asyncio.sleep(.05)
                raise AssertionError("Destination never loaded")
            unrelated=await opened()
            assert await context(unrelated)!=isolated
            wrong=await sb._popup_candidates(before,secondary,url)
            assert wrong==[], "A link in a different storage context matched the mission"
            current=await opened(browserContextId=isolated)
            with patch.object(sb,"_send_cdp",wraps=send) as calls:
                matches=await sb._popup_candidates(before,secondary,url)
                assert sum(c.args[1]=="Target.getTargets" for c in calls.await_args_list)==1
            assert [t["id"] for t in matches]==[current]
            assert await sb._popup_candidates(before,primary,url) is None
            print("PASS one target scan resolves the popup and a foreign opener is rejected")
            assert sb.active_tab_id==sb.claimed_tab_id==secondary
            print("PASS popup matching ignores identical URLs in another profile")
            async def no_context(ws,method,params=None,**kwargs):
                response=await send(ws,method,params,**kwargs)
                if method=="Target.getTargets":
                    for target in response["targetInfos"]:
                        if target["targetId"]==secondary:
                            target.pop("browserContextId",None)
                return response
            with patch.object(sb,"_send_cdp",no_context):
                assert await sb._popup_candidates(before,secondary,url) is None
                listing=await sb.manage_tabs("list")
                assert not listing["success"] and not listing.get("tabs")
                assert not (await sb.claim_tab(current,owner="fixture"))["success"]
                assert sb.active_tab_id==sb.claimed_tab_id==secondary
            print("PASS missing source context stops popup selection")
            duplicate=await opened(browserContextId=isolated)
            matches=await sb._popup_candidates(before,secondary,url)
            assert {t["id"] for t in matches}=={current,duplicate}
            print("PASS two matching tabs in the original profile remain ambiguous")
            ids=await target_ids()
            for action in ("switch","close"):
                denied=await sb.manage_tabs(action,target_id=unrelated)
                assert not denied["success"] and not denied["retryable"],denied
                assert sb.active_tab_id==sb.claimed_tab_id==secondary
                assert await target_ids()==ids
            assert (await sb.manage_tabs("switch",target_id=current))["success"]
            assert sb.active_tab_id==sb.claimed_tab_id==current
            print("PASS background switch and close respect the claimed profile")
            inventory=await sb.manage_tabs("list")
            assert inventory["success"],inventory
            scoped={t["id"] for t in inventory["tabs"]}
            exposed=unrelated in scoped or primary in scoped
            moved=await sb.claim_tab(unrelated,owner="fixture")
            print("Foreign tab listed",exposed,"same-owner foreign claim allowed",moved["success"])
            assert not exposed and not moved["success"]
            assert {current,secondary,duplicate}<=scoped
            assert sb.active_tab_id==sb.claimed_tab_id==current
            print("PASS claimed background inventory and same-owner claim stay in one profile")
            index=next(i for i,t in enumerate(inventory["tabs"]) if t["id"]==duplicate)
            selected=await sb.manage_tabs("switch",target_index=index)
            assert selected["success"] and sb.active_tab_id==sb.claimed_tab_id==duplicate,selected
            assert (await sb.claim_tab(secondary,owner="fixture"))["success"]
            print("PASS tab index matches the scoped list and same-profile reclaim works")
            async def changed_owner(ws,method,params=None,**kwargs):
                response=await send(ws,method,params,**kwargs)
                if method=="Target.getTargets":
                    sb.claim_owner="other"
                return response
            with patch.object(sb,"_send_cdp",changed_owner):
                stale=await sb.manage_tabs("list")
                assert not stale["success"] and not stale.get("tabs")
            assert sb.active_tab_id==sb.claimed_tab_id==secondary and sb.claim_owner=="other"
            print("PASS claim change during inventory discards stale results")
            assert (await sb.claim_tab(current,owner="other"))["success"]
            async def fields(tab,expr):
                async with websockets.connect(f"ws://127.0.0.1:{port}/devtools/page/{tab}") as page:
                    reply=await send(page,"Runtime.evaluate",{"expression":expr,"returnByValue":True})
                    return reply["result"]["value"]
            for tab in (current,duplicate):
                assert await fields(tab,"""document.body.innerHTML='<input id="item"><button id="review">Review</button>';
                    window.hits=0;review.onclick=()=>hits++;item.focus();true""")
            await call("activateTarget",targetId=current)
            shot=await sb.take_screenshot()
            assert shot.get("screenshot_uri")
            observed=await sb.observe()
            assert observed["success"] and sb._planning_elements()
            assert await fields(duplicate,"document.body.insertAdjacentHTML('beforeend','<p>Other session</p>');true")
            from contextvars import copy_context
            earlier=copy_context()
            async with sb._lock:
                reads=[asyncio.create_task(op) for op in (sb.take_screenshot(),sb.extract_content(),
                    sb.observe(),sb.smart_inspect(),sb.extract_accessibility_tree())]
                await asyncio.sleep(0)
                assert all(not task.done() for task in reads)
                assert (await sb.claim_tab(duplicate,owner="other"))["success"]
                cached=bool(sb.latest_screenshot_uri or sb.indexed_elements or sb._planning_elements())
                await call("activateTarget",targetId=duplicate)
            stale=await asyncio.gather(*reads)
            print("Cached previous page",cached,"queued read successes",sum(bool(r.get("success")) for r in stale))
            assert not cached
            for reply in stale:
                assert not reply["success"] and not reply["retryable"] and reply.get("outcome")=="NOT_SENT"
                assert not reply.get("screenshot_uri") and "Other session" not in str(reply)
            assert not sb.latest_screenshot_uri and not sb.indexed_elements
            current_read=await sb.smart_inspect()
            assert current_read["success"] and "Other session" in current_read["markdown"]
            assert current_read.get("screenshot_uri")!=shot["screenshot_uri"]
            assert sb._planning_elements() and not earlier.run(sb._planning_elements)
            assert not earlier.run(sb._scan_token)
            assert (await sb.claim_tab(current,owner="other"))["success"]
            print("PASS queued page reads and cached previews stay with their original task")
            from app.services.action_ladder import browser_click_escalated
            await call("activateTarget",targetId=current)
            async def locate(target,screenshot):
                assert (await sb.claim_tab(duplicate,owner="other"))["success"]
                return 10,10
            with patch.object(sb,"click_coordinates",wraps=sb.click_coordinates) as dispatched:
                expired=await browser_click_escalated(sb,"#not-present",vision_locator=locate)
                assert not dispatched.await_count,"Vision coordinates sent to the replacement page"
                assert not expired["success"] and not expired["retryable"],expired
                assert sb.active_tab_id==duplicate
            await call("activateTarget",targetId=duplicate)
            assert (await sb.claim_tab(current,owner="other"))["success"]
            print("PASS a delayed vision result never dispatches coordinates to a replacement tab")
            assert await fields(current,"document.hidden")
            started=asyncio.get_running_loop().time()
            frame=await asyncio.wait_for(sb.take_screenshot(overlay_som=True),timeout=6)
            assert frame.get("screenshot_uri") or frame.get("next_tool")=="browser_observe"
            assert await fields(current,"document.hidden && !document.getElementById('__xod_som_overlay__')")
            assert await fields(duplicate,"!document.hidden")
            print("PASS real hidden screenshot completed without focus change in",
                  round(asyncio.get_running_loop().time()-started,2),"seconds")
            async def no_frame(ws,method,params=None,**kwargs):
                if method=="Page.captureScreenshot":
                    assert kwargs["timeout"]<=2
                    raise TimeoutError()
                return await send(ws,method,params,**kwargs)
            sb.latest_screenshot_uri=shot["screenshot_uri"]
            with patch.object(sb,"_send_cdp",no_frame):
                missed=await sb.take_screenshot(overlay_som=True)
                assert not missed["success"] and missed["next_tool"]=="browser_observe",missed
                assert not sb.latest_screenshot_uri
            assert await fields(current,"!document.getElementById('__xod_som_overlay__')")
            assert (await sb.observe())["success"]
            print("PASS timed out screenshot clears stale image and overlay and keeps DOM usable")
            async with sb._lock:
                pending=[asyncio.create_task(op) for op in (sb.type_text("#item","queued"),sb.click("#review"))]
                await asyncio.sleep(0)
                assert all(not task.done() for task in pending)
                assert (await sb.claim_tab(duplicate,owner="other"))["success"]
            results=await asyncio.gather(*pending)
            values=[await fields(tab,"[item.value,hits]") for tab in (current,duplicate)]
            assert values==[["",0],["",0]],values
            assert all(not r["success"] and not r["retryable"] and r["outcome"]=="NOT_SENT" for r in results)
            assert (await sb.claim_tab(current,owner="other"))["success"]
            print("PASS queued typing and clicking cannot move to an identical replacement page")
            for mode in ("switch back","reclaim"):
                async with sb._lock:
                    queued=asyncio.create_task(sb.type_text("#item","expired"))
                    await asyncio.sleep(0)
                    if mode=="switch back":
                        assert (await sb.claim_tab(duplicate,owner="other"))["success"]
                    else:
                        sb.release_tab_claim()
                    assert (await sb.claim_tab(current,owner="other"))["success"]
                assert (await queued)["outcome"]=="NOT_SENT"
                assert await fields(current,"item.value")==""
                print("PASS queued edit expires after",mode)
            async def after_release(ws,method,params=None,**kwargs):
                result=await send(ws,method,params,**kwargs)
                if method=="Input.dispatchMouseEvent" and params.get("type")=="mouseReleased":
                    sb.active_tab_id=sb.claimed_tab_id=duplicate
                    sb.current_title="Other work"
                return result
            with patch.object(sb,"_send_cdp",after_release):
                delivered=await sb.click("#review")
            assert not delivered["success"] and not delivered["retryable"] and delivered["outcome"]=="UNKNOWN",delivered
            assert sb.current_title=="Other work" and sb.active_tab_id==duplicate
            assert [await fields(tab,"hits") for tab in (current,duplicate)]==[1,0]
            assert (await sb.claim_tab(current,owner="other"))["success"]
            assert (await sb.type_text("#item","fresh"))["success"]
            assert [await fields(tab,"item.value") for tab in (current,duplicate)]==["fresh",""]
            print("PASS handoff after release preserves one click and a fresh action succeeds")
            devtools=sb._devtools
            async def replaced(endpoint,*args,**kwargs):
                payload=await devtools(endpoint,*args,**kwargs)
                if endpoint.endswith("/json"):
                    sb.active_tab_id=sb.claimed_tab_id=unrelated
                    sb.claim_owner="replacement"
                return payload
            with patch.object(sb,"_devtools",replaced):
                try:
                    await sb._get_active_tab_ws_url()
                except RuntimeError:
                    retargeted=False
                else:
                    retargeted=True
            print("Original lookup accepted a replacement task",retargeted)
            sb.active_tab_id=sb.claimed_tab_id=current
            sb.claim_owner="other"
            for when in ("Network.enable","Page.navigate"):
                sent=[]
                async def handoff(ws,method,params=None,**kwargs):
                    if method=="Page.navigate":
                        sent.append(method)
                    result=await send(ws,method,params,**kwargs)
                    if method==when:
                        sb.active_tab_id=sb.claimed_tab_id=unrelated
                        sb.claim_owner="replacement"
                        sb.current_title="Replacement task"
                    return result
                n=len(requests)
                with patch.object(sb,"_send_cdp",handoff):
                    result=await sb.navigate(url)
                assert not result["success"] and not result["retryable"] and result["outcome"]=="UNKNOWN",result
                assert sb.claimed_tab_id==sb.active_tab_id==unrelated and sb.current_title=="Replacement task"
                expected=int(when=="Page.navigate")
                await asyncio.sleep(.25)
                assert len(requests)-n==expected and len(sent)==expected,(when,sent,requests[n:])
                assert all(cookie==b"Cookie: fixture=isolated" for cookie in requests[n:])
                print("PASS owner change after",when,"preserved replacement and sent",expected,"requests")
                sb.active_tab_id=sb.claimed_tab_id=current
                sb.claim_owner="other"
            await call("closeTarget",targetId=current)
            for _ in range(50):
                if current not in await target_ids():
                    break
                await asyncio.sleep(.05)
            remaining=await target_ids()
            assert current not in remaining and {duplicate,unrelated}<=remaining
            n=len(requests)
            with patch.object(sb,"restart_browser",side_effect=AssertionError("Attempted restart after losing a claimed tab")):
                stopped=await sb.navigate(url)
            assert not stopped["success"] and not stopped["retryable"],stopped
            assert await target_ids()==remaining and len(requests)==n
            assert sb.active_tab_id==sb.claimed_tab_id==current and sb.claim_owner=="other"
            assert not retargeted
            print("PASS changed owner during lookup and closed mission tab never redirect to another session")
            sb.release_tab_claim()
            sb.active_tab_id=None
            reset=bs.background_chrome.set(None)
            try:
                with patch.object(sb,"restart_browser",side_effect=AssertionError("Restart on ambiguity")):
                    ambiguous=await sb.navigate(url)
                assert not ambiguous["success"] and not ambiguous["retryable"]
                assert await target_ids()==remaining and len(requests)==n
                print("PASS ambiguous unclaimed tabs are preserved without restarting")
            finally:
                bs.background_chrome.reset(reset)
    finally:
        server.close()
        # A speculative connection can wait indefinitely for the next request.
        # Close the disposable browser before waiting for client sockets to drain.
        sb.close()
        await asyncio.wait_for(server.wait_closed(),5)
        bs.background_chrome.reset(token)


if __name__=="__main__":
    with tempfile.TemporaryDirectory(prefix="xod-context-",ignore_cleanup_errors=True) as directory:
        asyncio.run(run(Path(directory)))
