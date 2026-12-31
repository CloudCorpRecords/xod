"""Verify real scrolling and retained positions with a disposable Chrome profile."""
import asyncio
import os
from pathlib import Path
import socket
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[2]
BACKEND = Path(os.environ.get("XOD_BENCH_BACKEND", ROOT)).resolve()
sys.path.insert(0, str(BACKEND))


async def run(root):
    os.environ.update(XOD_DATA_DIR=str(root), XOD_NO_UPDATE_CHECK="1", XOD_SPEECH="off",
                      PYTHON_KEYRING_BACKEND="keyring.backends.null.Keyring")
    from app.services import browser_sandbox as bs
    assert Path(bs.__file__).resolve().parents[2] == BACKEND
    with socket.socket() as sock:
        sock.bind(("127.0.0.1",0))
        port=sock.getsockname()[1]
    sb=bs.BrowserSandboxService(port=port, data_dir=str(root/"chrome"), fresh_profile=True)
    sb.headless=True
    failed=[]
    def test(name, passed):
        print("PASS" if passed else "FAIL", name, flush=True)
        if not passed:
            failed.append(name)

    async def js(code):
        return (await sb.evaluate_js(code)).get("result")

    async def setup(html, script=""):
        assert await js("document.body.innerHTML="+repr(html)+";window.scrollTo(0,0);"+script+";!!document.body.children.length")

    token=bs.background_chrome.set("")
    try:
        await sb.ensure_browser_running()
        assert sb.proc
        page=root/"fixture.html"
        page.write_text("<!doctype html><title>Scroll fixture</title><body></body>")
        await sb.navigate(page.as_uri())
        assert await js("document.title")=="Scroll fixture"
        tall='<div style="height:3000px"></div>'
        button='<button class="item" id="end">Destination</button>'
        for name, selector, html in (
            ("missing", "#absent",button),
            ("invalid","[",button),
            ("hidden","#end",'<button hidden id="end">End</button>'),
            ("ambiguous",".item",button+'<button class="item">Other</button>'),
        ):
            await setup(tall+html)
            result=await sb.scroll(to_selector=selector)
            test(name, result["success"] is False and await js("scrollY")==0)
        await setup(tall+button)
        result=await sb.scroll(to_selector="#end")
        test("selector",result["success"] and await js("end.getBoundingClientRect().top<innerHeight"))
        result=await sb.scroll("down",200)
        test("boundary",not result["success"] and result.get("scroll",{}).get("boundary"))
        result=await sb.scroll("top")
        test("top",result["success"] and await js("scrollY")==0)
        result=await sb.scroll("down",200)
        test("directional",result["success"] and await js("scrollY")==200)
        await setup(tall+button,"window.onscroll=()=>{if(scrollY>0){window.onscroll=null;window.reverted=true;scrollTo(0,0)}}")
        result=await sb.scroll("down",200)
        test("reverted movement",not result["success"] and await js("window.reverted && scrollY===0"))
        await setup(tall+button,"window.onscroll=()=>{if(scrollY>0){window.onscroll=null;window.swapped=true;end.replaceWith(end.cloneNode(true))}}")
        result=await sb.scroll(to_selector="#end")
        test("replaced target",not result["success"] and await js("window.swapped"))
        await setup('<div id="host"></div>',"host.attachShadow({mode:'open'}).innerHTML="+repr(tall+button))
        result=await sb.scroll(to_selector="#end")
        test("shadow",result["success"] and await js("host.shadowRoot.querySelector('#end').getBoundingClientRect().top<innerHeight"))
        await setup(tall+button+'<div style="position:fixed;inset:0;background:white"></div>')
        result=await sb.scroll(to_selector="#end")
        test("covered",not result["success"])
        await setup(tall+'<iframe id="child" style="width:300px;height:180px"></iframe>',
                    "child.contentDocument.body.innerHTML="+repr(tall+button))
        result=await sb.scroll(to_selector="#end")
        test("frame and page",result["success"] and await js(
            "scrollY>0 && child.contentWindow.scrollY>0 && child.contentDocument.getElementById('end').getBoundingClientRect().top<180"))
        pane='<section style="height:65vh;overflow:auto">'+tall+button+'</section>'
        await setup(pane)
        result=await sb.scroll("down",200)
        test("single panel",result["success"] and await js("document.querySelector('section').scrollTop")==200)
        landed,detail,kind=await sb._mission_step_landing("scroll",{"direction":"down"},None,result,sb.current_url,1)
        test("panel receipt",landed and kind=="read-back" and "panel" in detail)
        result=await sb.scroll("bottom")
        test("panel bottom",result["success"] and await js("end.getBoundingClientRect().top<innerHeight"))
        await setup((pane+pane).replace('65vh','42vh'))
        result=await sb.scroll("down",200)
        test("ambiguous panels",not result["success"] and await js("[...document.querySelectorAll('section')].every(s=>!s.scrollTop)"))
        pair = ('<div style="display:flex">' + ''.join(
            f'<section style="width:40%;height:200px;overflow:auto" aria-label="{name}">{tall}</section>'
            for name in ("Messages","Deliveries")) + '</div>' + tall)
        await setup(pair)
        observed = await sb.observe()
        panels = observed.get("panels", [])
        test("panel names", [p["name"] for p in panels] == ["Messages","Deliveries"])
        lookup = "Find the tracking code for delivery 13AD"
        plural = [dict(name="Tickets", panel=2, below=True)]
        request = "Find the tracking code for ticket 13AD"
        test("lookup selects matching panel", bs._lookup_scroll(request, plural, [], "")["panel"] == 2)
        test("no guessing ambiguous panel", not bs._lookup_scroll(request, plural*2, [], ""))
        test("no unrelated scroll", not bs._lookup_scroll(lookup, plural, [], ""))
        test("no scrolling past target", not bs._lookup_scroll(request, plural, [{"row_context":"Ticket 13AD"}], ""))
        test("stop at boundary", not bs._lookup_scroll(request, [dict(plural[0],below=False)], [], ""))
        positions = "[scrollY,...Array.from(document.querySelectorAll('section'),s=>s.scrollTop)]"
        if panels:
            result = await sb.scroll("down", 700, panel=2)
            test("only requested panel with overlap", result["success"] and await js(positions)==[0,0,160])
            test("stale position", not (await sb.scroll("down", panel=2))["success"])
            await sb.observe()
            await js("document.querySelectorAll('section')[1].setAttribute('aria-label','Other');true")
            test("renamed panel", not (await sb.scroll("down", panel=2))["success"])
            await sb.observe()
            await js("let targetPane=document.querySelectorAll('section')[1];targetPane.replaceWith(targetPane.cloneNode(true));true")
            test("replacement panel", not (await sb.scroll("down", panel=2))["success"])
            test("unknown panel", not (await sb.scroll("down", panel=9))["success"])
            test("no fallback to document", await js(positions)==[0,0,0])
        await setup('<input id="field">', "field.focus(); window.keys=0; field.onkeydown=()=>keys++")
        send = sb._send_cdp
        async def no_frame(ws, method, *args, **kwargs):
            if method=="Page.captureScreenshot":
                raise TimeoutError("No compositor frame")
            return await send(ws,method,*args,**kwargs)
        sb._send_cdp=no_frame
        sb.latest_screenshot_uri="stale"
        try:
            result=await sb.press_key("ArrowDown")
            test("key without preview", result["success"] and not result.get("screenshot_uri") and await js("keys")==1)
        except TimeoutError:
            test("key without preview",False)
    finally:
        bs.background_chrome.reset(token)
        sb.close()
    if failed:
        raise SystemExit("Failed: "+", ".join(failed))


if __name__=="__main__":
    with tempfile.TemporaryDirectory(prefix="xod-scroll-",ignore_cleanup_errors=True) as directory:
        asyncio.run(run(Path(directory)))
