"""Form submission races against disposable local controls, never the user's browser."""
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
    requests=[]
    failures=[]

    async def serve(reader,writer):
        try:
            header=await reader.readuntil(b"\r\n\r\n")
            method,path,_=header.splitlines()[0].split()
            if path.startswith((b"/expected",b"/changed")):
                requests.append((method.decode(),path.decode()))
            writer.write(b"HTTP/1.1 200 OK\r\nContent-Type: text/html\r\nConnection: close\r\n\r\n<body>Fixture</body>")
            await writer.drain()
        except (OSError,asyncio.IncompleteReadError):
            pass
        finally:
            writer.close()

    server=await asyncio.start_server(serve,"127.0.0.1",0)
    token=bs.background_chrome.set("")
    try:
        await sb.ensure_browser_running()
        await sb.navigate(f"http://127.0.0.1:{server.sockets[0].getsockname()[1]}/start")
        for device in ("click","Enter","Space","implicit","no-button"):
            modes=["action","normal","method","planning","cancel"]
            if device!="no-button":
                modes.append("override")
            if device in ("click","implicit"):
                modes.extend(["named","encoding","form-target"])
            for mode in modes:
                requests.clear()
                focus="query" if device in ("implicit","no-button") else "go"
                setup="""document.body.innerHTML=`<iframe name="sink" hidden></iframe>
                    <form id="lookup" action="/expected" method="post" target="sink">
                    <input name="q" id="query" value="atlas"></form>
                    <button id="go" form="lookup">Lookup</button>`;
                    window.submits=0;
                    document.onsubmit=e=>{
                        if (!e.isTrusted) return;
                        submits++;
                        if (MODE==='action') {e.target.action='/changed';e.stopPropagation()}
                        if (MODE==='method') e.target.method='get';
                        if (MODE==='override') e.submitter.formAction='/changed';
                        if (MODE==='cancel') e.preventDefault();
                        if (MODE==='named') e.target.setAttribute('action','/changed');
                        if (MODE==='encoding') e.target.enctype='text/plain';
                        if (MODE==='form-target') e.target.target='sink2';
                    };
                    if (MODE_DEVICE==='no-button') go.remove();
                    if (MODE==='form-target') document.body.insertAdjacentHTML('beforeend','<iframe name="sink2" hidden></iframe>');
                    if (MODE==='named') lookup.insertAdjacentHTML('beforeend','<input name="action" type="hidden">');
                    FOCUS.focus();document.activeElement===FOCUS"""
                setup=setup.replace("MODE_DEVICE",repr(device)).replace("MODE",repr(mode)).replace("FOCUS",focus)
                assert (await sb.evaluate_js(setup))["result"]
                scan=await sb.observe()
                if mode=="planning":
                    await sb.evaluate_js("lookup.method='get';true")
                if device=="click":
                    index=next(e["index"] for e in scan["elements"] if e["tag"]=="button")
                    result=await sb.interact_by_index(index)
                else:
                    key="Space" if device=="Space" else "Enter"
                    result=await sb.press_key(key,observed=sb._scan_token())
                await asyncio.sleep(.25)
                count=(await sb.evaluate_js("submits"))["result"]
                if mode=="normal":
                    ok=count==1 and result["success"] and requests==[("POST","/expected")]
                elif mode=="cancel":
                    ok=count==1 and not requests
                else:
                    ok=count==int(mode!="planning") and not result["success"] and not requests
                print("PASS" if ok else "FAIL",device,mode,count,result["success"],requests,flush=True)
                if not ok:
                    failures.append((device,mode))
        assert not failures, failures
    finally:
        sb.close()
        bs.background_chrome.reset(token)
        server.close()
        await server.wait_closed()


if __name__=="__main__":
    with tempfile.TemporaryDirectory(prefix="xod-forms-",ignore_cleanup_errors=True) as directory:
        asyncio.run(run(Path(directory)))
