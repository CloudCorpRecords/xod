"""Real Chrome navigation failures and bounded recovery on an isolated loopback port."""
import asyncio
import socket
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from run_job_constraints import tmp
from app.services import browser_sandbox as bs


class Handler(BaseHTTPRequestHandler):
    def handle_one_request(self):
        try:
            super().handle_one_request()
        except ConnectionResetError:
            if getattr(self,"raw_requestline",None):
                raise
            self.close_connection = True

    def do_GET(self):
        if self.path=="/":
            self.server.loads += 1
        body = b"<title>Restored</title><main>Available again</main>"
        self.send_response(200)
        self.send_header("Content-Length",str(len(body)))
        self.end_headers()
        self.wfile.write(body)


async def guards():
    from types import SimpleNamespace
    from unittest.mock import AsyncMock, patch
    url = "https://store.example/products"
    failure = dict(errorText="net::ERR_CONNECTION_REFUSED",loaderId="A",frameId="main")
    frame = dict(url="chrome-error://chromewebdata/",unreachableUrl=url,loaderId="A",id="main")
    with patch.object(asyncio,"sleep",AsyncMock()):
        for changed in [dict(loaderId="B"),dict(id="other"),dict(unreachableUrl=url+"2"),
                        dict(url="https://other.example"),dict(url=url,unreachableUrl="other")]:
            send = AsyncMock(side_effect=[failure,dict(frameTree=dict(frame={**frame,**changed}))])
            stub = SimpleNamespace(active_tab_id="tab",claimed_tab_id="tab",_mission_steers=[],_send_cdp=send)
            assert await bs.BrowserSandboxService._load_document(stub,None,url)==(failure,False)
            assert send.await_count==2
        for reason in ["ERR_ABORTED","ERR_CERT_DATE_INVALID","ERR_BLOCKED_BY_CLIENT","ERR_CONNECTION_RESET"]:
            error = dict(failure,errorText="net::"+reason)
            stub._send_cdp = AsyncMock(return_value=error)
            assert await bs.BrowserSandboxService._load_document(stub,None,url)==(error,False)
            assert stub._send_cdp.await_count==1
        restored = dict(url=url,loaderId="B",id="main")
        stub._send_cdp = AsyncMock(side_effect=[failure,dict(frameTree=dict(frame=restored))])
        result,recovered = await bs.BrowserSandboxService._load_document(stub,None,url)
        assert recovered and result["loaderId"]=="B" and stub._send_cdp.await_count==2
        for attr,value in [("_mission_steers",["stop"]),("active_tab_id","other"),("claimed_tab_id","other")]:
            async def interrupted(*args,**kwargs):
                if args[1]=="Page.navigate":
                    return failure
                setattr(stub,attr,value)
                return dict(frameTree=dict(frame=frame))
            stub = SimpleNamespace(active_tab_id="tab",claimed_tab_id="tab",_mission_steers=[],
                                   _send_cdp=AsyncMock(side_effect=interrupted))
            assert await bs.BrowserSandboxService._load_document(stub,None,url)==(failure,False)
            assert stub._send_cdp.await_count==2
    print("PASS no duplicate reload, changed tab, claim, loader, destination, stop, certificate and abort checks")


async def run():
    await guards()
    with socket.socket() as debug:
        debug.bind(("127.0.0.1",0))
        sb = bs.BrowserSandboxService(port=debug.getsockname()[1],data_dir=str(Path(tmp.name)/"retry"))
    with ThreadingHTTPServer(("127.0.0.1",0),Handler,bind_and_activate=False) as site:
        site.loads = 0
        site.server_bind()
        url = f"http://127.0.0.1:{site.server_port}/"
        thread = None
        try:
            assert (await sb.navigate("about:blank"))["success"]
            send = sb._send_cdp
            attempts = []
            streams = []
            restore = False
            async def observe(ws,method,*args,**kwargs):
                nonlocal thread
                data = await send(ws,method,*args,**kwargs)
                if method=="Page.navigate":
                    streams.append(ws)
                    attempts.append(data.get("errorText"))
                    if restore and len(attempts)==1:
                        site.server_activate()
                        thread = threading.Thread(target=site.serve_forever,daemon=True)
                        thread.start()
                return data
            sb._send_cdp = observe
            result = await sb.navigate(url)
            print({k:result.get(k) for k in ("success","error","title","retried","url")},flush=True)
            assert not result["success"] and result["retried"]
            assert 1<=len(attempts)<=2 and set(attempts)=={"net::ERR_CONNECTION_REFUSED"},attempts
            assert streams[-1].attempts>=2, "no network retry observed"
            assert not sb.indexed_elements and not sb.latest_screenshot_uri
            assert sb.action_history[-1]["url"] != url
            print("PASS refused connection never reported as a loaded page")
            attempts.clear()
            restore = True
            result = await sb.navigate(url)
            assert result["success"] and result["retried"] and result["title"]=="Restored",attempts
            assert attempts in (["net::ERR_CONNECTION_REFUSED",None],["net::ERR_CONNECTION_REFUSED"]),attempts
            assert sb.action_history[-1]["retried"] and sb.current_url==url
            assert site.loads==1,site.loads
            print("PASS real connection restored within one navigation, one success",attempts)
        finally:
            if thread:
                site.shutdown()
                thread.join(timeout=2)
            await asyncio.to_thread(sb.close)


asyncio.run(run())
