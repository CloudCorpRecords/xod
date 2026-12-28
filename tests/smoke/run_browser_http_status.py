"""HTTP response handling with genuine Chrome on disposable local pages."""
import asyncio
from collections import Counter
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import socket
import threading

from run_job_constraints import tmp
from app.services import browser_sandbox as bs, web_research, job_inspection


class Handler(BaseHTTPRequestHandler):
    def log_message(self,*args):
        pass

    def handle_one_request(self):
        try:
            super().handle_one_request()
        except ConnectionResetError:
            if getattr(self,"raw_requestline",None):
                raise
            self.close_connection = True

    def do_GET(self):
        path = self.path
        self.server.counts[path] += 1
        if path.startswith("/redirect/"):
            self.send_response(302)
            self.send_header("Location",path.removeprefix("/redirect"))
            self.end_headers()
            return
        code = {"/recover":503 if self.server.counts[path]==1 else 200,"/later":503,
                "/frame":404,"/asset":500}.get(path,200)
        if path[1:].isdigit():
            code = int(path[1:])
        self.send_response(code)
        if path=="/later":
            self.send_header("Retry-After","60")
        self.send_header("Content-Type","text/html")
        self.end_headers()
        if path=="/200":
            self.wfile.write(b'<iframe src="/frame"></iframe><img src="/asset">')
        self.wfile.write(b"<title>Open roles</title><main><p>Senior software engineer working with Python and SQL.</p><button>Apply</button></main>")


async def run():
    with socket.socket() as s:
        s.bind(("127.0.0.1",0))
        browser=bs.BrowserSandboxService(port=s.getsockname()[1],data_dir=str(Path(tmp.name)/"status"))
    with ThreadingHTTPServer(("127.0.0.1",0),Handler) as site:
        site.counts=Counter()
        worker=threading.Thread(target=site.serve_forever,daemon=True)
        worker.start()
        base=f"http://127.0.0.1:{site.server_port}"
        try:
            failure=await browser.navigate(base+"/504")
            assert failure["http_status"]==504 and not failure["success"] and site.counts["/504"]==1
            print("PASS normal browsing does not replay a gateway error")
            for path,code in [("/404",404),("/redirect/410",410),("/403",403),("/429",429),("/later",503)]:
                result=await browser.navigate(base+path,inspect_only=True)
                print(path,result.get("success"),result.get("http_status"),result.get("title"))
                assert not result["success"] and result["http_status"]==code
                assert not browser.indexed_elements and not browser.latest_screenshot_uri
                assert site.counts[path]==1 and not result["retried"]
            print("PASS realistic HTML errors, final redirect, throttling and Retry-After")
            for path in ["/200","/redirect/200","/recover"]:
                result=await browser.navigate(base+path,inspect_only=True)
                assert result["success"] and result["http_status"]==200 and result["title"]=="Open roles"
                assert result["retried"]==(path=="/recover")
            assert site.counts["/frame"] and site.counts["/asset"] and site.counts["/recover"]==2
            print("PASS main frame isolated from failed iframe and image, successful redirect and 503 recovery")
            result=await browser.navigate(base+"/502",inspect_only=True)
            assert not result["success"] and result["http_status"]==502 and site.counts["/502"]==2
            print("PASS persistent gateway failure stops after one retry")
            for inspector,target in [(web_research.inspect,base+"/410"),(job_inspection.inspect,{"url":base+"/410"})]:
                try:
                    await inspector(browser,target)
                except ValueError as exc:
                    assert "HTTP 410" in str(exc),str(exc)
                else:
                    raise AssertionError("Removed document accepted")
            print("PASS job inspection and research surface the expired listing status")
        finally:
            await asyncio.to_thread(browser.close)
            site.shutdown()
            worker.join(timeout=2)


asyncio.run(run())
