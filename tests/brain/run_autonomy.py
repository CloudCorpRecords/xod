"""Offline outcome benchmark. Real SQLite, workers, filesystem and Chrome.
Run in a fresh process. No user accounts or external mutations. Model calls disabled.
"""
import asyncio
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import socket
import sys
import tempfile
import threading
import time
from unittest.mock import AsyncMock, patch

tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
root = Path(tmp.name)
os.environ.update(XOD_DATA_DIR=str(root), XOD_NO_UPDATE_CHECK="1", XOD_SPEECH="off",
                  PYTHON_KEYRING_BACKEND="keyring.backends.null.Keyring")
sys.path.insert(0, os.getenv("XOD_BENCH_BACKEND", str(Path(__file__).resolve().parents[2])))
from app import paths
assert paths.DATA_DIR == root.resolve()
paths.DEV_ENV_PATH = root / "absent.env"
from app.services import (browser_choice as B, chat_work as C, missions as M,
                          longform_context as L, outcomes as O, storage, user_memory as U,
                          watch_cache as cache, web_watch as W, web_research as R, workers, llm)
from app.agent.tools import execute_tool

results = []


def passed(group, task):
    results.append(dict(group=group, task=task))
    print("PASS", len(results), group, task, flush=True)


async def files():
    async def run(tool, **args):
        return await execute_tool(tool, args, active_workspace_path=str(root))

    folder = root / "ship" / "reports"
    result = await run("fs_create_folder", name="ship/reports")
    assert result["outcome"] == O.CONFIRMED and folder.is_dir(), result
    passed("disk", "Prepare a nested reports folder")
    for name, body, task in [
        ("orders.csv", "sku,units\nrose,45", "Export order counts"),
        ("status.json", '{"ready": true}', "Save release status as JSON"),
        ("handoff.md", "# Handoff\nCheck pumps", "Write shift handoff notes"),
        ("addresses.txt", "Zürich 東京", "Preserve multilingual addresses")]:
        result = await run("fs_write_workspace_file", filepath=name, content=body)
        assert result.get("outcome") == O.CONFIRMED and (root/name).read_text(encoding="utf8") == body, result
        passed("disk", task)
    for name, old, new, task in [
        ("orders.csv","45","47","Correct inventory"),
        ("status.json","true","false","Reverse a release decision"),
        ("handoff.md","pumps","tanks","Change inspection target")]:
        result = await run("computer_edit_file", filepath=name, target_content=old, replacement_content=new)
        assert result.get("outcome") == O.CONFIRMED and new in (root/name).read_text(), result
        passed("disk", task)
    res = O.settle("bench", "computer_write_file", {"filepath":str(root/"orders.csv"),"content":"wrong"}, {"success":True})
    assert res["outcome"] == O.FAILED and not res["success"]
    passed("disk", "Catch an export that claimed success but contains the wrong data")
    res = O.settle("bench","computer_edit_file",{"filepath":str(root/"orders.csv")},{"verified_on_disk":True,"sha256":"0"*64})
    assert res["outcome"] == O.UNKNOWN and O.guard("bench","computer_edit_file",{"filepath":str(root/"orders.csv")})["success"] is False
    passed("disk", "Block duplicate edits when the recorded checksum is stale")


async def fleet():
    for i, (topic, unit, direction) in enumerate([
        ("warranty","years","longer"), ("shipping","days","shorter"),
        ("battery life","hours","longer"), ("package weight","grams","lighter"),
        ("rental price","dollars","lower"), ("training","weeks","longer"),
        ("commute","minutes","shorter"), ("capacity","units","larger"),
        ("route length","miles","shorter"), ("support window","months","longer")]):
        names = [f"west{i}.md", f"east{i}.md"]
        for name, vendor, amount in zip(names, ["Atlas","Cedar"], [4,9]):
            (root/name).write_text(f"{vendor} has a {topic} of {amount} {unit}.")
        goal = f"Check {names[0]} and {names[1]}. Which has the {direction} {topic}?"
        sid = storage.create_session()["id"]
        turn = storage.add_message(sid,"user",goal)["id"]
        route = C.classify(goal, str(root))
        assert route and route.get("files") == names, route
        with patch.object(M, "_spawn"):
            mid = C.start(sid,turn,goal,str(root),route)
        await asyncio.wait_for(M.runner.drive(mid), 45)
        status = C.sync(mid,sid)
        winner = "Atlas" if direction in ("shorter","lighter","lower") else "Cedar"
        assert status["state"] == "done" and ": "+winner+" (" in status["content"], status["content"][:600]
        parent = workers.list_workers(M.get_mission(mid)["subtasks"][0]["id"])[0]
        children = workers.list_workers(parent["id"])
        assert len(children)==2 and all(w["state"]=="done" for w in children)
        passed("fleet", goal)


async def memory():
    sid = storage.create_session()["id"]
    for topic, fact in [
        ("commute", "I prefer rail for my commute."), ("conference","The conference is in Denver."),
        ("onboarding", "My onboarding checklist starts with payroll."),
        ("portfolio","My portfolio includes a ceramics project."), ("accessibility","I need high contrast for accessibility.")]:
        old = storage.create_session()["id"]
        storage.add_message(old, "user", fact)
        storage.add_message(old, "assistant", topic+" fabricated")
        storage.add_message(old, "user", topic+" password is testonly")
        query = f"What did I say about {topic} in my previous chats?"
        note = U.requested_history(query,sid)
        assert fact in note and "fabricated" not in note and "testonly" not in note, note
        assert fact not in U.requested_history(query,old)
        assert not U.requested_history("Do not use previous chats for "+topic,sid)
        passed("recall",query)
    for name, state in [("computer_edit_file","UNKNOWN"),("fs_create_folder","FAILED"),
                        ("agent_mail_send","CONFIRMED"),("browser_interact","UNVERIFIED"),
                        ("fs_write_workspace_file","CONFIRMED")]:
        msgs = [dict(role="user",content="Prepare a report."),
                dict(role="assistant",content="",tool_calls=[dict(id="r",function=dict(name=name,arguments="{}"))]),
                dict(role="tool",tool_call_id="r",content=json.dumps(dict(outcome=state,body="do not echo me"))),
                dict(role="assistant",content="filler "*1500),dict(role="user",content="What remains?")]
        packed = await L.fit_budget(None,msgs,256)
        assert name+"="+state in str(packed) and "do not echo me" not in str(packed)
        assert sum(map(L._cost,packed))<=256 and packed[-1]==msgs[-1]
        passed("compact", f"Retain {state} for {name} after context reduction")


async def research():
    for i, (topic, fact) in enumerate([
        ("glass recycling","Glass recycling takes place on Mondays."),
        ("museum entry","Museum entry requires a timed ticket."),
        ("rail service","Rail service resumes at noon."),
        ("accessible parking","Accessible parking is in the south lot."),
        ("library returns","Library returns go in the lobby box."),
        ("grant deadline","The grant deadline is November 17."),
        ("course registration","Course registration needs a student ID."),
        ("bike rental","Bike rental includes helmets."),
        ("trail closure","The trail closure affects the eastern path."),
        ("campus shuttle","The campus shuttle stops at the plaza.")]):
        url = f"https://civic.example/page/{i}"
        page = dict(url=url, title=topic, paragraphs=[fact], links=[])
        observe = AsyncMock(side_effect=[ConnectionResetError(), page])
        with patch.object(W,"observe",observe), patch.object(R,"choose",AsyncMock(return_value={"passage":1})):
            row = await R.read(dict(urls=[url],research=topic), [], (1,url,0,None))
        assert observe.await_count == 2 and fact in R.excerpts(row) and row["score"]>0, row
        passed("research replay",topic+" after connection loss")



async def browser():
    from app.services.browser_sandbox import BrowserSandboxService
    from app.services.browser_run import run_browser_steps
    cases = [
        ("Find my inbox in Gmail", "gmail", "survey", "Customer satisfaction"),
        ("Search my email in Outlook", "outlook", "receipt", "Invoice 204"),
        ("Open my Google Sheets", "sheets", "budget", "Forecast Q3"),
        ("Check my Microsoft Teams messages", "teams", "launch", "Release review"),
        ("Find my GitLab issues", "gitlab", "regression", "Bug 348"),
        ("Check my Trello boards", "trello", "hiring", "Interview panel"),
        ("Open my Dropbox", "dropbox", "resume", "Developer CV"),
        ("Check my Asana projects", "asana", "onboarding", "Equipment list"),
        ("Open my Figma projects", "figma", "prototype", "Checkout redesign"),
        ("Search my OneDrive", "onedrive", "travel", "Boarding pass")]
    class Handler(BaseHTTPRequestHandler):
        def handle(self):
            try:
                super().handle()
            except ConnectionResetError:
                pass  # Chrome closed a speculative connection.

        def log_message(self, *args):
            pass

        def do_GET(self):
            if not self.path[1:].isdigit():
                self.send_error(404)
                return
            _, site, key, answer = cases[int(self.path[1:])]
            self.send_response(200)
            self.send_header("Content-Type","text/html")
            self.end_headers()
            self.wfile.write(f"""<title>{site}</title><main><input id="query">
                <button id="find" onclick="document.querySelector('output').textContent =
                document.querySelector('input').value === '{key}' ? '{answer}' : 'No results'">
                Search</button><output>Waiting</output></main>""".encode())

    with ThreadingHTTPServer(("127.0.0.1",0), Handler) as server:
        threading.Thread(target=server.serve_forever,daemon=True).start()
        async with cache.profile() as profile:
            with socket.socket() as sock:
                sock.bind(("127.0.0.1",0))
                port = sock.getsockname()[1]
            sb = BrowserSandboxService(port=port,data_dir=profile,fresh_profile=True)
            sb.headless = True
            try:
                for i,(goal,site,key,answer) in enumerate(cases):
                    assert B.goal_site(goal)==site and B.needs_session(goal,site), (goal,B.goal_site(goal))
                    dest = B.destination(site)
                    tabs = [dict(type="page",id="bad",url="https://wrong.example"),
                            dict(type="page",id="good",url=dest[0])]
                    assert B.best_tabs(dest,tabs)==(2,tabs[1:])
                    url = f"http://127.0.0.1:{server.server_port}/{i}"
                    opened = await sb.find_or_open_site_tab(url, False)
                    assert opened.get("success"),opened
                    await sb._wait_for_page_ready()
                    steps = [dict(action="type",selector="#query",text=key),
                             dict(action="click",target="#find",expect={"text_contains":answer}),
                             dict(action="extract",name="match")]
                    rec = await run_browser_steps(sb,steps,owner=sb.session_id,max_recoveries=0)
                    assert rec["status"]=="completed" and answer in rec["extracts"]["match"],str(rec)[:1100]
                    passed("Chrome fixture",goal+" for "+key)
            finally:
                await asyncio.to_thread(sb.close)
                server.shutdown()



async def safeguards():
    # When an owner dies, settle the original dispatch without replaying it.
    args = {"folder_path":str(root/"recovered")}
    origin = "task:directory"
    ticket, failure = O.reserve(origin,"fs_create_folder",args)
    assert ticket and not failure
    (root/"recovered").mkdir()
    with patch("psutil.pid_exists", return_value=False):
        assert not O.recover_dispatches(origin)
    assert O.guard(origin,"fs_create_folder",args)["already_done"]
    (root/"recovered").rmdir()
    assert O.guard(origin,"fs_create_folder",args)["outcome"]==O.UNKNOWN

    goal = "Compare pricing for Trello, Asana and Notion."
    sid = storage.create_session()["id"]
    turn = storage.add_message(sid,"user",goal)["id"]
    route = C.classify(goal)
    assert route
    with patch.object(M,"_spawn"):
        mid = C.start(sid,turn,goal,None,route)
    plan = await C.plan_for(M.get_mission(mid),None)
    assert len(plan["subtasks"][0]["delegate"])==3
    assert not C.public_briefs("Compare pricing for my account and Slack")
    assert not C.public_briefs("Compare pricing for Asana and Slack then submit")
    async def discover(query):
        return ["https://www."+query.split()[0].lower()+".org/"]

    async def observe(url, research):
        assert research
        if url.endswith("pricing"):
            return dict(url=url,title="Pricing",bodyText=["Pricing starts at $5 per month."],links=[])
        return dict(url=url,title="Home",links=[["https://wrong.example/pricing","Pricing"],
                                                [url+"pricing","Pricing"]])
    with patch.object(R,"discover",discover), patch.object(W,"observe",observe), \
            patch.object(llm.llm_service,"chat_completion",AsyncMock(return_value={"content":"All three start at $5."})):
        await asyncio.wait_for(M.runner.drive(mid),30)
        info = C.sync(mid,sid)
        assert info["state"]=="done" and all(f"www.{name}.org/pricing" in info["content"]
                 for name in ("trello","asana","notion")) and "wrong.example" not in info["content"], info
    with patch.object(U,"load",return_value={"settings":{"recall":False}}):
        assert not U.requested_history("Find commute in previous chats",sid)
    with patch.object(U,"load",return_value={"settings":{},"cleared_at":time.time()+10}):
        assert not U.requested_history("Find commute in previous chats",sid)

    expired, active, recent = [cache._new() for _ in range(3)]
    for folder in (expired,active):
        marker = folder/"owner.json"
        data = json.loads(marker.read_text())
        data["at"] -= 90000
        if folder == expired:
            data["birth"] -= 100
        marker.write_text(json.dumps(data))
    unmarked = cache.ROOT/("a"*32)
    unmarked.mkdir()
    assert cache.sweep()==1 and not expired.exists()
    assert active.exists() and recent.exists() and unmarked.exists()
    for folder in (active,recent):
        assert cache._remove(folder)
    open_count = peak = 0
    async def visit():
        nonlocal open_count, peak
        async with cache.profile():
            open_count += 1
            peak = max(peak, open_count)
            await asyncio.sleep(.05)
            open_count -= 1
    await asyncio.gather(*(visit() for _ in range(7)))
    assert peak <= 3 and open_count==0
    with patch.object(cache.shutil,"disk_usage",return_value=type("Disk",(),{"free":100})):
        try:
            cache._new()
        except ValueError:
            pass
        else:
            raise AssertionError("low disk check missed")
    print("Verified restart, public delegation plan, memory controls, stale cleanup and resource limits")


async def main():
    storage.init_db()
    with patch.object(llm.llm_service,"chat_completion",side_effect=AssertionError("unexpected inference")):
        await files()
        await fleet()
        await memory()
        await research()
        await safeguards()
        await browser()
    assert len(results)==50
    print(json.dumps(results))


if __name__=="__main__":
    asyncio.run(main())
