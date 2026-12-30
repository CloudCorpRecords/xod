"""Verify delayed click receipts against real Chrome with a disposable profile."""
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
    async def js(code):
        return (await sb.evaluate_js(code))["result"]

    token=bs.background_chrome.set("")
    failed=[]
    try:
        await sb.ensure_browser_running()
        from app.services import browser_run as runner
        assert Path(runner.__file__).resolve().parents[2]==BACKEND
        page=root/"receipts.html"
        page.write_text("""<!doctype html><title>Sign up</title>
            <button id="register">Register</button><output></output>
            <script>
            window.count=0;
            register.onclick=e=>{
                if(e.isTrusted)count++;
                setTimeout(()=>document.querySelector('output').textContent='Registration recorded',3400);
            };
            </script>""")
        for name,setup,expected,status in [
            ("delayed receipt","",1,"completed"),
            ("already recorded","document.querySelector('output').textContent='Registration recorded'",0,"incomplete"),
            ("missing control","register.remove()",0,"incomplete"),
            ("no confirmation","register.onclick=()=>count++",1,"incomplete"),
            ("hidden old receipt","document.body.insertAdjacentHTML('beforeend','<p hidden>Registration recorded</p>')",1,"completed"),
        ]:
            await sb.navigate(page.as_uri()+"?"+name.replace(" ","-"))
            await js(setup+";true")
            step={"action":"click","target":"#register","expect":{"text_contains":"Registration recorded"}}
            result=await runner.run_browser_steps(sb,[step],owner="receipt-test")
            count=await js("count")
            attempts=result["steps"][0]["attempts"]
            ok=count==expected and result["status"]==status
            print("PASS" if ok else "FAIL",name,"trusted clicks",count,result["status"],
                  [a["strategy"] for a in attempts],flush=True)
            if not ok:
                failed.append(name)
    finally:
        sb.close()
        bs.background_chrome.reset(token)
    if failed:
        raise SystemExit("Failed: "+", ".join(failed))


if __name__=="__main__":
    with tempfile.TemporaryDirectory(prefix="xod-receipts-",ignore_cleanup_errors=True) as directory:
        asyncio.run(run(Path(directory)))
