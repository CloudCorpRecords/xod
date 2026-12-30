"""Disposable Chrome. A staged click is valid only for the original unchanged form."""
import asyncio
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import socket
import sys
import tempfile
import threading

sys.path.insert(0, os.environ.get("XOD_BENCH_BACKEND", str(Path(__file__).resolve().parents[2])))
tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
os.environ.update(XOD_DATA_DIR=tmp.name, XOD_SPEECH="off", XOD_NO_UPDATE_CHECK="1",
                  PYTHON_KEYRING_BACKEND="keyring.backends.null.Keyring")
from app.services import browser_sandbox as bs, browser_approval as guard, storage, sentinel, llm

posts = []


class Form(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.send_header("Content-Type", "text/html")
        self.end_headers()
        self.wfile.write(b"""<title>Test ticket</title><p>Signed in as Ann</p>
        <button hidden form="ticket" formaction="/archive">Archive</button>
        <form id="ticket" action="/store" method="post"><input name="topic" value="Sample">
        <input type="hidden" name="order" value="001"><button data-xod-idx="2">Submit</button></form>""")

    def do_POST(self):
        posts.append((self.path, self.rfile.read(int(self.headers["Content-Length"]))))
        self.send_response(200)
        self.end_headers()
        self.wfile.write(b"Ticket recorded")


async def run():
    storage.init_db()
    server = ThreadingHTTPServer(("127.0.0.1", 0), Form)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    url = f"http://127.0.0.1:{server.server_port}/"
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    sb = bs.BrowserSandboxService(port=port, data_dir=tmp.name + "/chrome")
    bs.browser_sandbox_service = sb
    bs.load_user_profile = lambda: {}
    sentinel.permissionless_mode = lambda: False

    async def stage():
        token = await guard.stage(sb, 2, "Submit", "a")
        assert token, (sb.current_url, sb.active_tab_id)
        return dict(approval_token=token, index=2, url=url, label="Submit")

    try:
        assert (await sb.navigate(url))["success"]
        for name, script in (
            ("edited", "document.querySelector('input').value='Changed'"),
            ("hidden", "document.querySelector('[name=order]').value='002'"),
            ("destination", "document.forms[0].action='/another'"),
            ("account", "document.querySelector('p').innerText='Signed in as Bob'"),
            ("external submitter", "document.querySelector('[form=ticket]').formAction='/other'"),
            ("base target", "document.head.insertAdjacentHTML('beforeend','<base target=_blank>')"),
            ("button", "const b=document.querySelector('form button'); b.replaceWith(b.cloneNode(true))"),
        ):
            pending = await stage()
            await sb.evaluate_js(script)
            assert not await guard.consume(sb, pending, "a"), name
            assert not posts
            print("PASS stopped", name)
            await sb.navigate(url)
        pending = await stage()
        await sb.navigate(url)
        assert not await guard.consume(sb, pending, "a")
        print("PASS stopped reloaded document")
        pending = await stage()
        original = sb.active_tab_id
        await sb.manage_tabs("new", url=url)
        await sb._wait_for_page_ready()
        assert sb.active_tab_id and sb.active_tab_id != original
        assert not await guard.consume(sb, pending, "a")
        await sb.manage_tabs("switch", target_id=original)
        assert not await guard.consume(sb, pending, "a")
        assert not await guard.consume(sb, await stage(), "different-chat")
        assert not posts
        print("PASS same URL in another tab, replay and different chat refused")

        async def decide(**kwargs):
            if posts:
                return {"content": json.dumps(dict(action="finish", answer="Ticket recorded"))}
            target = next(e for e in sb.indexed_elements if e.get("text") == "Submit")
            return {"content": json.dumps(dict(action="click", index=target["index"]))}

        llm.llm_service.chat_completion = decide
        goal = "Submit this test ticket."
        from app.agent.researcher import AgenticResearcher
        from app.services import activity, resources
        activity.origin.set("chat:"+storage.create_session()["id"])
        researcher = AgenticResearcher()

        async def approve():
            async for _ in researcher._stream_browser_mission(goal, url, False, 5, False):
                pass
            result = sb.latest_mission
            assert result["status"] == "needs_confirmation", (result["status"], result.get("final_answer"))
            pending = sb.pending_submit
            assert pending["approval_token"] and not posts
            request = researcher._mission_request("go ahead", {})
            assert request and request.get("approval") is pending
            return request

        delays=[]
        for change in ("edit", "inert", "none"):
            request = await approve()
            if change == "edit":
                await sb.evaluate_js("document.querySelector('input').value='Edited'")
            elif change == "inert":
                await sb.evaluate_js("document.forms[0].onsubmit = () => false")
            queued=resources.acquire("browser","chat:waiting")
            assert not queued["granted"]
            events = [e async for e in researcher._stream_browser_mission(**request, user_request="go ahead")]
            assert request["approval"]["approval_token"] not in str(events)
            assert not await guard.consume(sb, request["approval"], "")
            state,=resources.status("browser")
            if [h["id"] for h in state["holders"]]!=[queued["claim_id"]]:
                delays.append(change)
                resources.release_holder(activity.origin.get())
            resources.release(queued["claim_id"])
            result = sb.latest_mission
            if change != "none":
                assert not posts and result["status"] == "needs_input", (change, result.get("final_answer"))
                print("PASS chat stopped", change, result["final_answer"][:90])
            else:
                assert posts == [("/store", b"topic=Sample&order=001")], (posts, result.get("final_answer"))
                assert result["status"] == "completed", result.get("final_answer")
                print("PASS original form accepted once", result["status"])
        assert not delays, f"Waiting chat still blocked after approval: {delays}"
        print("PASS queued chat gets the browser immediately after each approval attempt")
    finally:
        sb.close()
        server.shutdown()
        server.server_close()


if __name__ == "__main__":
    asyncio.run(run())
