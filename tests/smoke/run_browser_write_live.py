"""Optimistic JavaScript saves against disposable local controls, never the user's browser."""
import asyncio
import json
from unittest.mock import patch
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
    requests=[]
    attempts={}
    polls=[]
    finished=set()
    failures=[]

    from app.services.llm import llm_service
    replied=set()
    prior_started=asyncio.Event()
    release_prior=asyncio.Event()

    async def serve(reader,writer):
        try:
            header=await reader.readuntil(b"\r\n\r\n")
            method,path,_=header.splitlines()[0].split()
            key=path.decode()[1:]
            status="200 OK"
            if key=="reuse-primer":
                writer.write(b"HTTP/1.1 200 OK\r\nConnection: keep-alive\r\nContent-Length: 0\r\n\r\n")
                await writer.drain()
                await serve(reader,writer)
                return
            if key.startswith("jobs/"):
                job=key.split("/",1)[1]
                polls.append(job)
                state="running"
                if polls.count(job)>1:
                    if "fast" not in job:
                        await asyncio.sleep(3)
                    state="failed" if job.endswith("failed") else "succeeded"
                    finished.add(job)
                body=json.dumps({"status":state}).encode()
                writer.write(b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nConnection: close\r\n\r\n"+body)
                await writer.drain()
                return
            if method in (b"POST",b"PATCH",b"PUT"):
                requests.append(key)
                attempt=next((line.split(b":",1)[1].strip().decode() for line in header.splitlines()
                              if line.lower().startswith(b"x-test-attempt:")),"-")
                attempts.setdefault(key,[]).append(attempt)
                length=next((int(line.split(b":",1)[1]) for line in header.splitlines()
                             if line.lower().startswith(b"content-length:")),0)
                await reader.readexactly(length)
                if key=="prior-error":
                    prior_started.set()
                    await asyncio.wait_for(release_prior.wait(),25)
                if key=="overlap-success":
                    release_prior.set()
                if key=="pending":
                    await asyncio.sleep(30)
                if key.startswith("slow"):
                    await asyncio.sleep(4)
                if key=="repeat-retry" and requests.count(key)==1:
                    return
                if key.endswith("drop"):
                    return
                if key=="repeat-http" and requests.count(key)==1:
                    status="503 Service Unavailable"
                if key.endswith("error"):
                    status="503 Service Unavailable"
                if key.endswith("invalid"):
                    status="422 Unprocessable Content"
                if key=="queued-noheader":
                    status="202 Accepted"
                elif key.startswith("queued-"):
                    status="202 Accepted\r\nLocation: /jobs/"+key
                replied.add(key)
            writer.write(f"HTTP/1.1 {status}\r\nContent-Type: text/html\r\nConnection: close\r\n\r\n<body>Project</body>".encode())
            await writer.drain()
        except (OSError,asyncio.IncompleteReadError):
            pass
        finally:
            writer.close()
    server=await asyncio.start_server(serve,"127.0.0.1",0)
    token=bs.background_chrome.set("")
    try:
        await sb.ensure_browser_running()
        base=f"http://127.0.0.1:{server.sockets[0].getsockname()[1]}"
        cases=[("fast-error","POST"),("slow-invalid","PATCH"),("fast-drop","PUT"),
                            ("slow-success","POST"),("fast-success","PATCH"),
                            ("slow-rollback","POST"),("slow-xhr-error","POST"),
                            ("slow-receipt-error","PUT"),("overlap-success","POST"),
                            ("pending","POST")]
        if "--queued" in sys.argv:
            cases=[("queued-failed","POST"),("queued-success","PATCH"),("queued-receipt","PUT"),
                   ("queued-unrelated","POST"),("queued-fast-success","POST"),("queued-noheader","POST")]
        if "--repeat" in sys.argv:
            cases=[("repeat-receipt","POST"),("repeat-retry","PUT"),("repeat-http","POST"),("repeat-delay","PATCH"),
                   ("repeat-distinct-success","POST"),("repeat-xhr","POST"),("reused-drop","PUT")]
        if "--timeouts" in sys.argv:
            cases=[("timeout-"+name,"POST") for name in ("first","retry","reload","success","twice","after")]
        if "--changes" in sys.argv:
            cases=[("change-"+name,"POST") for name in ("field","reload","record","destination","frame","timeout-record","timeout-destination","success")]
        for mode,method in cases:
            await sb.navigate(base+"/start?"+mode)
            setup="""document.body.innerHTML='<h1>Project</h1><input value="Harbor"><button id="store">Save draft</button><output id="note"></output>';
                window.saveClicks=0;
                store.onclick=e=>{
                    if(!e.isTrusted)return;
                    window.saveClicks++;
                    note.innerText='MODE'.includes('receipt')?'Receipt: AB1234':'Draft saved';
                    if ('MODE'==='queued-noheader') note.innerText='Processing';
                    if ('MODE'==='reused-drop') {
                        fetch('/reuse-primer').then(()=>fetch('/MODE',{method:'METHOD',body:'unit',
                            headers:{'X-Test-Attempt':'once'}})).catch(()=>{});
                        return;
                    }
                    if ('MODE'.startsWith('repeat-')) {
                        let attempt=0;
                        const send=body=>fetch('/MODE',{method:'METHOD',body,
                            headers:{'X-Test-Attempt':String(++attempt)}}).then(r=>r.text());
                        const ready='MODE'==='repeat-retry'?fetch('/reuse-primer'):Promise.resolve();
                        ready.then(()=>send('unit')).catch(()=>{}).then(async()=>{
                            if ('MODE'==='repeat-delay') await new Promise(resolve=>setTimeout(resolve,250));
                            if ('MODE'==='repeat-xhr') {
                                const xhr=new XMLHttpRequest();
                                xhr.open('METHOD','/MODE');
                                xhr.setRequestHeader('X-Test-Attempt','2');
                                xhr.send('unit');
                            } else await send('MODE'.includes('distinct')?'next':'unit');
                        });
                        return;
                    }
                    if ('MODE'.includes('xhr')) {
                        const request=new XMLHttpRequest();
                        request.open('METHOD','/MODE');
                        request.send('test');
                    } else {
                        const headers='MODE'==='fast-drop'?{'X-Test-Attempt':crypto.randomUUID()}:{};
                        fetch('/MODE',{method:'METHOD',body:'test',headers}).then(async response=>{
                            if ('MODE'.startsWith('queued-') && 'MODE'!=='queued-receipt' && response.headers.has('Location')) {
                                const poll='MODE'==='queued-unrelated'?'/jobs/other':response.headers.get('Location');
                                await fetch(poll);
                                await fetch(poll);
                            }
                            if ('MODE'.includes('rollback')) note.innerText='Save failed';
                        }).catch(()=>{});
                    }
                };true"""
            if mode.startswith("change-"):
                setup+=""";
                    document.body.insertAdjacentHTML('beforeend','<form id="draft"><input type="hidden" name="record" value="one"></form><iframe></iframe>');
                    store.setAttribute('form','draft');
                    draft.onsubmit=e=>e.preventDefault();
                    document.querySelector('iframe').contentDocument.body.innerHTML='<input value="Original">';
                    true"""
            assert (await sb.evaluate_js(setup.replace("MODE",mode).replace("METHOD",method)))["result"]
            if mode=="overlap-success":
                await sb.evaluate_js("fetch('/prior-error',{method:'POST'});true")
                await asyncio.wait_for(prior_started.wait(),3)
            plans=iter([True])
            calls=[]
            async def choose(**kwargs):
                from app.services.llm import BrowserPlanExpired
                calls.append(kwargs["max_tokens"])
                if mode.startswith("change-") and len(calls)==1:
                    changes={
                        "change-field":"document.querySelector('input').value='Edited'",
                        "change-record":"draft.elements.record.value='two'",
                        "change-destination":"store.formAction='/another-project'",
                        "change-frame":"document.querySelector('iframe').contentDocument.querySelector('input').value='Edited'",
                        "change-success":"document.title='New notification'",
                    }
                    change=mode.replace("change-timeout-","change-")
                    if change in changes:
                        assert (await sb.evaluate_js(changes[change]+";true"))["result"]
                    if mode.startswith("change-timeout-"):
                        raise BrowserPlanExpired()
                if mode.startswith("timeout-") or mode=="change-reload":
                    if mode in ("timeout-reload","change-reload") and len(calls)==1:
                        await sb.evaluate_js("setTimeout(()=>location.reload(),0);true")
                        await asyncio.sleep(.6)
                        assert (await sb.evaluate_js(setup.replace("MODE",mode).replace("METHOD",method)))["result"]
                    if ((mode=="timeout-first" and len(calls)==1)
                            or (mode=="timeout-retry" and len(calls)==2)):
                        assert (await sb.evaluate_js("document.querySelector('input').value='Edited'"))["result"]=="Edited"
                    if (len(calls)==1 and mode not in ("timeout-after","change-reload")) or mode=="timeout-twice" or (
                            mode=="timeout-after" and len(calls)==2):
                        raise BrowserPlanExpired()
                if next(plans,None):
                    action={"action":"click","index":next(e["index"] for e in sb.indexed_elements if e["tag"]=="button")}
                else:
                    action={"action":"finish","answer":"Draft saved"}
                return {"content":json.dumps(action)}

            with patch.object(llm_service,"chat_completion",choose):
                goal="Save my draft and report the receipt number." if "receipt" in mode else "Save my draft."
                result=await sb.run_browser_mission(goal,start_url="current",max_steps=4)
            evidence=any(s.get("save_verified") or s.get("new_receipt") for s in result["steps"])
            clicks=(await sb.evaluate_js("window.saveClicks"))["result"]
            repeat=mode.startswith("repeat-")
            expected=["1","1","2"] if mode=="repeat-retry" else ["1","2"]
            ok=requests.count(mode)==(len(expected) if repeat else 1) and clicks==1
            if mode=="fast-drop":
                # Chrome can retry a PUT on a stale pooled socket. Distinguish
                # one JS fetch replayed by Chrome from two app-level sends.
                ids=attempts.get(mode,[])
                print("Transport requests",mode,len(ids),flush=True)
                ok=(clicks==1 and len(ids) in (1,2) and len(set(ids))==1 and ids[0]!="-"
                    and "connection failed" in result["final_answer"]
                    and (len(ids)==1 or "more than once" in result["final_answer"]))
            if mode=="reused-drop":
                print("Attempts",mode,attempts.get(mode),flush=True)
                ok=clicks==1 and attempts.get(mode)==["once","once"] and "duplicate" in result["final_answer"]
            if repeat:
                print("Attempts",mode,attempts.get(mode),flush=True)
                ok=ok and attempts.get(mode)==expected
            if repeat and not mode.endswith("success"):
                ok=ok and "duplicate" in result["final_answer"].lower()
            if mode.endswith("success"):
                ok=ok and result["status"]=="completed" and evidence and mode in replied
            else:
                ok=ok and result["status"]=="needs_input" and not evidence
            if mode.startswith("change-") and mode!="change-success":
                ok=(not requests.count(mode) and not clicks and not evidence and result.get("form_changed")
                    and len(calls)==1 and result["status"]=="incomplete")
            if mode.startswith("timeout-"):
                print("Planner",mode,calls,flush=True)
                if mode in ("timeout-first","timeout-retry","timeout-reload"):
                    ok=(not requests.count(mode) and not clicks and not evidence and result.get("form_changed")
                        and len(calls)==(2 if mode=="timeout-retry" else 1))
                    if mode!="timeout-reload":
                        ok=ok and (await sb.evaluate_js("document.querySelector('input').value"))["result"]=="Edited"
                elif mode=="timeout-twice":
                    ok=not clicks and not requests.count(mode) and len(calls)==2 and result["status"]=="needs_input"
                elif mode=="timeout-after":
                    ok=(clicks==1 and requests.count(mode)==1 and evidence and len(calls)==2
                        and "confirmed the save" in result["final_answer"])
                else:
                    ok=ok and result.get("expired_plans")==1 and 0 < calls[1] < calls[0]
            if mode.startswith("queued-"):
                job="other" if mode=="queued-unrelated" else mode
                ok=ok and polls.count(job)==(0 if mode in ("queued-receipt","queued-noheader") else 2)
                if "success" in mode or mode.endswith("failed"):
                    ok=ok and mode in finished
                if mode in ("queued-receipt","queued-unrelated","queued-noheader"):
                    ok=ok and "accepted" in result["final_answer"].lower()
            if mode.endswith(("error","invalid")):
                ok=ok and ("HTTP 422" if mode.endswith("invalid") else "HTTP 503") in result["final_answer"]
            if mode=="pending":
                ok=ok and mode not in replied and "unconfirmed network result" in result["final_answer"]
            if mode=="overlap-success":
                ok=ok and "prior-error" in replied
            if "receipt" in mode:
                ok=ok and "AB1234" not in result["final_answer"]
            print("PASS" if ok else "FAIL",mode,requests.count(mode),f"clicks={clicks}",mode in replied,result["status"],evidence,result["final_answer"][:135],flush=True)
            if not ok:
                failures.append(mode)
        assert not failures,failures
    finally:
        sb.close()
        bs.background_chrome.reset(token)
        server.close()
        await server.wait_closed()


if __name__=="__main__":
    with tempfile.TemporaryDirectory(prefix="xod-writes-",ignore_cleanup_errors=True) as directory:
        asyncio.run(run(Path(directory)))
