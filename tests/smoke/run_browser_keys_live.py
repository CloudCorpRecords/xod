"""Real keyboard input against disposable local controls, never the user's browser."""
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
    failed=[]
    def check(name,ok,detail=""):
        print("PASS" if ok else "FAIL",name,detail if not ok else "",flush=True)
        if not ok:
            failed.append(name)

    async def js(code):
        return (await sb.evaluate_js(code))["result"]

    async def reset(handler=""):
        assert await js("""document.body.innerHTML='<form><input id="first"><input id="second"><button>Go</button></form>';
            window.events=[];window.submits=0;
            document.forms[0].onsubmit=e=>{e.preventDefault();submits++};
            document.onkeydown=e=>events.push([e.target.id,e.key,e.isTrusted]);
            first.focus();""" + handler + ";document.activeElement===first")

    token=bs.background_chrome.set("")
    try:
        await sb.ensure_browser_running()
        page=root/"keys.html"
        page.write_text("<!doctype html><title>Keys</title><body></body>")
        await sb.navigate(page.as_uri())
        for key,expected in [("Tab",["","","second",0]),("Space",[" ","","first",0]),
                             ("x",["x","","first",0]),("Enter",["","","first",1]),
                             ("ß",["ß","","first",0])]:
            await reset()
            try:
                result=await sb.press_key(key)
            except Exception as exc:
                check(key,False,type(exc).__name__)
                continue
            state=await js("[first.value,second.value,document.activeElement.id,submits]")
            check(key,result["success"] and state==expected and await js("events.length===1 && events[0][2]"),state)
        for name,handler in [
            ("redirect","first.onkeydown=()=>second.focus()"),
            ("replace","first.onkeydown=()=>{first.replaceWith(first.cloneNode());first.focus()}"),
            ("repurpose","first.onkeydown=()=>first.type='password'"),
            ("changed","first.onkeydown=()=>first.value='changed'"),
            ("cancel","first.onkeydown=e=>e.preventDefault()"),
        ]:
            await reset(handler)
            result=await sb.press_key("x")
            state=await js("[first.value,second.value,submits]")
            expected=["changed" if name=="changed" else "","",0]
            check(name,state==expected and (name=="cancel" or not result["success"]),state)
        for name,change in (("moved","second.focus()"),("replaced","first.replaceWith(first.cloneNode());first.focus()"),
                            ("edited","first.value='personal'"),("selection","first.setSelectionRange(0,0)")):
            await reset("first.value='draft';first.setSelectionRange(1,3)")
            await sb.observe()
            observed=sb._scan_token()
            assert observed
            await js(change)
            result=await sb.press_key("Enter",observed=observed)
            check("stale "+name,not result["success"] and await js("!events.length && !submits"))
        await reset()
        await sb.observe()
        result=await sb.press_key("Tab",observed=sb._scan_token())
        check("unchanged target",result["success"] and await js("document.activeElement===second"))
        await reset()
        result=await sb.press_key("Enter",gmail_query="survey")
        check("wrong search page",not result["success"] and await js("!events.length && !submits"))
        await reset("first.onkeydown=e=>{if(e.key==='Enter') e.preventDefault()}")
        result=await sb.press_key("Enter")
        check("cancelled Enter",result["success"] and await js("events.length===1 && !submits"))
        await reset("first.onkeydown=()=>second.focus()")
        result=await sb.press_key("Enter")
        check("redirected Enter",not result["success"] and await js("events.length===1 && !submits"))
        for key in ("", "NextThing", "Ctrl+Oops"):
            await reset()
            result=await sb.press_key(key)
            check("invalid "+repr(key),not result["success"] and await js("!events.length && !submits"))
    finally:
        sb.close()
        bs.background_chrome.reset(token)
    if failed:
        raise SystemExit("Failed: "+", ".join(failed))


if __name__=="__main__":
    with tempfile.TemporaryDirectory(prefix="xod-keys-",ignore_cleanup_errors=True) as directory:
        asyncio.run(run(Path(directory)))
