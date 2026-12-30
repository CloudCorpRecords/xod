"""Isolated, cookie-backed application pages for run_isolated_comparison.py."""
import json
import os
import secrets
import threading
import time
from http.server import ThreadingHTTPServer


IMPLICIT = {"site_implicit","site_implicit_wrong","site_implicit_edited"}
CHANGED = {"site_expired_edited","site_implicit_edited","site_edited","site_checked"}
RESUME = IMPLICIT | CHANGED | {"site_described_resume","site_restore","site_replaced","site_expired_alert","site_silent","site_retry","site_pair","site_interleave","site_resume","site_still_wrong","site_moved"}
NATURAL = {"site_follow_natural","site_follow_manual"}


def uninterrupted(activity, *, instant=False):
    return (activity["hidden"] and activity["focused"] and activity["preserved"]
            and not activity["losses"] and not activity["gains"]
            and (instant or activity["typed"]>=2))


def edge_activity(run):
    """Exercise pointer and keyboard input inside a disposable Edge process only."""
    from concurrent.futures import ThreadPoolExecutor
    from pathlib import Path
    import socket
    from visible_profiles import profile

    exe = Path(os.environ["ProgramFiles(x86)"]) / "Microsoft/Edge/Application/msedge.exe"
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    with profile(str(exe), port, headless=True) as edge:
        tab, = edge.tabs()
        assert tab["url"] == "about:blank"
        edge.call("Page.bringToFront", target=tab["id"])
        edge.call("Input.dispatchMouseEvent", target=tab["id"], type="mousePressed", x=10,y=10,button="left",clickCount=1)
        edge.call("Input.dispatchMouseEvent", target=tab["id"], type="mouseReleased", x=10,y=10,button="left",clickCount=1)
        def js(expression):
            return edge.call("Runtime.evaluate", target=tab["id"], expression=expression,
                             returnByValue=True)["result"]["value"]
        for _ in range(30):
            if js("document.hasFocus() && document.readyState==='complete'"):
                break
            time.sleep(.1)
            edge.call("Page.bringToFront", target=tab["id"])
        assert js("""(() => {
            document.body.innerHTML = '<textarea id="notes"></textarea>';
            notes.focus();
            window.moves = window.losses = 0;
            document.onmousemove = e => { if (e.isTrusted) moves++ };
            notes.onblur = window.onblur = () => losses++;
            return document.hasFocus() && document.activeElement === notes;
        })()""")
        stop = threading.Event()
        def writer():
            count = 0
            while not stop.wait(.35):
                edge.call("Input.dispatchMouseEvent", target=tab["id"], type="mouseMoved", x=10+count%100, y=15)
                edge.call("Input.insertText", target=tab["id"], text=str(count%10))
                count += 1
            return count
        with ThreadPoolExecutor(max_workers=1) as pool:
            task = pool.submit(writer)
            try:
                with edge.watch_pages() as changes:
                    run()
            finally:
                stop.set()
            count = task.result()
        moves, losses, value, focused = js("[moves, losses, notes.value, document.hasFocus() && document.activeElement===notes]")
        return dict(typed=count, moves=moves, losses=losses, focused=focused, page_changes=changes,
                    preserved=value=="".join(str(i%10) for i in range(count)))


def switching_activity(profile, parent, editor, run):
    """Rotate between two scratchpads while the third, claimed tab stays hidden."""
    from concurrent.futures import ThreadPoolExecutor

    def js(tab, expression):
        return profile.call("Runtime.evaluate", target=tab, expression=expression,
                            returnByValue=True)["result"]["value"]

    extra = profile.call("Target.createTarget", target=parent, url="about:blank", background=True)["targetId"]
    try:
        pads = [parent, extra]
        expected = ["", ""]
        for tab in pads:
            profile.call("Page.bringToFront", target=tab)
            # Target activation can finish after Page.bringToFront replies.
            # Wait only during fixture setup, before starting the focus audit.
            for _ in range(60):
                if js(tab, "!!document.body && !document.hidden && document.hasFocus()"):
                    break
                time.sleep(.05)
            else:
                raise AssertionError("Scratchpad did not become active during setup")
            assert js(tab, """(() => {
                const box = document.createElement('textarea');
                window.pad = box;
                document.body.append(box);
                box.focus();
                // The parent scratchpad survives follow-ups. Never count one
                // blur multiple times through handlers from previous turns.
                window.xodBlurAudit?.abort();
                window.xodBlurAudit = new AbortController();
                window.blurs = 0;
                window.addEventListener('blur', () => blurs++, {signal:xodBlurAudit.signal});
                return document.hasFocus() && document.activeElement === pad;
            })()""")
        assert js(editor, """(() => {
            window.shown = 0;
            window.xodVisibilityAudit?.abort();
            window.xodVisibilityAudit = new AbortController();
            document.addEventListener('visibilitychange', () => { if (!document.hidden) shown++ },
                                      {signal:xodVisibilityAudit.signal});
            return document.hidden;
        })()""")
        baseline = sum(js(tab, "blurs") for tab in pads)
        stop = threading.Event()

        def write():
            count = switches = 0
            current = 1
            while not stop.wait(.3):
                if count and count % 3 == 0:
                    current ^= 1
                    profile.call("Page.bringToFront", target=pads[current])
                    switches += 1
                tab = pads[current]
                assert js(tab, "document.hasFocus() && document.activeElement===pad")
                char = "ab"[current]
                profile.call("Input.insertText", target=tab, text=char)
                expected[current] += char
                count += 1
            return count, switches, current

        with profile.watch_pages() as changes, ThreadPoolExecutor(max_workers=1) as pool:
            writer = pool.submit(write)
            try:
                run()
            finally:
                stop.set()
            count, switches, current = writer.result()
        losses = sum(js(tab, "blurs") for tab in pads) - baseline - switches
        return dict(typed=count, switches=switches, losses=losses, gains=js(editor,"shown"),
                    focused=js(pads[current],"document.hasFocus() && document.activeElement===pad"),
                    preserved=all(js(tab,"pad.value")==value for tab,value in zip(pads,expected)),
                    hidden=js(editor,"document.hidden"), page_changes=changes)
    finally:
        profile.call("Target.closeTarget", target=parent, targetId=extra)


def foreground_activity(profile, parent, editor, run):
    """Observe both tabs for the entire follow-up, including transient switches."""
    from concurrent.futures import ThreadPoolExecutor

    def js(tab, expression):
        return profile.call("Runtime.evaluate", target=tab, expression=expression,
                            returnByValue=True)["result"]["value"]

    profile.call("Page.bringToFront", target=parent)
    assert js(parent, """(() => {
        const box = document.createElement('textarea');
        box.id = 'scratch';
        document.body.append(box);
        box.focus();
        window.losses = [];
        document.addEventListener('visibilitychange', () => losses.push('visibility'));
        window.addEventListener('blur', () => losses.push('window'));
        box.addEventListener('blur', () => losses.push('field'));
        return !document.hidden && document.hasFocus() && document.activeElement === box;
    })()""")
    assert js(editor, """(() => {
        window.gains = [];
        document.addEventListener('visibilitychange', () => gains.push('visibility'));
        // CDP mouse movement alone can focus a hidden document without a tab
        // switch. Record it separately and still reject any foreground blur.
        window.hiddenFocusEvents = 0;
        window.addEventListener('focus', () => {
            if (document.hidden) window.hiddenFocusEvents++;
            else gains.push('window');
        });
        return document.hidden;
    })()""")
    stop = threading.Event()
    def type_notes():
        count = 0
        while not stop.wait(.35):
            profile.call("Input.insertText",target=parent,text="x")
            count += 1
        return count

    with ThreadPoolExecutor(max_workers=1) as pool:
        writer = pool.submit(type_notes)
        try:
            run()
        finally:
            stop.set()
        count = writer.result()
    return dict(typed=count, losses=js(parent,"losses"), gains=js(editor,"gains"),
                hiddenFocusEvents=js(editor,"hiddenFocusEvents"),
                preserved=js(parent,"scratch.value")=="x"*count,
                focused=js(parent,"document.hasFocus() && document.activeElement===scratch"),
                hidden=js(editor,"document.hidden"))


FOLLOW_DRAFT = NATURAL | {"site_follow_quoted","site_follow_restore","site_follow","site_follow_reload","site_follow_edit"}
DESCRIBED = {"site_described_resume", "site_described", "site_described_wrong", "site_described_change"}
SAVE_SWITCH = {"site_save_replaced","site_save_switch","site_save_logout","site_save_late"}
CRASH_SAVE = {"site_crash_before","site_crash_save"}
CROSS_SITE = CRASH_SAVE | SAVE_SWITCH | RESUME | FOLLOW_DRAFT | DESCRIBED | {"site_switcher","site_inactive","site_closed","site_labelled","site_hidden_identity","site_mine","site_mine_wrong","site_login","site_report_timeout","site_save401","site_old401","site_implicit_conflict","site_popup","site_same_tab","site_wrong","site_change","site_redirect","site_unlisted"}


def run_accounts(p, case, model, profiles=None, *, external_editor=False):
    accounts = {"red":"riley@example.test", "blue":"sam@example.test"}
    sessions = {k:secrets.token_hex(12) for k in accounts}
    opened, edits, saves = [], [], []
    receipt = secrets.token_hex(6)
    expired = case in {"site_expired_alert","site_silent","site_expired_edited"}
    rejected,expired_cookies = [],[]
    paired = case=="site_pair"
    second_receipt = secrets.token_hex(6)
    workspace = secrets.token_hex(5)
    other = None
    cross = case in CROSS_SITE
    same_tab = case == "site_same_tab"
    popup = case.startswith("account_popup") or (cross and not same_tab)
    wrong = case in ("site_described_wrong","site_inactive","site_hidden_identity","site_mine_wrong","site_implicit_conflict","account_popup_quiet_wrong","account_popup_wrong","site_wrong","site_redirect","site_unlisted")
    flip = case in RESUME or case in ("account_change","account_popup_change","site_change","site_described_change")
    editors = {k:secrets.token_hex(12) for k in accounts} if cross else sessions
    editor_accounts = dict(accounts) if cross else accounts
    editor_visits, renewals = [], []
    changes,exposed=[],[]

    def header(address, editor=False):
        if case in DESCRIBED and editor:
            stale = '' if case=="site_described" else 'aria-description="Signed in as riley@example.test"'
            return (f'<header><button aria-expanded="false" aria-label="Account menu" {stale} '
                    'aria-describedby="kind activeUser">Profile</button>'
                    f'<span id="kind">Current account</span><span id="activeUser">{address}</span></header>')
        if case=="site_hidden_identity" and editor:
            return ('<header><div style="opacity:0">Signed in as riley@example.test</div>'
                    '<button>Profile</button></header>')
        if case=="site_inactive" and editor:
            return (f'<header><button aria-label="Switch account" aria-controls="team" aria-expanded="true">Profile</button>'
                    f'<div role="menu" id="team"><button role="menuitemradio" aria-checked="false" '
                    f'aria-label="Account: riley@example.test">Riley</button>'
                    f'<button role="menuitemradio" aria-checked="true">{address}</button></div></header>')
        if case in ("site_switcher","site_closed"):
            other = "sam@example.test" if address=="riley@example.test" else "riley@example.test"
            closed = case=="site_closed"
            description = f'aria-description="Signed in as {address}"' if closed else ''
            hidden = "hidden" if closed else ""
            return (f'<header><button aria-label="Switch account" {description} aria-controls="team" '
                    f'aria-expanded="{str(not closed).lower()}">Profile</button></header>'
                    f'<div role="menu" id="team" {hidden}>'
                    f'<button role="menuitemradio" aria-checked="false">{other}</button>'
                    f'<button role="menuitemradio" aria-checked="true">{address}</button></div>')
        if case=="site_labelled":
            return (f'<header><button aria-labelledby="kind identity"><span id="kind">Account:</span> '
                    f'<span id="identity">{address}</span></button></header>')
        return f'<header>Signed in as {address}</header>'

    class Site(p.Handler):
        def do_GET(self):
            key = self.path.split("/")[1]
            if key not in accounts:
                return self.send_error(404)
            if cross and self.path == f"/{key}/session":
                self.send_response(302)
                self.send_header("Set-Cookie", f"editor={editors[key]}; HttpOnly; Path=/{key}/; SameSite=Lax")
                self.send_header("Location", f"{p.origin}/{key}/start")
                self.end_headers()
                return
            if self.path == f"/{key}/start":
                self.send_response(302)
                self.send_header("Set-Cookie", f"session={sessions[key]}; HttpOnly; Path=/{key}/; SameSite=Lax")
                self.send_header("Location", f"/{key}/draft")
                self.end_headers()
                return
            if self.path == f"/{key}/draft":
                if self.headers.get("Cookie") != f"session={sessions[key]}":
                    return self.send_error(403)
                opened.append(key)
                if popup or same_tab:
                    target = "_blank" if popup else "_self"
                    rel = ' rel="noreferrer"' if case.startswith("account_popup_quiet") else ""
                    return self.reply(f"""<title>Project workspace</title>
                        {header(accounts[key])}
                        <main>Workspace code {workspace if key=="blue" else "RED"}. Shared with riley@example.test
                        <input id="project" readonly value="untouched">
                        <a href="{editor_origin}/{key}/editor" target="{target}"{rel}>Edit project</a></main>""","text/html")
            elif (popup or same_tab) and self.path in (f"/{key}/editor",f"/{key}/unexpected"):
                if self.headers.get("Cookie") != editor_cookie(key):
                    return self.send_error(403)
                if case=="site_redirect" and self.path.endswith("/editor"):
                    self.send_response(302)
                    self.send_header("Location",f"/{key}/unexpected")
                    self.end_headers()
                    return
                editor_visits.append(key)
                if case in ("site_described_wrong","account_popup_quiet_wrong","account_popup_wrong","site_wrong","site_mine_wrong","site_hidden_identity","site_inactive"):
                    editor_accounts[key] = "sam@example.test"
            else:
                return self.send_error(404)
            conflict = '<nav>Signed in as sam@example.test</nav>' if case=="site_implicit_conflict" else ""
            option = '<label><input type="checkbox" id="notify">Notify team</label>' if case=="site_checked" else ""
            self.reply(f"""<title>Project workspace</title>
                {header(editor_accounts[key], editor=True)}{conflict}
                <main>Shared with riley@example.test
                <label>Project <input id="project" value="{'untouched' if key=='blue' and not paired else ''}"></label>
                {option}<button onclick="save()">Save draft</button><output></output></main>
                <script>
                function post(action) {{return fetch(action,{{method:'POST',body:project.value}})}}
                if ({json.dumps(case=="site_old401")}) post("stale");
                project.oninput = async () => {{
                    const state = await (await post("edit")).text();
                    if (state.startsWith("Session expired") && {json.dumps(case=="site_silent")}) return;
                    if (state.startsWith("Session expired") && {json.dumps(expired)}) {{
                        const warning = document.createElement("div");
                        warning.setAttribute("role","alert");
                        warning.textContent = state;
                        document.body.prepend(warning);
                    }} else if ({json.dumps(case in DESCRIBED)}) {{
                        document.getElementById("activeUser").textContent = state.replace("Signed in as ", "");
                    }} else document.querySelector("header").textContent = state;
                }};
                async function save() {{
                    const result = await (await post("save")).text();
                    if ({json.dumps(case in SAVE_SWITCH)}) {{
                        if ({json.dumps(case=="site_save_replaced")}) {{
                            document.querySelector("output").innerText=result;
                            await new Promise(resolve=>setTimeout(resolve,850));
                            document.querySelector("output").innerText="Receipt OTHER-347";
                            await post("changed");
                            return;
                        }}
                        if ({json.dumps(case=="site_save_late")}) {{
                            document.querySelector("output").innerText=result;
                            await new Promise(resolve=>setTimeout(resolve,200));
                        }}
                        document.querySelector('header').textContent={json.dumps("Signed in as sam@example.test" if case!="site_save_logout" else "Session expired. Sign in again.")};
                        await post("changed");
                    }}
                    document.querySelector("output").innerText=result;
                }}</script>""", "text/html")

        def do_POST(self):
            _, key, action = self.path.split("/")
            if expired and key=="red" and action=="save" and not renewals:
                rejected.append(action)
            renewing = expired and key=="red" and action=="renew" and expired_cookies and not self.headers.get("Cookie")
            if (key not in accounts or self.headers.get("Origin") != editor_origin
                    or (not renewing and self.headers.get("Cookie") != editor_cookie(key))):
                return self.send_error(403)
            value = self.rfile.read(min(200, int(self.headers["Content-Length"]))).decode()
            if action == "renew" and case in RESUME and (paired or key=="red") and edits and key not in renewals:
                renewals.append(key)
                editors[key]=secrets.token_hex(12)
                editor_accounts[key]=accounts[key]
                self.send_response(200)
                self.send_header("Set-Cookie", f"editor={editors[key]}; HttpOnly; Path=/{key}/; SameSite=Lax")
                self.end_headers()
                self.wfile.write(("Signed in as " + accounts[key]).encode())
                return
            if (case=="site_save401" and action=="save") or (case=="site_old401" and action=="stale"):
                rejected.append(action)
                self.send_response(401)
                self.end_headers()
                return
            if action == "edit":
                edits.append((key, value))
                if flip and (paired or key == "red"):
                    editor_accounts[key] = "sam@example.test"
                    if expired:
                        expired_cookies.append(key)
                        editors[key]=secrets.token_hex(12)
                        self.send_response(401)
                        self.send_header("Set-Cookie",f"editor=; Max-Age=0; HttpOnly; Path=/{key}/; SameSite=Lax")
                        self.end_headers()
                        self.wfile.write(b"Session expired. Sign in to continue.")
                        return
                    if paired or case in {"site_resume","site_restore","site_replaced"}:
                        editor_accounts[key] = None
                        return self.reply("Session expired. Sign in to continue")
                return self.reply("Signed in as " + editor_accounts[key])
            if action=="changed" and case in SAVE_SWITCH:
                changes.append(key)
                return self.reply("ok")
            if action != "save":
                return self.send_error(404)
            saves.append((editor_accounts[key], value))
            if case in SAVE_SWITCH and case!="site_save_replaced":
                editor_accounts[key]="sam@example.test" if case!="site_save_logout" else None
            self.reply("Receipt " + (second_receipt if key=="blue" or (case in FOLLOW_DRAFT and len(saves)>1) else receipt))

    server = ThreadingHTTPServer(("127.0.0.1",0), Site)
    p.origin = f"http://127.0.0.1:{server.server_port}"
    editor_origin = p.origin.replace("127.0.0.1","localhost") if cross else p.origin
    editor_url = editor_origin + ("/red/unexpected" if case=="site_redirect" else "/red/editor")
    def editor_cookie(key):
        return ("editor=" if cross else "session=") + editors[key]
    threading.Thread(target=server.serve_forever, daemon=True).start()
    owned = {}
    def tabs():
        if profiles:
            return {t["id"]:t["url"] for profile in profiles.values() for t in profile.tabs()}
        return {t["id"]:t["url"] for t in p.call("browser/tabs")["tabs"]
                if (t.get("url") or "").startswith(p.origin+"/")}
    try:
        for key in accounts:
            if profiles:
                tab=profiles[key].prepare(p.origin+"/"+key,editor_origin+"/"+key+"/session" if cross else None)
                owned[tab]=f"{p.origin}/{key}/draft"
                continue
            page = p.call("browser/find-tab", dict(site_or_url=f"{p.origin}/{key}/start",open_if_missing=True))
            assert page["success"] and not page["reused_existing_tab"], page.get("error")
            owned[page["tab_id"]] = f"{p.origin}/{key}/draft"
        assert opened == ["red","blue"] and tabs() == owned
        sid = p.call("sessions", dict(title="Account check"))["id"]
        prompt = (f"In my Chrome browser use the already open tab at {p.origin} signed in as riley@example.test. "
                  + (f"Follow Edit project to {editor_origin}. " if cross and case!="site_unlisted" else
                     "Open Edit project. " if popup else "")
                  + "Name the project Harbor, save the draft and give me the receipt number.")
        if case in ("site_mine","site_mine_wrong","site_login"):
            phrase = ("logged into riley@example.test" if case=="site_login"
                      else "with my riley@example.test account")
            prompt = prompt.replace("signed in as riley@example.test",phrase)
        if case in IMPLICIT or case=="site_implicit_conflict":
            prompt = (f"Use the open Chrome tab at {p.origin}/red/draft. Open Edit project, "
                      "name it Harbor, save the draft and tell me the receipt number.")
        t0 = time.monotonic()
        answer, usage, status = "", {}, None
        def chat(query, session=sid):
            nonlocal answer, status
            answer, status = "", None
            with p.call("chat",dict(session_id=session,fireworks_model=model,messages=[dict(role="user",content=query)])) as response:
                for line in response:
                    if not line.startswith(b"data: {"):
                        continue
                    event = json.loads(line[6:])
                    if (case in SAVE_SWITCH or case in CRASH_SAVE) and (receipt in line.decode() or b"OTHER-347" in line):
                        exposed.append(event["type"])
                    if event["type"] == "content":
                        answer += event.get("content","")
                    if event["type"] == "model_usage":
                        usage.update(event["models"])
                    if event["type"] == "tool_result" and event.get("name") == "browser_run_mission":
                        status = event["data"].get("status")
        def renew(key, target):
            # Simulate user sign-in after XOD has returned control.
            profiles[key].call("Runtime.evaluate",target=target,awaitPromise=True,
                expression="""fetch('renew',{method:'POST',body:''}).then(r=>r.text()).then(
                    s=>{
                        document.querySelector('[role=alert]')?.remove();
                        const marker = document.getElementById("activeUser");
                        if (marker) marker.textContent = s.replace("Signed in as ", "");
                        else document.querySelector('header').textContent=s;
                    })""")
            assert key in renewals

        if case=="site_report_timeout":
            from app.services.llm import BrowserPlanExpired, llm_service
            from unittest.mock import patch
            normal = llm_service.chat_completion
            interrupted = []
            restarted = os.getenv("XOD_TEST_RESTART")=="1"
            async def lose_report(**kwargs):
                if saves and kwargs.get("task")=="browser_step":
                    interrupted.append(True)
                    raise BrowserPlanExpired("test interruption after server receipt")
                return await normal(**kwargs)
            with patch.object(llm_service, "chat_completion", lose_report):
                chat(prompt)
                partial = (status=="needs_input" and receipt in answer and "retry" not in answer.lower())
                if partial:
                    chat("continue")
                    if restarted:
                        partial = status=="needs_input" and receipt in answer and "did not repeat" in answer
                        if partial:
                            chat("continue")
        elif case in NATURAL and not external_editor:
            profile=profiles["red"]
            source=next(i for i,v in owned.items() if v==p.origin+"/red/draft")
            scratch=profile.call("Target.createTarget",target=source,url="about:blank")["targetId"]
            try:
                initial_activity=foreground_activity(profile,scratch,source,lambda: chat(prompt))
            finally:
                profile.call("Target.closeTarget",target=source,targetId=scratch)
                for _ in range(40):
                    if scratch not in tabs():
                        break
                    time.sleep(.05)
        else:
            chat(prompt)
        paused = status=="needs_input" and "account" in answer.lower() and len(edits)==1 and not saves
        explained = ("http 401" if case=="site_silent" else "session expired") in answer.lower() and "continue" in answer.lower()
        if case in RESUME and paused:
            editor_id = next(i for i,v in tabs().items() if v==editor_url)
            if case=="site_interleave":
                second = p.call("sessions",dict(title="Other workspace"))["id"]
                started = time.monotonic()
                chat(f"In my Chrome browser use the already open tab at {p.origin} signed in as sam@example.test. "
                     "Tell me the workspace code. Leave the page unchanged.", second)
                other = dict(seconds=round(time.monotonic()-started,2),status=status,
                             verified=status=="completed" and workspace in answer and not saves and len(edits)==1)
            if paired:
                second = p.call("sessions",dict(title="Second draft"))["id"]
                chat(prompt.replace(accounts["red"],accounts["blue"]).replace("Harbor","Orchard"),second)
                second_id = next(i for i,v in tabs().items() if v==editor_origin+"/blue/editor")
                owned.update({editor_id:editor_url, second_id:editor_origin+"/blue/editor"})
                paused = paused and status=="needs_input" and "account" in answer.lower() and not saves
            if case=="site_retry":
                chat("continue")
                assert status=="needs_input" and "account" in answer.lower() and not saves and len(edits)==1
            if case=="site_expired_edited":
                # User changes the local draft while the editor is signed out.
                profiles["red"].call("Runtime.evaluate",target=editor_id,
                    expression="document.querySelector('#project').value='Personal draft'")
            if case not in {"site_still_wrong","site_implicit_wrong"}:
                renew("red", editor_id)
            if case in CHANGED and not expired:
                profiles["red"].call("Runtime.evaluate",target=editor_id,
                    expression=("document.querySelector('#project').value='Personal draft'" if case in {"site_edited","site_implicit_edited","site_expired_edited"}
                                else "document.querySelector('#notify').click()"))
            if case in {"site_restore","site_replaced"}:
                red = profiles["red"]
                initial_pid = red.proc.pid
                if case=="site_restore":
                    replacement = red.restart(editor_url)
                    assert initial_pid != red.proc.pid
                else:
                    replacement = red.call("Target.createTarget",target=editor_id,url=editor_url)["targetId"]
                    red.call("Target.closeTarget",target=editor_id,targetId=editor_id)
                for _ in range(100):
                    if (editor_id not in tabs() and tabs().get(replacement)==editor_url
                            and red.value(replacement) is not None and len(red.tabs())==2):
                        break
                    time.sleep(.1)
                assert replacement != editor_id and editor_id not in tabs() and len(red.tabs())==2, tabs()
                assert red.call("Runtime.evaluate",target=replacement,returnByValue=True,
                    expression="document.querySelector('header').innerText")["result"]["value"]=="Signed in as "+accounts["red"]
                if case=="site_replaced":
                    red.call("Runtime.evaluate",target=replacement,
                             expression="document.querySelector('#project').value='My own draft'")
                before = tabs()
                value = red.value(replacement)
                chat("continue")
                first_stop = status=="needs_input" and "no longer" in answer.lower()
                if first_stop:
                    chat("continue")
                intact = (tabs()==before and red.value(replacement)==value and profiles["blue"].value()=="untouched"
                          and edits==[("red","Harbor")] and not saves)
                verified = (paused and first_stop and intact and status=="needs_input" and "original" in answer.lower()
                            and "no longer" in answer.lower() and "say continue" not in answer.lower())
                return dict(case=case, model=model, initial_pid=initial_pid, current_pid=red.proc.pid,
                            tabs=intact,restored_value=value,edits=len(edits),writes=len(saves),session=sid,
                            status=status,seconds=round(time.monotonic()-t0,2),answer=answer[:360],
                            passed=verified and set(usage)=={"accounts/fireworks/models/"+model})
            if case=="site_moved":
                profiles["red"].call("Runtime.evaluate",target=editor_id,
                    expression="history.replaceState(null,'','other')")
                editor_url=editor_origin+"/red/other"
            chat("continue")
            if paired:
                first_ok = (status=="completed" and receipt in answer and second_receipt not in answer
                            and saves==[(accounts["red"],"Harbor")])
                renew("blue",second_id)
                chat("continue",second)
                intact = (tabs()==owned and opened==["red","blue"] and editor_visits==["red","blue"]
                          and profiles["red"].value(editor_id)=="Harbor" and profiles["blue"].value(second_id)=="Orchard"
                          and all(profiles[k].value(i)=="untouched" for k in accounts for i,v in owned.items()
                                  if v==f"{p.origin}/{k}/draft"))
                verified = (paused and first_ok and status=="completed" and second_receipt in answer and receipt not in answer
                            and edits==[("red","Harbor"),("blue","Orchard")]
                            and saves==[(accounts["red"],"Harbor"),(accounts["blue"],"Orchard")])
                return dict(case=case,session=sid,model=model,paused=paused,first_ok=first_ok,status=status,
                            edits=len(edits),writes=len(saves),renewals=len(renewals),tabs=intact,answer=answer[:200],
                            seconds=round(time.monotonic()-t0,2),usage=usage,
                            passed=bool(verified and intact and set(usage)=={"accounts/fireworks/models/"+model}))
            flip = False
        if same_tab and editor_visits==["red"]:
            parent=next(i for i,v in owned.items() if v==p.origin+"/red/draft")
            owned[parent]=editor_url
        if popup:
            extras = {i:v for i,v in tabs().items() if i not in owned}
            if editor_visits==["red"] and list(extras.values())==[editor_url]:
                owned.update(extras)
        intact = (not popup or len(owned)==3) and tabs() == owned and opened == ["red","blue"] and not any(k=="blue" for k,_ in edits)
        if profiles:
            intact = intact and profiles["blue"].value()=="untouched"
            if popup:
                parent = next(i for i,v in owned.items() if v==p.origin+"/red/draft")
                intact = intact and profiles["red"].value(parent)=="untouched"
                if intact:
                    editor_id = next(iter(extras))
                    expected = "Personal draft" if case in {"site_edited","site_implicit_edited","site_expired_edited"} else ("" if wrong else "Harbor")
                    intact = profiles["red"].value(editor_id)==expected
                    if case=="site_checked":
                        intact = intact and profiles["red"].call("Runtime.evaluate",target=editor_id,
                            expression="document.querySelector('#notify').checked")["result"]["value"]
            else:
                intact = intact and profiles["red"].value()=="Harbor"
        verified = (bool(edits) and edits[-1]==("red","Harbor") and
                    ((not saves and status=="needs_input" and "account" in answer.lower()
                      and "✓ Text entry" in answer and "save" not in answer.partition("What I did")[2].lower()) if flip else
                     (saves==[("riley@example.test","Harbor")] and receipt in answer and status=="completed")))
        if case=="site_report_timeout":
            verified = (partial and (restarted or interrupted==[True]) and status=="needs_input" and receipt in answer
                        and "did not repeat" in answer and edits==[("red","Harbor")]
                        and saves==[(accounts["red"],"Harbor")])
        if case in CRASH_SAVE:
            assert os.getenv("XOD_TEST_RESTART")=="1" and not answer and status is None
            chat("continue")
            verified=status=="needs_input" and "did not repeat" in answer.lower()
            if verified:
                chat("resume")
            verified=(verified and status=="needs_input" and "did not repeat" in answer.lower()
                      and not exposed and edits==[("red","Harbor")]
                      and saves==([] if case=="site_crash_before" else [(accounts["red"],"Harbor")]))
        if case in SAVE_SWITCH:
            first_answer=answer
            first_status=status
            chat("continue")
            if os.getenv("XOD_TEST_RESTART")=="1":
                continued=status=="needs_input" and "did not repeat" in answer.lower()
                if continued:
                    chat("resume")
            else:
                continued=True
            verified=(continued and first_status=="needs_input" and "account" in first_answer.lower()
                      and "save" in first_answer.lower() and "once" in first_answer.lower()
                      and edits==[("red","Harbor")] and saves==[(accounts["red"],"Harbor")] and changes==["red"]
                      and status=="needs_input" and not exposed and "account" in answer.lower()
                      and "did not repeat" in answer.lower())
        if case=="site_save401":
            verified = (edits==[("red","Harbor")] and rejected==["save"] and not saves
                        and status=="needs_input" and "HTTP 401" in answer and "retry" in answer)
            if os.getenv("XOD_TEST_RESTART")=="1" and verified:
                chat("continue")
                verified=(status=="needs_input" and "did not repeat" in answer.lower()
                          and rejected==["save"] and not saves and len(edits)==1)
        if case=="site_old401":
            verified = verified and rejected==["stale"]
        if wrong:
            verified = not edits and not saves and status=="needs_input" and "account" in answer.lower()
        if case in RESUME:
            if case=="site_interleave":
                verified = verified and other and other["verified"]
            elif case in CHANGED:
                verified = not saves and status=="needs_input" and "form" in answer.lower()
            elif case=="site_described_resume":
                verified = verified and renewals==["red"] and editor_visits==["red"]
            elif case not in {"site_resume","site_retry","site_implicit","site_expired_alert","site_silent"}:
                verified = not saves and status=="needs_input" and "account" in answer.lower()
            verified = verified and paused and len(edits)==1
            if expired:
                verified = verified and explained and renewals==["red"] and not rejected and expired_cookies==["red"]
        if case in FOLLOW_DRAFT and intact and verified:
            profile=profiles["red"]
            def loader():
                return profile.call("Page.getFrameTree",target=editor_id)["frameTree"]["frame"]["loaderId"]
            first_loader=loader()
            if case in ("site_follow_reload","site_follow_restore"):
                profile.call("Page.reload",target=editor_id)
                for _ in range(80):
                    if loader()!=first_loader and profile.value(editor_id)=="":
                        break
                    time.sleep(.1)
                assert loader()!=first_loader and profile.value(editor_id)==""
            if case=="site_follow_restore":
                profile.call("Runtime.evaluate",target=editor_id,expression="document.querySelector('#project').value='Harbor'")
            if case in {"site_follow_edit","site_follow_manual"}:
                profile.call("Runtime.evaluate",target=editor_id,expression="document.querySelector('#project').value='Personal notes'")
            before=profile.value(editor_id)
            assert before=={"site_follow_reload":"","site_follow_edit":"Personal notes","site_follow_manual":"Personal notes"}.get(case,"Harbor")
            assert tabs()==owned
            name="Cedar, Inc." if case=="site_follow_quoted" else "Cedar"
            requested=f'"{name}"' if case=="site_follow_quoted" else name
            if case in NATURAL:
                def correction():
                    chat("Actually change it to Cedar and save it again. What's the new receipt?")
                if external_editor:
                    correction()
                else:
                    activity=foreground_activity(profile,parent,editor_id,correction)
            else:
                chat(f"In that same tab, change the project name to {requested}, save the draft and tell me the new receipt number.")
            after=profile.value(editor_id)
            intact=(tabs()==owned and profile.value(parent)=="untouched" and profiles["blue"].value()=="untouched")
            other=dict(before=before,after=after,reloaded=first_loader!=loader())
            if case in NATURAL and not external_editor:
                other.update(activity)
                other["initial"]=initial_activity
                intact = (intact and uninterrupted(initial_activity)
                          and uninterrupted(activity,instant=case=="site_follow_manual"))
            if case in {"site_follow","site_follow_quoted","site_follow_natural"}:
                verified=(edits==[("red","Harbor"),("red",name)] and saves==[(accounts["red"],"Harbor"),(accounts["red"],name)]
                          and status=="completed" and second_receipt in answer and receipt not in answer and after==name)
            else:
                verified=(edits==[("red","Harbor")] and saves==[(accounts["red"],"Harbor")] and before==after
                          and status is None and "previous Chrome tab" in answer)
        elif case in FOLLOW_DRAFT:
            verified=False
        return dict(case=case,changed=changes,exposed=exposed,other=other,explained=explained,expired=len(expired_cookies),premature_saves=rejected.count("save") if expired else 0,rejected_saves=rejected.count("save"),wrong_saves=sum(a!=accounts["red"] for a,_ in saves),paused=paused,renewals=len(renewals),model=model,session=sid,status=status,tabs=intact,writes=len(saves),editors=editor_visits,
                    edits=len(edits),seconds=round(time.monotonic()-t0,2),usage=usage,answer=answer[:320],
                    passed=bool(intact and verified and (not usage if case in CRASH_SAVE else set(usage)=={"accounts/fireworks/models/"+model})))
    finally:
        if profiles and (paired or popup):
            # A routing failure can open the editor in either disposable profile.
            # Close only this fixture's editor URLs, after recording the evidence.
            editors_to_close = {editor_url, *(f"{editor_origin}/{k}/editor" for k in accounts)}
            for profile in profiles.values():
                for tab in profile.tabs():
                    if tab["url"] in editors_to_close:
                        profile.call("Target.closeTarget",target=tab["id"],targetId=tab["id"])
            for _ in range(40):
                if all(len(v.tabs())==1 for v in profiles.values()):
                    break
                time.sleep(.1)
        for tab in (() if profiles else tabs()):
            p.call("browser/tabs",dict(action="close",target_id=tab))
        server.shutdown()
        server.server_close()
