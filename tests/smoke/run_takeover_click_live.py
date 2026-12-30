"""Takeover coordinate mapping against disposable local controls, never the user's browser."""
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

    token=bs.background_chrome.set("")
    try:
        await sb.ensure_browser_running()
        page=root/"target.html"
        page.write_text("""<!doctype html><style>body{height:180vh;margin:0}
            button{position:absolute;left:73%;top:20%;width:50px;height:40px;background:lime}</style>
            <button id="goal">OK</button><script>
            window.hits=[];document.onclick=e=>hits.push([e.target.id,e.isTrusted]);
            </script>""")
        await sb.navigate(page.as_uri())
        import json,websockets
        source=(BACKEND/"app/static/js/app.js").read_text(encoding="utf8")
        script=source[source.index("function initBrowserInteractiveCard"):source.index("function createAssistantMessageContainer")]
        async with websockets.connect(await sb._get_active_tab_ws_url()) as ws:
            for w,h,dpr,cw,ch in [(900,600,2,720,256),(480,800,1,600,250),(1024,576,1,420,320)]:
                await sb._send_cdp(ws,"Emulation.setDeviceMetricsOverride",
                    dict(width=w,height=h,deviceScaleFactor=dpr,mobile=False))
                await asyncio.sleep(.2)
                current=await js("[innerWidth,innerHeight,devicePixelRatio]")
                assert current==[w,h,dpr],current
                await js("hits=[];window.scrollTo(0,0);true")
                preview=await sb.takeover_preview() if hasattr(sb,"takeover_preview") else await sb.take_screenshot()
                assert preview.get("screenshot_uri")
                # Install the real card handler in a separate document so the page
                # receiving the click cannot see or modify the test UI.
                ui=root/"card.html"
                ui.write_text("""<!doctype html><style>body{margin:12px}
                    img{display:block;object-fit:contain;width:%dpx;height:%dpx}</style>
                    <img class="browser-viewport-img"><button class="btn-takeover"></button>
                    <div class="takeover-hud"></div><span class="coords-readout"></span>
                    <script>const requests=[],messages=[],showToast=m=>messages.push(m);
                    const frame=%s;
                    window.fetch=async(url,params)=>{
                        if(url.endsWith('click-coords'))requests.push(JSON.parse(params.body));
                        return {ok:true,json:async()=>frame};
                    };
                    """%(cw,ch,json.dumps(preview))+script+"""
                    const pic=document.querySelector('img'),hud=document.querySelector('.takeover-hud');
                    pic.src=frame.screenshot_uri;
                    initBrowserInteractiveCard(document.body,pic.src);
                    document.querySelector('button').click();
                    function hit(x,y){
                        const r=pic.getBoundingClientRect();
                        hud.dispatchEvent(new MouseEvent('click',{clientX:r.left+x,clientY:r.top+y}));
                    }
                    </script>""",encoding="utf8")
                origin=sb.active_tab_id
                opened=await sb.manage_tabs("new",url=ui.as_uri())
                assert opened["success"],opened
                for _ in range(40):
                    if await js("document.querySelector('.coords-readout')?.textContent==='Ready'"):
                        break
                    await asyncio.sleep(.1)
                else:
                    raise AssertionError("Preview never became ready")
                await js("hit(1,1);true")
                check("letterbox "+str(w),await js("requests.length===0"))
                scale=min(cw/w,ch/h)
                x=(cw-w*scale)/2+(.73*w+25)*scale
                y=(ch-h*scale)/2+(.2*h+20)*scale
                await js(f"hit({x},{y});hit({x},{y});true")
                await asyncio.sleep(.15)
                reqs=await js("requests")
                check("one request "+str(w),len(reqs)==1,reqs)
                await sb.manage_tabs("close",target_id=opened["tab"]["id"])
                assert (await sb.manage_tabs("switch",target_id=origin))["success"]
                if reqs:
                    result=await sb.click_coordinates(**reqs[-1])
                    duplicate=await sb.click_coordinates(**reqs[-1])
                    check("no replay "+str(w),not duplicate["success"] and duplicate.get("retryable") is False)
                    actual=await js("hits")
                    check("target "+str(w),result["success"] and actual==[["goal",True]],actual)
                else:
                    check("target "+str(w),False,"no click")
        if hasattr(sb,"takeover_preview"):
            frame=await sb.takeover_preview()
            tx,ty=await js("[goal.getBoundingClientRect().left+25,goal.getBoundingClientRect().top+20]")
            clone=await sb.manage_tabs("new",url=page.as_uri())
            assert clone["success"]
            await asyncio.sleep(.4)
            mismatch=await sb.click_coordinates(tx,ty,preview_token=frame["preview_token"])
            check("same URL different tab",not mismatch["success"] and await js("!hits.length"))
            assert (await sb.manage_tabs("close",target_id=clone["tab"]["id"]))["success"]
            assert (await sb.manage_tabs("switch",target_id=origin))["success"]
            for name,change in [
                ("hover replacement","goal.onmousemove=()=>goal.replaceWith(goal.cloneNode(true))"),
                ("changed pixels","goal.style.background='red';goal.innerText='New'"),
                ("scroll","scrollTo(0,90)"),
                ("reloaded","location.reload()"),
            ]:
                await sb.navigate(page.as_uri()+"?"+name.replace(" ","-"))
                frame=await sb.takeover_preview()
                tx,ty=await js("[goal.getBoundingClientRect().left+25,goal.getBoundingClientRect().top+20]")
                await js(change+";true")
                await asyncio.sleep(.35)
                result=await sb.click_coordinates(tx,ty,preview_token=frame["preview_token"])
                check("stale "+name,not result["success"] and not result.get("retryable") and await js("!hits.length"))
    finally:
        sb.close()
        bs.background_chrome.reset(token)
    if failed:
        raise SystemExit("Failed: "+", ".join(failed))


if __name__=="__main__":
    with tempfile.TemporaryDirectory(prefix="xod-viewport-",ignore_cleanup_errors=True) as directory:
        asyncio.run(run(Path(directory)))
