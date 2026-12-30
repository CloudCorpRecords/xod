"""Exercise mid-click retargeting against real Chrome with a disposable profile."""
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
        page=root/"press.html"
        page.write_text("""<!doctype html><title>Press</title>
        <body><a id="link" href="#expected">Read details</a>
        <button type="button" id="action">Review</button>
        <form id="draft" action="#review"><button id="send" type="submit">Save</button></form>
        <script>
        window.log=[];
        const link=document.querySelector('#link'), action=document.querySelector('#action');
        window.submits=0;
        draft.onsubmit=e=>{submits++;e.preventDefault()};
        for (const node of [link,action,send]) {
            node.addEventListener('click',e=>log.push([e.target.id,e.isTrusted,e.target.textContent]));
        }
        </script></body>""")
        for name,selector,handler,clicked,fragment,success in [
            ("replaced popup handler","#action",
             """action.onclick=()=>setTimeout(()=>window.open('/review','_blank'),350);
                action.onmousedown=()=>action.onclick=()=>location.hash='wrong'""",0,"",False),
            ("indexed plain","#link","",1,"#expected",True),
            ("indexed redirect","#link","link.onmousedown=()=>link.href='#wrong'",0,"",False),
            ("indexed click","#link","link.onclick=()=>link.href='#wrong'",1,"",False),
            ("plain","#link","",1,"#expected",True),
            ("base changed","#link",
             """link.onmouseup=()=>document.head.insertAdjacentHTML('beforeend','<base target="_blank">')""",0,"",False),
            ("base override","#link",
             """document.head.insertAdjacentHTML('beforeend','<base target="_blank">');link.target='_self'""",1,"#expected",True),
            ("form base changed","#send",
             """send.onclick=()=>document.head.insertAdjacentHTML('beforeend','<base target="_blank">')""",1,"",False),
            ("mousedown URL","#link","link.onmousedown=()=>link.href='#wrong'",0,"",False),
            ("mouseup URL","#link","link.onmouseup=()=>link.href='#wrong'",0,"",False),
            ("click URL","#link","link.onclick=()=>link.href='#wrong'",1,"",False),
            ("delegated URL","#link","document.addEventListener('click',()=>link.href='#wrong')",1,"",False),
            ("button changed","#action","action.onpointerdown=()=>action.textContent='Send'",0,"",False),
            ("submit promoted","#action","action.onmousedown=()=>action.type='submit'",0,"",False),
            ("changed form","#send","send.onclick=()=>draft.action='#other'",1,"",False),
            ("changed form target","#send","send.onmouseup=()=>draft.target='_blank'",0,"",False),
            ("stable form","#send","",1,"",True),
            ("popup promoted","#link","link.onmouseup=()=>link.target='_blank'",0,"",False),
            ("button done","#action","action.onclick=()=>action.textContent='Done'",1,"",True),
            ("handled route","#link","link.onclick=e=>{e.preventDefault();location.hash='handled'}",1,"#handled",True),
        ]:
            await sb.navigate(page.as_uri()+"?test="+str(len(failed))+"-"+name.replace(" ","-"))
            assert await js(handler+"; !!document.querySelector('#link')")
            if name.startswith("indexed"):
                observed=await sb.observe()
                idx=next(e["index"] for e in observed["elements"] if e["text"]=="Read details")
                result=await sb.interact_by_index(index=idx,action="click")
            else:
                result=await sb.click(selector)
            state=await js("[log,location.hash,submits]")
            ok=(result.get("success")==success and len(state[0])==clicked and state[1]==fragment
                and state[2]==int(name=="stable form")
                and all(event[1] for event in state[0])
                and (success or (result.get("retryable") is False and result.get("outcome")=="UNKNOWN"
                    and "changed during the click" in result["error"])))
            print("PASS" if ok else "FAIL",name,state,result.get("success"),flush=True)
            if not ok:
                failed.append(name)
    finally:
        sb.close()
        bs.background_chrome.reset(token)
    if failed:
        raise SystemExit("Failed: "+", ".join(failed))


if __name__=="__main__":
    with tempfile.TemporaryDirectory(prefix="xod-press-",ignore_cleanup_errors=True) as directory:
        asyncio.run(run(Path(directory)))
