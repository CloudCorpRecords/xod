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
        await reset()
        await js("""document.body.insertAdjacentHTML('beforeend','<a href="#expected" id="jump">Open</a>');
            jump.onkeydown=()=>jump.href='#wrong';jump.focus();true""")
        result=await sb.press_key("Enter")
        check("redirected link enter",not result["success"] and await js("!location.hash"))
        for route in ("selector","index","key"):
            for name,handler in [
                ("plain",""),
                ("cancel","first.onkeydown=e=>e.preventDefault()"),
                ("redirect","first.onkeydown=()=>second.focus()"),
                ("late redirect","first.onkeypress=()=>second.focus()"),
                ("late route","first.onkeypress=()=>document.querySelector('button').formAction='#other'"),
                ("replace action","first.onkeydown=()=>document.forms[0].action='#other'"),
                ("replace submitter","first.onkeydown=()=>document.querySelector('button').formAction='#other'"),
            ]:
                await reset(handler)
                if route=="selector":
                    result=await sb.type_text("#first","query",press_enter=True)
                elif route=="index":
                    observed=await sb.observe()
                    idx=next(e["index"] for e in observed["elements"] if e.get("tag","").lower()=="input")
                    result=await sb.interact_by_index(index=idx,action="type",text="query",press_enter=True)
                else:
                    await js("first.value='query'")
                    result=await sb.press_key("Enter")
                state=await js("[first.value,second.value,submits,events.filter(e=>e[1]==='Enter')]")
                check(route+" enter "+name,state==["query","",int(name=="plain"),[["first","Enter",True]]]
                      and (result["success"] if name in ("plain","cancel") else
                           not result["success"] and result.get("retryable") is False),[state,result.get("success")])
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
        await reset()
        await js("second.focus()")
        result=await sb.press_key("Shift+Tab")
        check("backward focus",result["success"] and await js("document.activeElement===first && !submits"))
        for key,start,end,expected in [
            ("Control + A",3,3,["one two",0,7]),
            ("Shift+ArrowLeft",4,4,["one two",3,4]),
            ("Ctrl+Shift+ArrowRight",4,4,["one two",4,7]),
            ("Shift+Home",4,4,["one two",0,4]),
            ("Ctrl+Backspace",7,7,["one ",4,4]),
            ("Ctrl+Delete",4,4,["one ",4,4]),
            ("Ctrl+Backspace",1,6,["oo",1,1]),
        ]:
            await reset(f"first.value='one two';first.setSelectionRange({start},{end})")
            await sb.observe()
            result=await sb.press_key(key,observed=sb._scan_token())
            state=await js("[first.value,first.selectionStart,first.selectionEnd]")
            check(key,result["success"] and state==expected and await js("events.length===1 && !submits"),state)
        for name,handler in [
            ("cancel","first.onkeydown=e=>e.preventDefault()"),
            ("redirect","first.onkeydown=()=>second.focus()"),
            ("stopped redirect","first.onkeydown=e=>{second.focus();e.stopPropagation()}"),
            ("password","first.type='password'"),
            ("otp","first.autocomplete='one-time-code'"),
            ("readonly","first.readOnly=true"),
            ("boundary","first.setSelectionRange(0,0)"),
            ("late undo","first.oninput=()=>setTimeout(()=>first.value='one two',50)"),
        ]:
            await reset("first.value='one two';second.value='private';"+handler)
            result=await sb.press_key("Ctrl+Backspace")
            check("unverified "+name,not result["success"] and not result.get("retryable")
                  and await js("first.value==='one two' && second.value==='private' && !submits"))
        for key in ("", "NextThing", "Ctrl+Oops","Ctrl+Enter","Shift+Enter","Ctrl+V","Ctrl+Tab","Ctrl+Ctrl+A"):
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
