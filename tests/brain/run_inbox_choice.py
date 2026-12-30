"""Exercise inbox selection in disposable Chrome processes without contacting mail providers."""
import asyncio
import base64
import json
import os
from pathlib import Path
import sys
import tempfile
from unittest.mock import patch

from websockets.sync.client import connect
from visible_profiles import pair


def fixture(profile, url, title, body="<p>Fixture only</p>", *, tab_id=None):
    tab, = [t for t in profile.tabs() if tab_id is None or t["id"]==tab_id]
    with connect(tab["webSocketDebuggerUrl"]) as ws:
        ws.send(json.dumps(dict(id=1,method="Fetch.enable",params={})))
        assert json.loads(ws.recv(timeout=4))["id"]==1
        ws.send(json.dumps(dict(id=2,method="Page.navigate",params=dict(url=url))))
        while True:
            event=json.loads(ws.recv(timeout=5))
            if event.get("method")=="Fetch.requestPaused":
                request=event["params"]
                assert request["request"]["url"]==url
                page=f"<title>{title}</title>{body}"
                ws.send(json.dumps(dict(id=3,method="Fetch.fulfillRequest",params=dict(
                    requestId=request["requestId"],responseCode=200,
                    responseHeaders=[dict(name="Content-Type",value="text/html")],
                    body=base64.b64encode(page.encode()).decode()))))
            if event.get("id")==2:
                assert not event["result"].get("errorText")
                break
    return tab["id"]


async def run():
    from app.services import browser_choice as bc, browser_sandbox as bs
    sb=bs.BrowserSandboxService()
    with pair(sb._get_chrome_path(),sb.sandbox_port,headless=True) as profiles:
        gmail,outlook=profiles["red"],profiles["blue"]
        fixture(gmail,"https://mail.google.com/mail/u/0/","Outlook offer - Gmail")
        work=fixture(outlook,"https://outlook.office.com/mail/inbox","Gmail offer - Outlook")
        owned={profile.port:profile.proc.pid for profile in profiles.values()}
        identify=sb.identify_chrome
        async def identity(port):
            info=await identify(port)
            assert info["pid"]==owned[port] and info["is_headless"] and info["kind"]=="other_agent_chrome"
            return dict(info,kind="user_chrome")
        with patch.object(sb,"identify_chrome",identity),patch.object(bc,"ports",return_value=list(owned)), \
             patch.dict(os.environ,XOD_USER_CHROME_PORT=str(gmail.port)):
            question=await sb.find_tab("mailbox")
            assert not question["success"] and len(question.get("tab_options",[]))==2,question
            assert "offer" not in str(question) and sb.browser_mode!="user_chrome"
            pick=dict(options=question["tab_options"],text="Outlook")
            result=await sb.find_tab("mailbox",tab_pick=pick)
            assert result["success"] and result["tab_id"]==work and sb.active_port()==outlook.port,result
            print("PASS real Chrome profiles selected by provider domain despite misleading titles and default")
            result=await sb.find_tab("outlook")
            assert result["success"] and result["tab_id"]==work and sb.active_port()==outlook.port,result
            print("PASS Outlook request reused Microsoft 365 inbox")
            outlook.call("Runtime.evaluate",target=work,expression="document.title='Changed account'")
            await asyncio.sleep(.5)
            result=await sb.find_tab("mailbox",tab_pick=pick)
            assert not result["success"] and "changed" in result["error"],result
            assert all(len(p.tabs())==1 for p in profiles.values())
            print("PASS changed inbox selection refused, no duplicate tabs")


if __name__=="__main__":
    sys.path.insert(0,os.environ.get("XOD_BENCH_BACKEND",str(Path(__file__).resolve().parents[2])))
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as data:
        os.environ.update(XOD_DATA_DIR=data,XOD_NO_UPDATE_CHECK="1",XOD_SPEECH="off")
        asyncio.run(run())
