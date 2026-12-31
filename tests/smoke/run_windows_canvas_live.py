"""Real Windows OCR and Chrome, isolated loopback-free canvas with no DOM label."""
import asyncio
import os
from pathlib import Path
import socket
import sys
import tempfile
from unittest.mock import patch

BACKEND = Path(os.environ.get("XOD_BENCH_BACKEND", Path(__file__).resolve().parents[2])).resolve()
sys.path.insert(0, str(BACKEND))


async def run(root):
    os.environ.update(XOD_DATA_DIR=str(root), XOD_NO_UPDATE_CHECK="1", XOD_SPEECH="off",
                      PYTHON_KEYRING_BACKEND="keyring.backends.null.Keyring")
    from app.agent import tools
    from app.services import browser_sandbox as bs, storage, windows_ocr
    storage.init_db()
    definition=next(t["function"] for t in tools.TOOL_DEFINITIONS if t["function"]["name"]=="browser_click")
    assert "canvas" in definition["description"]
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    sb = bs.BrowserSandboxService(port=port, data_dir=str(root/"chrome"), fresh_profile=True)
    sb.headless = True
    page = root/"canvas.html"
    page.write_text("""<!doctype html><title>Work</title>
      <style>body{margin:0}canvas{display:block}</style>
      <canvas id="panel" width="880" height="480"></canvas>
      <script>
        const ctx=panel.getContext('2d');
        let hits=[];
        document.onclick=e=>hits.push([e.target.id,e.clientX,e.clientY,e.isTrusted]);
        function draw(text,x,y) {
          ctx.fillStyle="white";ctx.fillRect(x-175,y-42,350,84);
          ctx.fillStyle="black";ctx.font="bold 34px Arial";ctx.textAlign="center";
          ctx.textBaseline="middle";ctx.fillText(text,x,y);
        }
      </script>""",encoding="utf8")

    async def js(expr):
        return (await sb.evaluate_js(expr))["result"]

    async def click(label):
        return await tools.execute_tool("browser_click", {"target":label})

    token=bs.background_chrome.set("")
    try:
        with patch.object(tools,"browser_sandbox_service",sb),patch.object(bs,"browser_sandbox_service",sb):
            assert (await sb.navigate(page.as_uri()))["success"]
            assert (await sb.claim_tab(owner="canvas-test"))["success"]
            assert await js("draw('Review queue',265,110);draw('Next report',540,320);true")
            async def scan(**options):
                result=await tools.execute_tool("browser_observe",options)
                assert result["success"],result
                return {e["text"]:e["index"] for e in result["elements"] if e.get("source")=="windows_ocr"}
            async def press(index):
                return await tools.execute_tool("browser_interact",{"action":"click","index":index})
            labels=await scan()
            assert set(labels)=={"Next report","Review queue"},labels
            result=await press(labels["Next report"])
            assert result.get("method")=="windows_ocr" and await js("hits.length")==1,result
            assert not (await press(labels["Next report"]))["success"]
            assert await js("hits.splice(0).length")==1
            print("PASS discovery and one-use canvas interaction through standard tools")
            for label,x,y in [("Next report",540,320),("Review queue",265,110)]:
                result=await click(label)
                actual=await js("hits.splice(0)")
                assert result.get("method")=="windows_ocr" and len(actual)==1,(result,actual)
                who,px,py,trusted=actual[0]
                assert who=="panel" and abs(px-x)<15 and abs(py-y)<15 and trusted,actual
                print("PASS exact canvas label through browser_click",label,px,py)
            assert not (await click("Review"))["success"] and not await js("hits.length")
            assert await js("draw('Review queue',540,320);true")
            assert not (await click("Review queue"))["success"] and not await js("hits.length")
            print("PASS partial and duplicate labels leave the canvas untouched")
            assert await js("draw('Next report',540,320);panel.onmousemove=()=>draw('Discard',265,110);true")
            await js("draw('Review queue',265,110);true")
            # The first press moves away from the label that changes on hover.
            assert (await click("Next report"))["success"]
            await js("hits=[];draw('Review queue',265,110);true")
            blocked=await click("Review queue")
            assert not blocked["success"] and not await js("hits.length"),blocked
            print("PASS hover repaint prevented the press")
            await js("panel.onmousemove=null;draw('Next report',540,320);true")
            assert (await click("Next report"))["success"]
            await js("""hits=[];draw('Review queue',265,110);
                panel.onmousemove=()=>{ctx.fillStyle='white';ctx.fillRect(310,90,95,40)};true""")
            clipped=await click("Review queue")
            assert not clipped["success"] and not await js("hits.length"),clipped
            print("PASS label changed outside the center before pressing")
            await js("document.body.insertAdjacentHTML('beforeend','<button id=ok>Confirm view</button>');true")
            with patch.object(windows_ocr,"locate",side_effect=AssertionError("unexpected OCR")) as probe:
                assert (await click("Confirm view"))["success"]
                assert not (await click("#absent"))["success"]
                assert probe.await_count==0
            print("PASS ordinary DOM button and missing CSS selector skip OCR")
            await js("""panel.onmousemove=null;hits=[];ctx.clearRect(0,0,880,480);
                draw("Archive batch",540,320);true""")
            with patch.object(windows_ocr,"unique_lines",side_effect=AssertionError("unexpected OCR")):
                assert not await scan(read_canvas=False)
                await js("panel.style.width='100px';true")
                assert not await scan()
                await js("panel.style.width='';true")
            print("PASS small mixed canvas and explicit opt-out skip OCR")
            assert set(await scan(read_canvas=True))=={"Archive batch"}
            mixed=await scan()
            assert set(mixed)=={"Archive batch"},mixed
            await js("ctx.clearRect(0,0,880,480);draw('Archive batch',265,110);true")
            moved=await press(mixed["Archive batch"])
            assert not moved["success"] and not await js("hits.length"),moved
            print("PASS mixed pages automatically expose large canvas labels and reject a moved target")
            await js("""ok.remove();ctx.clearRect(0,0,880,480);
                const stages=[['Open folder',245,130],['Review files',538,335],['Files ready',369,205]];
                window.stage=0;
                function paint() { ctx.clearRect(0,0,880,480);draw(...stages[stage]); }
                paint();
                panel.onclick=e=>{
                    const [,x,y]=stages[stage];
                    if (stage<2 && e.isTrusted && Math.abs(e.clientX-x)<18 && Math.abs(e.clientY-y)<18){
                        stage++;paint();
                    }
                };true""")
            seen=[]
            for _ in range(3):
                found=await scan()
                assert len(found)==1,found
                label,index=next(iter(found.items()))
                seen.append(label)
                if label=="Files ready":
                    break
                assert label.split()[0] in {"Open","Review"},label
                assert (await press(index))["success"]
            assert seen==["Open folder","Review files","Files ready"],seen
            assert await js("[stage,hits.length]")==[2,2]
            print("PASS two-step canvas workflow with a fresh OCR read of the final status",seen)
            recognize=windows_ocr.unique_lines
            async def repaint(png):
                # Use a separate page connection while observe owns the service lock.
                import websockets
                labels=await recognize(png)
                assert any(label=="Files ready" for label,_ in labels)
                async with websockets.connect(await sb._get_active_tab_ws_url()) as ws:
                    await sb._send_cdp(ws,"Runtime.evaluate",{"expression":"draw('Still working',369,205)"})
                return labels
            with patch.object(windows_ocr,"unique_lines",repaint):
                assert not await scan()
            assert "Still working" in await scan()
            print("PASS a status repainted during recognition is not reported as current")
    finally:
        sb.close()
        bs.background_chrome.reset(token)


if __name__=="__main__" and sys.platform=="win32":
    with tempfile.TemporaryDirectory(prefix="xod-ocr-",ignore_cleanup_errors=True) as temp:
        asyncio.run(run(Path(temp)))
