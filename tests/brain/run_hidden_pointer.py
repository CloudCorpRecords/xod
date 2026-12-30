"""Measure real CDP movement delivery in a disposable minimized Chrome profile."""
import argparse
import asyncio
import json
import os
from pathlib import Path
import socket
import sys
import tempfile
import time
from unittest.mock import AsyncMock, patch

import websockets
from visible_profiles import profile


async def probe(browser):
    from app.services.browser_choice import background
    from app.services.browser_sandbox import BrowserSandboxService
    sb = BrowserSandboxService(port=browser.port)
    source = browser.tabs()[0]
    parent = source["id"]
    browser.call("Runtime.evaluate", target=parent, expression="""
        document.body.innerHTML='<button style="width:160px;height:80px">Save</button>';
        window.moves=[]; window.clicks=0;
        document.onmousemove=e=>moves.push([e.isTrusted,e.clientX,e.clientY,e.target.tagName]);
        document.onclick=()=>clicks++;
    """)
    other = browser.call("Target.createTarget", target=parent, url="about:blank")["targetId"]
    await asyncio.sleep(.6)
    token = background.set("Hidden pointer check")
    try:
        async with websockets.connect(source["webSocketDebuggerUrl"]) as ws:
            async def read(expression):
                result = await sb._send_cdp(ws,"Runtime.evaluate",dict(expression=expression,returnByValue=True))
                return result["result"]["value"]
            assert await read("document.hidden")
            start = time.monotonic()
            try:
                await sb._send_cdp(ws,"Input.dispatchMouseEvent",dict(type="mouseMoved",x=22,y=22),timeout=3)
            finally:
                state = await read("[document.hidden,moves,clicks]")
                print(json.dumps(dict(elapsed=round(time.monotonic()-start,3),state=state)),flush=True)
            assert state == [True,[[True,22,22,"BUTTON"]],0]
            with patch.object(sb,"ensure_browser_running",AsyncMock()), patch.object(
                    sb,"_get_active_tab_ws_url",AsyncMock(return_value=source["webSocketDebuggerUrl"])):
                await read("""window.addEventListener('mousemove', () => {
                    const b = document.querySelector('button');
                    b.replaceWith(b.cloneNode(true));
                }, {once:true});true""")
                result = await asyncio.wait_for(sb.click("button"),5)
                assert not result["success"] and await read("clicks") == 0, result
                assert await read("moves.length") == 2
                await read("document.querySelector('button').style.marginLeft='20px';true")
                result = await asyncio.wait_for(sb.click("button"),5)
                assert result["success"] and await read("clicks") == 1, result
                assert await read("document.hidden")
                print("PASS replacement rejected and unchanged control clicked exactly once")
            assert browser.call("Runtime.evaluate",target=other,expression="!document.hidden")["result"]["value"]
    finally:
        background.reset(token)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("chrome")
    args = parser.parse_args()
    sys.path.insert(0,os.environ.get("XOD_BENCH_BACKEND",str(Path(__file__).resolve().parents[2])))
    with socket.socket() as sock:
        sock.bind(("127.0.0.1",0))
        port=sock.getsockname()[1]
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as data:
        os.environ.update(XOD_DATA_DIR=data,XOD_NO_UPDATE_CHECK="1",XOD_SPEECH="off")
        with profile(args.chrome,port,downloads=data) as browser:
            asyncio.run(probe(browser))
