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
            if method in (b"POST",b"PATCH",b"PUT"):
                requests.append(key)
                if key=="prior-error":
                    prior_started.set()
                    await asyncio.wait_for(release_prior.wait(),25)
                if key=="overlap-success":
                    release_prior.set()
                if key=="pending":
                    await asyncio.sleep(30)
                if key.startswith("slow"):
                    await asyncio.sleep(4)
                if key.endswith("drop"):
                    return
                if key.endswith("error"):
                    status="503 Service Unavailable"
                if key.endswith("invalid"):
                    status="422 Unprocessable Content"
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
        for mode,method in [("fast-error","POST"),("slow-invalid","PATCH"),("fast-drop","PUT"),
                            ("slow-success","POST"),("fast-success","PATCH"),
                            ("slow-rollback","POST"),("slow-xhr-error","POST"),
                            ("slow-receipt-error","PUT"),("overlap-success","POST"),
                            ("pending","POST")]:
            await sb.navigate(base+"/start?"+mode)
            setup="""document.body.innerHTML='<h1>Project</h1><input value="Harbor"><button id="store">Save draft</button><output id="note"></output>';
                store.onclick=e=>{
                    if(!e.isTrusted)return;
                    note.innerText='MODE'.includes('receipt')?'Receipt: AB1234':'Draft saved';
                    if ('MODE'.includes('xhr')) {
                        const request=new XMLHttpRequest();
                        request.open('METHOD','/MODE');
                        request.send('test');
                    } else {
                        fetch('/MODE',{method:'METHOD',body:'test'}).then(()=>{
                            if ('MODE'.includes('rollback')) note.innerText='Save failed';
                        }).catch(()=>{});
                    }
                };true"""
            assert (await sb.evaluate_js(setup.replace("MODE",mode).replace("METHOD",method)))["result"]
            if mode=="overlap-success":
                await sb.evaluate_js("fetch('/prior-error',{method:'POST'});true")
                await asyncio.wait_for(prior_started.wait(),3)
            plans=iter([True])
            async def choose(**kwargs):
                if next(plans,None):
                    action={"action":"click","index":next(e["index"] for e in sb.indexed_elements if e["tag"]=="button")}
                else:
                    action={"action":"finish","answer":"Draft saved"}
                return {"content":json.dumps(action)}

            with patch.object(llm_service,"chat_completion",choose):
                goal="Save my draft and report the receipt number." if "receipt" in mode else "Save my draft."
                result=await sb.run_browser_mission(goal,start_url="current",max_steps=4)
            evidence=any(s.get("save_verified") or s.get("new_receipt") for s in result["steps"])
            ok=requests.count(mode)==1
            if mode.endswith("success"):
                ok=ok and result["status"]=="completed" and evidence and mode in replied
            else:
                ok=ok and result["status"]=="needs_input" and not evidence
            if mode=="pending":
                ok=ok and mode not in replied and "unconfirmed network result" in result["final_answer"]
            if mode=="overlap-success":
                ok=ok and "prior-error" in replied
            if "receipt" in mode:
                ok=ok and "AB1234" not in result["final_answer"]
            print("PASS" if ok else "FAIL",mode,requests.count(mode),mode in replied,result["status"],evidence,result["final_answer"][:135],flush=True)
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
