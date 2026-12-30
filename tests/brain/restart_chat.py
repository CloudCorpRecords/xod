"""One disposable backend process per turn for the Windows restart comparison."""
import asyncio
import json
import os
from pathlib import Path
import sys
from unittest.mock import patch

import httpx

data=json.load(sys.stdin)
assert os.environ.get("XOD_TEST_RESTART")=="1"
assert data["root"]==os.environ["XOD_DATA_DIR"]
sys.path.insert(0,os.environ.get("XOD_BENCH_BACKEND",str(Path(__file__).resolve().parents[2])))
from app import paths
paths.DEV_ENV_PATH=Path(data["root"])/"absent.env"
from app import main
from app.config import settings
from app.services import browser_choice, browser_sandbox, desktop_task, run_mode, storage


async def run():
    storage.init_db()
    run_mode.desktop_state(True)
    settings.llm_provider="fireworks"
    settings.llm_model, settings.fireworks_api_key=data["model"],data["key"]
    settings.llm_base_url="https://api.fireworks.ai/inference/v1"
    settings.fixed_inference=True
    sb=browser_sandbox.browser_sandbox_service
    assert not sb.latest_mission and not getattr(sb,"_account_pauses",{})
    assert not getattr(sb,"_lookup_pauses",{})
    selected=[]
    lookups=[]
    if data.get("late"):
        from inbox_workflow import late_takeover
        sb.interact_by_index=late_takeover(sb,data["late"],selected,data["ports"])
    if data.get("popup_test"):
        assert not sb._popup_pauses
        receipt=browser_sandbox._lookup_receipt
        def capture(*args):
            value=receipt(*args)
            if value:
                lookups.append(value)
            return value
        browser_sandbox._lookup_receipt=capture
        tabs=sb._tabs_block
        async def select_child(*args,**kwargs):
            view=await tabs(*args,**kwargs)
            if data.get("select_url") and sb.current_url==data["select_url"] and not selected:
                import websockets
                child=sb.active_tab_id
                async with websockets.connect(f"ws://127.0.0.1:{sb.active_port()}/devtools/page/{child}") as conn:
                    await sb._send_cdp(conn,"Page.bringToFront")
                    state=await sb._send_cdp(conn,"Runtime.evaluate",{
                        "expression":"document.visibilityState","returnByValue":True})
                    assert state["result"]["value"]=="visible"
                    selected.append(child)
            return view
        sb._tabs_block=select_child
    if data.get("profiles"):
        identify = sb.identify_chrome
        async def fixture(port):
            assert str(port) in data["profiles"]
            info=await identify(port)
            assert info["kind"]==("xod_sandbox" if data.get("popup_test") or data.get("lookup_test") or data.get("warning_test") else "other_agent_chrome") and info["is_headless"] and info["pid"]==data["profiles"][str(port)]
            return dict(info,kind="user_chrome")
        sb.identify_chrome=fixture
    from app.services.llm import BrowserPlanExpired, llm_service
    interruptions=[]
    if data.get("interrupt"):
        normal=llm_service.chat_completion
        async def lose_report(**kwargs):
            if kwargs.get("task")=="browser_step" and any(
                    str(m.get("content")).startswith("Verified browser result. New receipt identifiers:")
                    for m in kwargs["messages"]):
                interruptions.append(True)
                raise BrowserPlanExpired("interrupted after verified save")
            return await normal(**kwargs)
        llm_service.chat_completion=lose_report
    for port in data["ports"]:
        info=await sb.identify_chrome(port)
        assert info["kind"]=="user_chrome" and (data.get("profiles") or info["profile_mode"]=="guest")
    from time import perf_counter
    cdp_calls,model_calls=[],[]
    timings={"cdp": [], "model": [], "fireworks_headers": []}
    cdp_sites={}
    send_cdp=sb._send_cdp
    complete=llm_service.chat_completion
    async def track_cdp(*args,**kwargs):
        cdp_calls.append(1)
        start=perf_counter()
        try:
            return await send_cdp(*args,**kwargs)
        finally:
            elapsed=perf_counter()-start
            timings["cdp"].append(elapsed)
            # Aggregate call sites only. Expressions and arguments can contain page data.
            caller=sys._getframe(1)
            method=args[1] if len(args)>1 else kwargs.get("method","?")
            site=f"{method}@{caller.f_code.co_name}:{caller.f_lineno}"
            cdp_sites.setdefault(site,[]).append(elapsed)
            del caller
    async def track_model(*args,**kwargs):
        model_calls.append(1)
        start=perf_counter()
        try:
            return await complete(*args,**kwargs)
        finally:
            timings["model"].append(perf_counter()-start)
    models=[]
    send=httpx.AsyncClient.send
    async def observe(client, request, **kwargs):
        if request.url.host=="api.fireworks.ai" and request.method=="POST":
            models.append(json.loads(request.content).get("model"))
            start=perf_counter()
            try:
                return await send(client,request,**kwargs)
            finally:
                timings["fireworks_headers"].append(perf_counter()-start)
        return await send(client,request,**kwargs)
    httpx.AsyncClient.send=observe
    if data.get("age_mail"):
        from app.services import mail_results
        actual=mail_results.pending
        def aged(*args,**kwargs):
            info=actual(*args,**kwargs)
            info["time"]-=601
            return info
        mail_results.pending=aged
    if data.get("crash_save"):
        # Only this disposable subprocess exits. The fixture server and
        # browser profiles stay alive to count the actual saves.
        assert data["profiles"] and data["root"]==os.environ["XOD_DATA_DIR"]
        def crash():
            print(json.dumps(dict(worker=os.getpid(),chrome=sb.attached_identity["pid"],
                cdp_calls=len(cdp_calls),model_calls=len(model_calls),models=models)),flush=True)
            os._exit(72)
        if data["crash_save"]=="site_crash_before":
            start=browser_choice.SaveResultWatch.check
            async def before(self,**kwargs):
                result=await start(self,**kwargs)
                if kwargs.get("start") and result:
                    crash()
                return result
            browser_choice.SaveResultWatch.check=before
        else:
            read_receipt=sb._new_receipt
            async def after(*args,**kwargs):
                result=await read_receipt(*args,**kwargs)
                if result and result[0]!="rejected":
                    crash()
                return result
            sb._new_receipt=after
    with patch.object(sb,"_send_cdp",track_cdp), patch.object(llm_service,"chat_completion",track_model), patch.object(
            browser_choice,"ports",return_value=data["ports"]), patch.object(
            desktop_task,"run",side_effect=AssertionError("desktop access")):
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=main.app),base_url="http://127.0.0.1") as client:
            response=await client.post("/api/chat",json=data["request"])
            response.raise_for_status()
    print(json.dumps(dict(worker=os.getpid(),models=models,cdp_calls=len(cdp_calls),model_calls=len(model_calls),chrome=(sb.attached_identity or {}).get("pid"),
                          durations=dict({k:round(sum(v),3) for k,v in timings.items()},
                              slow_cdp={site:[len(samples),round(sum(samples),3),round(max(samples),3)]
                                        for site,samples in cdp_sites.items() if sum(samples)>=.05}),
                          selected=selected[0] if selected else None,lookups=lookups,
                          lookup_evidence=[step.get("lookup_receipt") for step in (sb.latest_mission or {}).get("steps",[])
                                           if step.get("framed_lookup") or step.get("inline_lookup")],
                          interruptions=len(interruptions),events=response.text)),flush=True)
    if sb.browser_mode=="sandbox":
        sb.close()


asyncio.run(run())
