"""Takeover text input against disposable local controls, never the user's browser."""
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
        for name,setup,enter,expected,ok in [
            ("insert","",False,["sample42","",0],True),
            ("enter","",True,["sample42","",1],True),
            ("selection","first.value='a12b';first.setSelectionRange(1,3)",False,["asample42b","",0],True),
            ("password","first.type='password'",False,["sample42","",0],True),
            ("redirect","first.oninput=()=>second.focus()",True,["sample42","",0],False),
            ("readonly","first.readOnly=true",True,["","",0],False),
            ("maxlength","first.maxLength=4",True,["","",0],False),
            ("cancel","first.onbeforeinput=e=>e.preventDefault()",True,["","",0],False),
            ("undo","first.oninput=()=>setTimeout(()=>first.value='',60)",True,["","",0],False),
            ("changed route","first.oninput=()=>document.querySelector('button').formAction='#other'",True,["sample42","",0],False),
            ("replaced","first.oninput=()=>{first.replaceWith(first.cloneNode());first.focus()}",True,["sample42","",0],False),
        ]:
            await reset(setup)
            sb.action_history.clear()
            result=await sb.type_direct("sample42",press_enter=enter)
            state=await js("[first.value,second.value,submits]")
            check(name,state==expected and result.get("success")==ok and (ok or result.get("retryable") is False),state)
            check(name+" private","sample42" not in str(result) and "sample42" not in str(sb.action_history))
        await reset()
        await js("first.blur()")
        result=await sb.type_direct("sample42",True)
        check("unfocused",not result["success"] and await js("!events.length && !submits"))
        await reset()
        result=await sb.type_direct("café 🌳")
        check("unicode",result["success"] and await js("first.value==='café 🌳'"))
        await reset("first.type='password'")
        result=await sb.type_direct("manual42",True)
        check("manual password enter",result["success"] and not result.get("screenshot_uri")
              and await js("first.value==='manual42' && submits===1"))
        await reset("first.onbeforeinput=()=>second.focus()")
        result=await sb.type_direct("manual42",True)
        check("beforeinput redirected",not result["success"] and await js("!first.value && !second.value && !submits"))
        await reset()
        await js("""document.body.innerHTML='<div id="editor" contenteditable>before</div>';
            editor.focus();getSelection().selectAllChildren(editor);true""")
        result=await sb.type_direct("sample42")
        check("rich selection",result["success"] and await js("editor.textContent==='sample42'"))

        async def send(frame):
            return await sb.type_direct("entry47",True,preview_token=frame["preview_token"])
        for name,setup,change in [
            ("focus moved","","second.focus()"),
            ("same node replaced","","first.replaceWith(first.cloneNode());first.focus()"),
            ("selection moved","first.value='abc'","first.setSelectionRange(0,1)"),
            ("submit changed","","document.querySelector('button').formAction='#other'"),
            ("same length password","first.type='password';first.value='abc'","first.value='def'"),
            ("new draft","","first.value='existing'"),
            ("read only","","first.readOnly=true"),
        ]:
            await reset(setup)
            frame=await sb.takeover_preview()
            await js(change+";true")
            before=await js("[first.value,second.value,submits]")
            result=await send(frame)
            after=await js("[first.value,second.value,submits]")
            check("preview "+name,not result["success"] and result.get("retryable") is False and before==after)
        await reset()
        frame=await sb.takeover_preview()
        result=await send(frame)
        check("preview exact field",result["success"] and await js("first.value==='entry47' && submits===1"))
        duplicate=await send(frame)
        check("preview replay refused",not duplicate["success"] and await js("first.value==='entry47' && submits===1"))
        await reset()
        old=await sb.takeover_preview()
        new=await sb.takeover_preview()
        stale=await send(old)
        check("older preview refused",not stale["success"] and await js("!first.value && !submits"))
        fresh=await send(new)
        check("newer preview retained",fresh["success"] and await js("first.value==='entry47' && submits===1"))
        await reset()
        frame=await sb.takeover_preview()
        original=sb.active_tab_id
        other=await sb.manage_tabs("new",url=page.as_uri())
        assert other["success"]
        await asyncio.sleep(.35)
        await reset()
        mismatch=await send(frame)
        check("same URL other tab",not mismatch["success"] and await js("!first.value && !submits"))
        assert (await sb.manage_tabs("close",target_id=other["tab"]["id"]))["success"]
        assert (await sb.manage_tabs("switch",target_id=original))["success"]
        check("original untouched",await js("!first.value && !submits"))
        await js("""document.body.innerHTML='<div id="editor" contenteditable>before</div>';
            editor.focus();getSelection().selectAllChildren(editor);true""")
        frame=await sb.takeover_preview()
        await js("getSelection().collapseToEnd();true")
        changed=await send(frame)
        check("rich selection moved",not changed["success"] and await js("editor.textContent==='before'"))
        # Load the shipped markup and event handlers in Chrome. Stub the transport
        # so repeated clicks and responses can be controlled without a user server.
        source=(BACKEND/"app/static/js/app.js").read_text(encoding="utf8")
        markup=source[source.index("<!-- Direct Human-in-the-Loop"):source.index("<!-- Live Mid-Mission Steer")]
        script=source[source.index("function initBrowserInteractiveCard"):source.index("function createAssistantMessageContainer")]
        ui=root/"card.html"
        ui.write_text('<!doctype html><body><img class="browser-viewport-img">'+markup+
            """<script>
            const calls=[],messages=[],showToast=m=>messages.push(m);
            let respond,seq=0;
            window.fetch=(url,options)=>new Promise(resolve=>{
                if(url.endsWith('/takeover-preview')){
                    const screenshot_uri=document.createElement('canvas').toDataURL();
                    resolve({ok:true,json:async()=>({success:true,width:300,height:150,screenshot_uri,
                        preview_token:"frame"+(++seq)})});
                    return;
                }
                calls.push([url,JSON.parse(options.body)]);
                respond=data=>resolve({ok:true,json:async()=>data});
            });
            """+script+"""
            initBrowserInteractiveCard(document.body,'');
            window.box=document.querySelector('.direct-input');
            window.typeOnly=document.querySelector('.btn-send-direct');
            window.withEnter=document.querySelector('.btn-enter-direct');
            window.key=options=>box.dispatchEvent(new KeyboardEvent('keydown',{key:'Enter',...options}));
            </script>""",encoding="utf8")
        await sb.navigate(ui.as_uri())
        check("composition and repeats ignored",await js("box.value='draft';key({isComposing:true});key({repeat:true});!calls.length"))
        import websockets
        async with websockets.connect(await sb._get_active_tab_ws_url()) as card_ws:
            await sb._send_cdp(card_ws,"Emulation.setFocusEmulationEnabled",{"enabled":True})
            await js("box.focus();true")
        await asyncio.sleep(.25)
        check("single type request",await js("""key({});withEnter.click();typeOnly.click();key({});
            calls.length===1 && calls[0][0]==='/api/browser/type-direct' && calls[0][1].press_enter===false && calls[0][1].preview_token==="frame1" &&
            typeOnly.disabled && withEnter.disabled && box.readOnly"""))
        await js("respond({success:false,outcome:'NOT_SENT',error:'No field'});true")
        await asyncio.sleep(.25)
        check("failure visible and editable",await js("messages[0]==='No field' && !box.readOnly && box.value==='draft'"))
        check("explicit Enter",await js("withEnter.click();calls.length===2 && calls[1][1].press_enter===true && calls[1][1].preview_token==='frame2'"))
        await js("respond({success:true});true")
        check("confirmed clears input",await js("!box.value && !box.readOnly && !typeOnly.disabled && !withEnter.disabled"))
        await js("box.value='other';typeOnly.click();typeOnly.click();true")
        await asyncio.sleep(.25)
        check("missing preview cannot type",await js("calls.length===2 && box.value==='other'"))
        check("type button skips enter",await js("typeOnly.click();calls.length===3 && !calls[2][1].press_enter && calls[2][1].preview_token==='frame3'"))
    finally:
        sb.close()
        bs.background_chrome.reset(token)
    if failed:
        raise SystemExit("Failed: "+", ".join(failed))


if __name__=="__main__":
    with tempfile.TemporaryDirectory(prefix="xod-direct-",ignore_cleanup_errors=True) as directory:
        asyncio.run(run(Path(directory)))
