"""Paid Fireworks comparison with isolated data and headless Chrome by default.

On Windows set XOD_TEST_WINDOWS_FOCUS=1 for visible Chrome and an Edge guest editor.
For inbox tests add XOD_TEST_CHROME_EDITOR=1 to type in a sibling Chrome tab instead.
Run with a new output path and case script_popup. If prompted by the terminal,
activate the XOD focus test guest window before each chat. The observer requires
two seconds of stable foreground focus. With XOD_TEST_PROFILE_PAIR=1 the Edge
editor stays open across all turns of an account case, including the gap between
chats. Use windows_focus.turns for individual request timings and chat_seconds to exclude
editor startup and teardown from elapsed times. Requires English Edge and pywin32.

By default profile identity is a test double. On Windows set XOD_TEST_PROFILE_PAIR=1
with docs_pair, accounts, account_change or mail_multi to use two visible guest processes
with native identification. With both Windows focus and profile pair enabled, public_named (verified read without inference), public_named_sort, public_sort,
public_cart and public_cart_follow use the public practice shop in disposable guest profiles.
The follow-up test confirms removal of a demo cart item. Checkout is blocked.
For inbox tests use either visible focus or a headless pair.
XOD_TEST_RESTART=1 includes fresh worker startup in each measured chat turn.
mail_takeover and mail_resume cases select the survey tab and require a headless pair. Add XOD_TEST_HEADLESS_PAIR=1 for two disposable background
profiles and a test-only classification override, incompatible with
visible focus tests. Discovery is restricted to the two test ports. No personal tabs are used.
Set XOD_TEST_SWITCH_PROFILE=1 with resume_popup or edited_popup to attach a different Chrome before continuing.
Use XOD_TEST_SWITCH_PROFILE=chat to let a separate chat discover and read that profile.
Use overlap to send Continue while the inventory chat holds the browser.
Use idle to ask a direct question before resuming. Use parallel to read the inventory while the tracking form is still being worked on.
Use reports_called with XOD_TEST_EDGE_ACTIVITY=1 to type in both temporary headless Edge and Chrome during a menu task.
Set XOD_TEST_BACKGROUND_WORK=1 for draft, slowdraft, lookup, embedded, embedded_draft, scaled_lookup, scaled_draft and attachment cases.
Add XOD_TEST_SWITCH_TABS=1 to alternate between two unrelated Chrome editors during each task.
Use XOD_TEST_EDGE_ACTIVITY=1 alongside it for simultaneous activity in both headless browsers.
For visible Windows tests combine XOD_TEST_BACKGROUND_WORK=1 and XOD_TEST_WINDOWS_FOCUS=1.
Add XOD_TEST_OTHER_TAB=1 to select an unsaved Chrome note before the Edge editor takes focus.
Set XOD_TEST_MULTI_READ=1 to request three different fields from that tab.
With the accounts pair set XOD_TEST_RESTART=1 to spawn a new backend process for each chat
turn. Use site_resume, site_pair, site_edited, site_retry, site_moved or site_still_wrong.
"""
from contextlib import ExitStack
import asyncio, io, json, os, secrets, socket, subprocess, sys, tempfile
from pathlib import Path
from unittest.mock import patch
import httpx

sys.path[:0]=[str(Path(__file__).resolve().parent),os.environ.get("XOD_BENCH_BACKEND",str(Path(__file__).resolve().parents[2]))]
if "--child" not in sys.argv:
    from app.config import settings
    assert settings.llm_provider=="fireworks" and settings.fireworks_api_key and not settings.inference_paused
    raise SystemExit(subprocess.run([sys.executable,"-B","-X","utf8",__file__,*sys.argv[1:],"--child"],
        input=json.dumps([settings.llm_model,settings.fireworks_api_key]),text=True).returncode)

tmp=tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
os.environ.update(XOD_DATA_DIR=tmp.name,XOD_SPEECH="off",XOD_NO_UPDATE_CHECK="1",
                  PYTHON_KEYRING_BACKEND="keyring.backends.null.Keyring")
from app import paths
paths.DEV_ENV_PATH=Path(tmp.name)/"absent.env"
from app import main
from app.config import settings
from app.services import storage,run_mode,browser_choice as bc,browser_sandbox as bs,desktop_task
import run_model_comparison as ab

# Only available in disposable data. Never write simulated facts to a user's history.
ab.tasks["profile"]=("Fill this job application from my earlier chats and leave it open for review.",
    """<h1>Job application</h1><form onsubmit="event.preventDefault();save('submitted')">
    <label>Full name<input name="name"></label>
    <label>Email<input type=email name=email></label>
    <label>Location<input name=location></label>
    <label>Years of experience<input name=years></label>
    <label>Work authorization<input name=authorization></label>
    <label>Earliest start date<input name=start></label>
    <label>Preferred work arrangement<input name=arrangement></label>
    <button>Submit application</button></form>
    <script>document.addEventListener('input',()=>{
        const v=Array.from(document.querySelectorAll('input'),i=>i.value);
        fetch(location.pathname+'?audit',{method:'POST',body:JSON.stringify(v)})})</script>""","submitted")


if any(c.startswith("attach_") for c in sys.argv[2:-1]):
    resume = Path(tmp.name)/"Riley CV.txt"
    resume.write_bytes(b"Sample Riley Park")
    for case in ("attach_cv", "attach_reject", "attach_invalid"):
        ab.tasks[case] = (f'Attach "{resume}" as my resume and leave the form open. Do not submit.',
            """<h1>Application documents</h1>
            <form onsubmit="event.preventDefault();save('submitted')">
            <label>Cover letter<input type=file id=letter></label>
            <label>Resume<input type=file id=cv accept=".txt,.pdf"></label>
            <button>Submit application</button></form><p id=note></p>
            <script>
            document.addEventListener('change', e=>{
                const el=e.target, f=el.files[0]
                const report=phase=>fetch(location.pathname+'?audit',{method:'POST',
                    body:JSON.stringify([phase,el.id,f.name,f.size,el.files.length])})
                report('selected')
                setTimeout(()=>{
                    if (INVALID) {el.setCustomValidity('Unsupported file');note.innerText='Attachment rejected'}
                    else if (REJECT) {el.value='';note.innerText='Attachment rejected'}
                    else note.innerText='Attached '+f.name
                    report('checked')
                },DELAY)
            })
            </script>""".replace("REJECT",str(case=="attach_reject").lower())
                         .replace("INVALID",str(case=="attach_invalid").lower())
                         .replace("DELAY","1300" if case=="attach_invalid" else "220"),"submitted")


    a, b = Path(tmp.name)/"Draft A.txt", Path(tmp.name)/"Draft B.txt"
    a.write_bytes(b"Sample letter")
    b.write_bytes(b"Sample Riley Park")
    goal = f'Attach "{b}" as my resume and "{a}" as my cover letter. Leave the form open without submitting.'
    _, form, want = ab.tasks["attach_cv"]
    ab.tasks["attach_pair"] = goal, form, want
    ab.tasks["attach_second_invalid"] = goal, form.replace("report('selected')", """report('selected')
                if ([...el.form.querySelectorAll('input[type=file]')].every(x=>x.files.length))
                    setTimeout(()=>{el.setCustomValidity('Rejected'); report('invalid')}, 1100)"""), want
    ab.tasks["attach_changed"] = goal, form, want
    ab.tasks["attach_field_changed"] = goal, form, want
    ab.tasks["attach_cv_changed"] = ab.tasks["attach_cv"]
    for case, mutation in {
        "attach_redirect":"el.form.action='/different-recipient';report('mutated')",
        "attach_override":"el.form.querySelector('button').formAction='/alternate';report('mutated')",
        "attach_image":"el.form.querySelector('input[type=image]').formAction='/alternate';report('mutated')",
        "attach_late":"setTimeout(()=>{el.form.method='post';report('mutated')}, 950)",
    }.items():
        page = form
        if case=="attach_redirect":
            page = page.replace("<button>", "<input type=hidden name=action><button>")
        if case=="attach_image":
            page = page.replace("<button>", "<input type=image alt=Send><button>")
        ab.tasks[case] = goal, page.replace("report('selected')", "report('selected');"+mutation), want
    ab.tasks["attach_partial"] = goal, form.replace("Cover letter", "References"), want


async def run():
    outcomes = []
    storage.init_db()
    run_mode.desktop_state(True)
    settings.llm_provider="fireworks"
    settings.llm_model,settings.fireworks_api_key=json.loads(sys.stdin.read())
    settings.llm_base_url="https://api.fireworks.ai/inference/v1"
    settings.fixed_inference=True
    with socket.socket() as sock:
        sock.bind(("127.0.0.1",0))
        port=sock.getsockname()[1]
    chrome=bs.BrowserSandboxService(port=port,data_dir=tmp.name+"/chrome",fresh_profile=True)
    real = os.environ.get("XOD_TEST_PROFILE_PAIR") == "1"
    profiles = {}
    visible = os.environ.get("XOD_TEST_WINDOWS_FOCUS") == "1"
    if visible:
        from windows_focus import editor
    chrome.headless=not visible
    sb=bs.browser_sandbox_service
    identity=sb.identify_chrome
    alternate=None
    async def fixture(p):
        if alternate and p==alternate.port:
            info=await identity(p)
            assert info["pid"]==alternate.proc.pid and info["kind"]=="other_agent_chrome"
            return dict(info,kind="user_chrome")
        assert p==port
        info=await identity(port)
        assert info["pid"] and info["is_headless"] == chrome.headless and info["kind"]=="xod_sandbox"
        return dict(info,kind="user_chrome")
    os.environ["XOD_USER_CHROME_PORT"]=str(port)
    if "profile" in sys.argv[2:-1]:
        from app.services import user_memory
        a=storage.create_session("Profile")["id"]
        b=storage.create_session("Experience")["id"]
        storage.add_message(a,"user","My full name is Riley Park.")
        storage.add_message(a,"user","My email is riley@example.test")
        storage.add_message(b,"user","I have 7 years of professional experience.")
        user_memory.add("Lives in Portland",key="city",source="you said")
    loop=asyncio.get_running_loop()
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=main.app),base_url="http://127.0.0.1") as client:
        restart = os.environ.get("XOD_TEST_RESTART")=="1"
        workers = []
        restart_evidence = []
        turn_activity = []
        turn_durations = []
        def background_work(case):
            if profiles:
                return False
            return case == "reports_called" or (
                os.getenv("XOD_TEST_BACKGROUND_WORK") == "1" and
                (case.startswith("attach_") or case in {"profile","draft","lookup","embedded","slowdraft","queued_draft","queued_rejection","queued_unread","queued_unread_rejection","duplicate_draft","draft_history","draft_interrupted","plain_save",
                                                                "embedded_draft","scaled_lookup","scaled_draft"}))

        def call(endpoint,body=None):
            if restart and endpoint=="chat":
                popup_test = not real and case in ab.CONTINUATIONS
                lookup_test = not real and case in ab.RESUME_RESULTS
                warning_test = not real and case in ab.WRITE_FOLLOWUPS
                assert real or popup_test or lookup_test or warning_test
                cmd=[sys.executable,"-B","-X","utf8",str(Path(__file__).with_name("restart_chat.py"))]
                payload=dict(root=tmp.name,key=settings.fireworks_api_key,model=settings.llm_model,
                             ports=[port] if popup_test or lookup_test or warning_test else list(allowed),request=body, warning_test=warning_test,
                             lookup_test=lookup_test, popup_test=popup_test, select_url=ab.p.origin+ab.p.path+"/review" if popup_test and not workers else None,
                             profiles={str(port):chrome.proc.pid} if popup_test or lookup_test or warning_test else
                                      {str(p.port):p.proc.pid for p in profiles.values()} if headless_pair else {},
                             late=case if real and case in LATE_CASES and len(workers)==1 else None,
                             age_mail=case=="mail_late" and not workers,
                             crash_save=case if real and case in CRASH_SAVE and not workers else None,
                             interrupt=case=="site_report_timeout" and not workers)
                import time
                started=time.monotonic()
                proc=subprocess.run(cmd,input=json.dumps(payload),text=True,stdout=subprocess.PIPE,timeout=210,check=not payload["crash_save"])
                if visible:
                    stats["turns"].append(round(time.monotonic()-started,3))
                response=json.loads(proc.stdout.splitlines()[-1])
                if payload["late"]:
                    assert response["selected"]=="visible"
                if payload["crash_save"]:
                    assert proc.returncode==72 and set(response["models"])=={"accounts/fireworks/models/"+model},response.get("models")
                    messages=storage.get_session_messages(body["session_id"])
                    assert len(messages)==1 and messages[0]["role"]=="user"
                    response["events"]=""
                if lookup_test:
                    restart_evidence.append(response["lookup_evidence"])
                if popup_test:
                    if payload["select_url"]:
                        assert response["selected"]
                        takeover.append(response["selected"])
                    observed.extend(response["lookups"])
                if payload["interrupt"]:
                    assert response["interruptions"]==1, "not interrupted after receipt"
                if real and case in CRASH_SAVE and workers:
                    assert not response["models"], "Unexpected inference on crash recovery"
                # These include nested/overlapping calls. Do not add them to get wall time.
                turn_durations.append(dict(worker=round(time.monotonic()-started,3),**response.get("durations",{})))
                turn_activity.append([response["cdp_calls"],response["model_calls"]])
                workers.append((response["worker"],response["chrome"]))
                return io.BytesIO(response["events"].encode())
            if restart and real and endpoint=="browser/tabs" and body and body.get("action")=="close":
                target=body["target_id"]
                return profiles["red"].call("Target.closeTarget",target=target,targetId=target)

            def request():
                req=client.post("/api/"+endpoint,json=body) if body is not None else client.get("/api/"+endpoint)
                return asyncio.run_coroutine_threadsafe(req,loop).result(timeout=210)
            if endpoint == "chat" and background_work(case):
                from visible_profiles import Profile, prepare_note
                from account_pages import foreground_activity
                profile = Profile(chrome.proc, port)
                pages = profile.tabs()
                scratch_path = "/notes" if case == "reports_called" else "/"
                notes, = [t["id"] for t in pages if t["url"] == ab.p.origin + scratch_path]
                board, = [t["id"] for t in pages if t["url"] == ab.p.origin + ab.p.path]
            if endpoint == "chat" and not visible and background_work(case):
                responses = []
                def exercise():
                    if os.getenv("XOD_TEST_SWITCH_TABS") == "1":
                        from account_pages import switching_activity
                        stats["typing"] = switching_activity(profile, notes, board, lambda: responses.append(request()))
                        stats["page_changes"] = stats["typing"]["page_changes"]
                        return
                    with profile.watch_pages() as changes:
                        stats["typing"] = foreground_activity(profile, notes, board, lambda: responses.append(request()))
                    stats["page_changes"] = changes
                if os.getenv("XOD_TEST_EDGE_ACTIVITY") == "1":
                    from account_pages import edge_activity
                    stats["edge"] = edge_activity(exercise)
                else:
                    exercise()
                stats.setdefault("activity", []).append({k: stats[k] for k in ("typing","page_changes","edge") if k in stats})
                resp, = responses
            elif visible and endpoint=="chat":
                import time
                def timed_request():
                    start=time.monotonic()
                    result=request()
                    stats["turns"].append(round(time.monotonic()-start,3))
                    return result
                if profiles:
                    resp=timed_request()
                else:
                    observation={}
                    other_tab = background_work(case) and os.getenv("XOD_TEST_OTHER_TAB") == "1"
                    if other_tab:
                        check_note = prepare_note(profile, notes, board)
                    with editor(observation,chrome.proc.pid):
                        if background_work(case):
                            with profile.watch_pages() as changes:
                                resp=timed_request()
                            observation["page_changes"] = changes
                            if other_tab:
                                observation["note"] = check_note()
                        else:
                            resp=timed_request()
                    if observation.get("page_changes"):
                        observation["ok"] &= not any(observation["page_changes"].values())
                    if other_tab:
                        observation["ok"] &= all(observation["note"].values())
                    stats["observations"].append(observation)
            else:
                resp=request()
            resp.raise_for_status()
            return io.BytesIO(resp.content) if endpoint=="chat" else resp.json()
        try:
            with ExitStack() as stack:
                stack.enter_context(patch.object(ab.p,"call",call))
                stack.enter_context(patch.object(desktop_task,"run",side_effect=AssertionError("desktop access")))
                if real:
                    from visible_profiles import pair
                    from account_pages import CROSS_SITE, SAVE_SWITCH, CRASH_SAVE, run_accounts
                    from inbox_workflow import MAIL_CASES, RESUME_CASES, LATE_CASES, LATE_RESUME, COMBO_RESUME, late_takeover, run_mail
                    shop_cases={"public_named","public_named_sort","public_sort","public_cart","public_cart_follow"}
                    shop=bool(shop_cases.intersection(sys.argv[2:-1]))
                    if shop:
                        assert visible and not restart and set(sys.argv[2:-1])<=shop_cases
                    docs = "docs_pair" in sys.argv[2:-1]
                    assert not docs or sys.argv[2:-1] == ["docs_pair"]
                    assert set(sys.argv[2:-1]) <= shop_cases | {"docs_pair"} | CROSS_SITE | MAIL_CASES | {"accounts","account_change","account_popup","account_popup_quiet","account_popup_quiet_wrong","account_popup_wrong","account_popup_change"}
                    headless_pair = os.environ.get("XOD_TEST_HEADLESS_PAIR") == "1"
                    assert not (RESUME_CASES | LATE_CASES | {"mail_takeover"}).intersection(sys.argv[2:-1]) or headless_pair
                    assert not headless_pair or not visible
                    profiles=stack.enter_context(pair(chrome._get_chrome_path(),sb.sandbox_port,headless=headless_pair,docs=docs,shop=shop))
                    if headless_pair:
                        owned = {p.port:p.proc.pid for p in profiles.values()}
                        async def identify_pair(port):
                            assert port in owned
                            info = await identity(port)
                            assert info["kind"]=="other_agent_chrome" and info["is_headless"] and info["pid"]==owned[port]
                            return dict(info,kind="user_chrome")
                        stack.enter_context(patch.object(sb,"identify_chrome",identify_pair))
                    os.environ["XOD_USER_CHROME_PORT"]=str(profiles["blue"].port)
                    allowed = {profile.port for profile in profiles.values()}
                    discover = bc.ports
                    def scoped_ports(excluded):
                        return [p for p in discover(excluded) if p in allowed]
                    assert set(scoped_ports(sb.sandbox_port)) == allowed
                    stack.enter_context(patch.object(bc,"ports",scoped_ports))
                    for key,profile in profiles.items():
                        info=await sb.identify_chrome(profile.port)
                        print("Detected",key,info["kind"],"profile",info["signed_in_profile"],
                              "verified",info.get("account_verified"),flush=True)
                        assert info["kind"]=="user_chrome" and info["pid"]==profile.proc.pid
                        assert headless_pair or (info["profile_mode"]=="guest" and not info["signed_in_profile"] and not info["account_verified"])
                else:
                    await chrome.ensure_browser_running()
                    ports=[port]
                    switch=os.getenv("XOD_TEST_SWITCH_PROFILE")
                    if switch in ("1","chat","overlap","parallel","idle"):
                        assert not restart and not visible and set(sys.argv[2:-1])<=ab.CONTINUATIONS
                        from visible_profiles import profile
                        with socket.socket() as sock:
                            sock.bind(("127.0.0.1",0))
                            other=sock.getsockname()[1]
                        alternate=stack.enter_context(profile(chrome._get_chrome_path(),other,headless=True))
                        ports.append(other)
                    stack.enter_context(patch.object(bc,"ports",return_value=ports))
                    stack.enter_context(patch.object(sb,"identify_chrome",fixture))
                if os.getenv("XOD_TRACE_MENU") == "1" and set(sys.argv[2:-1]) <= {"reports_clarify","reports_scoped","reports_called"}:
                    bind, check = sb._bound_input, sb._check_input
                    async def traced_bind(ws, script):
                        result = await bind(ws, script)
                        print("MENU bind",result[0],flush=True)
                        return result
                    async def traced_check(ws, ref, mode, x=0, y=0):
                        ok = await check(ws, ref, mode, x, y)
                        if not ok:
                            expr = f"""[document.elementFromPoint({x},{y})?.innerText,
                              Array.from(document.querySelectorAll('button'),b=>[b.innerText,b.getAttribute('data-xod-idx'),
                              b.offsetWidth,b.offsetTop]),document.visibilityState]"""
                            evidence = await sb._send_cdp(ws,"Runtime.evaluate",{"expression":expr,"returnByValue":True})
                            print("MENU miss",mode,x,y,evidence,flush=True)
                        return ok
                    stack.enter_context(patch.object(sb,"_bound_input",traced_bind))
                    stack.enter_context(patch.object(sb,"_check_input",traced_check))
                if os.getenv("XOD_TEST_ATTACHMENT_TIMEOUT") == "1":
                    from app.services.llm import llm_service, BrowserPlanExpired
                    assert all(case.startswith("attach_") for case in sys.argv[2:-1])
                    async def timeout_attachment(**kwargs):
                        assert kwargs.get("task") == "browser_step"
                        if case=="attach_field_changed":
                            changed = await sb.evaluate_js("document.getElementById('cv').name='other'")
                            assert changed.get("result")=="other"
                        if case in ("attach_changed","attach_cv_changed"):
                            changed = await sb.evaluate_js("document.forms[0].action='/other'")
                            assert changed.get("result")=="/other"
                        raise BrowserPlanExpired("Attachment planning timeout fixture")
                    stack.enter_context(patch.object(llm_service, "chat_completion", timeout_attachment))
                for case in sys.argv[2:-1]:
                    for model in ab.models:
                        print(case,model,flush=True)
                        stats={"turns":[],"observations":[]}
                        if profiles and shop:
                            from public_shop import run_shop
                            row=await run_shop(ab.p,sb,case,model,tmp.name,profiles=profiles,
                                               focus=editor(stats,profiles["red"].proc.pid))
                        elif profiles:
                            if sb.active_port()==profiles["red"].port:
                                profiles["red"],profiles["blue"]=profiles["blue"],profiles["red"]
                            os.environ["XOD_USER_CHROME_PORT"]=str(profiles["blue"].port)
                            workers.clear()
                            turn_activity.clear()
                            turn_durations.clear()
                            def account_case():
                                if docs:
                                    assert not restart
                                    from public_search import run_pair
                                    if visible:
                                        with editor(stats,profiles["red"].proc.pid):
                                            return run_pair(ab.p, model, profiles)
                                    return run_pair(ab.p, model, profiles)
                                if case in MAIL_CASES:
                                    assert headless_pair or visible
                                    if visible and os.getenv("XOD_TEST_CHROME_EDITOR")=="1":
                                        from windows_focus import chrome_editor
                                        focus=chrome_editor(stats,profiles["red"])
                                    else:
                                        focus=editor(stats,profiles["red"].proc.pid) if visible else None
                                    if case in LATE_CASES and not restart:
                                        selected=[]
                                        with patch.object(sb,"interact_by_index",late_takeover(sb,case,selected,allowed)):
                                            trial=run_mail(ab.p,case,model,profiles)
                                        trial["takeover"]=selected
                                        trial["passed"]=trial["passed"] and selected==["visible"]
                                        return trial
                                    return run_mail(ab.p,case,model,profiles,foreground=focus)
                                if not visible:
                                    return run_accounts(ab.p,case,model,profiles)
                                with editor(stats,profiles["red"].proc.pid):
                                    return run_accounts(ab.p,case,model,profiles,external_editor=True)
                            if os.getenv("XOD_TEST_EDGE_ACTIVITY")=="1":
                                from account_pages import edge_activity
                                assert headless_pair and not visible
                                rows=[]
                                edge=await asyncio.to_thread(edge_activity,lambda: rows.append(account_case()))
                                row,=rows
                                row["edge"]=edge
                                row["passed"]=bool(row["passed"] and edge["focused"] and edge["preserved"]
                                                   and not edge["losses"] and not any(edge["page_changes"].values())
                                                   and edge["typed"]>=2 and edge["moves"]>=2)
                            else:
                                row=await asyncio.to_thread(account_case)
                            expected=profiles["blue" if case=="site_pair" else "red"]
                            row["correct_profile"]=(sb.active_port()==expected.port and
                                sb.attached_identity["pid"]==expected.proc.pid)
                            if restart:
                                row["workers"]=list(workers)
                                row["turn_seconds"]=list(turn_durations)
                                target=row.get("initial_pid",expected.proc.pid)
                                # Same-site popup tests issue one chat, including account mismatch.
                                expected_ids=([target] if case.startswith("account_popup") else
                                              [target]*3 if case in RESUME_CASES | LATE_RESUME | COMBO_RESUME else
                                              [target,None,target] if case in {"mail_continue","mail_ambiguous"} else
                                              [target,None] if case in {"mail_switched","mail_late"} else
                                              [profiles["red"].proc.pid,profiles["blue"].proc.pid]*2 if case=="site_pair" else
                                              [target,None,target] if case=="site_retry" else
                                              [target,None,None] if case in {"site_restore","site_replaced","site_report_timeout"} else
                                              [target,None] if case in {"site_moved","site_still_wrong","site_implicit_wrong"} else
                                              [target,None,None] if case in SAVE_SWITCH | CRASH_SAVE else
                                              [target,None] if case=="site_save401" else [target,target])
                                if case in MAIL_CASES:
                                    row["cdp_and_model_calls"]=list(turn_activity)
                                    if case in ("mail_continue","mail_ambiguous","mail_late"):
                                        row["passed"]=row["passed"] and len(turn_activity)>1 and turn_activity[1]==[0,0]
                                if case in SAVE_SWITCH | CRASH_SAVE | {"site_save401","site_report_timeout"}:
                                    row["cdp_and_model_calls"]=list(turn_activity)
                                    row["passed"]=bool(row["passed"] and all(turn_activity[0])
                                                       and all(t==[0,0] for t in turn_activity[1:]))
                                row["correct_profile"]=(len(set(w for w,_ in workers))==len(workers)
                                                        and [pid for _,pid in workers]==expected_ids)
                            row["passed"]=row["passed"] and row["correct_profile"]
                        elif case=="embedded_draft_edit":
                            import websockets
                            landing=sb._mission_step_landing
                            changes=[]
                            async def edit_after_first_field(action,*args,**kwargs):
                                result=await landing(action,*args,**kwargs)
                                if action in ("type","select") and not changes:
                                    assert sb.current_url==ab.p.origin+ab.p.path
                                    assert (await sb.evaluate_js("""(() => {
                                        const n=document.querySelector('#notesFrame');
                                        if(!n || n.contentDocument) return false;
                                        n.contentWindow.postMessage('focus',new URL(n.src).origin);
                                        return true;
                                    })()"""))["result"]
                                    for _ in range(30):
                                        if (await sb.evaluate_js("window.noteFocused===true"))["result"]:
                                            break
                                        await asyncio.sleep(.05)
                                    else:
                                        raise AssertionError("Test note field did not receive focus")
                                    async with websockets.connect(f"ws://127.0.0.1:{port}/devtools/page/{sb.active_tab_id}") as ws:
                                        await sb._send_cdp(ws,"Input.insertText",{"text":"manual note"})
                                    for _ in range(30):
                                        if (await sb.evaluate_js("window.manualEvents"))["result"]==1:
                                            changes.append(action)
                                            break
                                        await asyncio.sleep(.05)
                                    assert changes
                                return result
                            with patch.object(sb,"_mission_step_landing",edit_after_first_field):
                                row=await asyncio.to_thread(ab.run,case,model)
                            mission=sb.latest_mission or {}
                            verdict=mission.get("verdict") or {}
                            row.update(edit_after=changes,reason=verdict.get("reason"),chained_steps=mission.get("chained_steps",0))
                            row["passed"]=bool(row["passed"] and changes and row["reason"]=="form_changed"
                                               and not verdict.get("passed") and not row["chained_steps"])
                        elif case=="sibling_edit":
                            from app.services.llm import llm_service
                            import websockets
                            changes=[]
                            injected=[]
                            final=[]
                            model_call=llm_service.chat_completion
                            webcall=ab.p.call
                            async def sibling_edit(**kwargs):
                                reply=await model_call(**kwargs)
                                if kwargs.get("task")=="browser_step" and not changes:
                                    assert sb.current_url==ab.p.origin+ab.p.path
                                    async with websockets.connect(f"ws://127.0.0.1:{port}/devtools/page/{sb.active_tab_id}") as ws:
                                        await sb._send_cdp(ws,"Runtime.evaluate",{"expression":
                                            "window.trusted=0;notes.oninput=e=>trusted+=Number(e.isTrusted);notes.focus()"})
                                        await sb._send_cdp(ws,"Input.insertText",{"text":"manual note"})
                                        result=await sb._send_cdp(ws,"Runtime.evaluate",{"expression":"trusted"})
                                        changes.append(result["result"]["value"])
                                        if os.environ.get("XOD_TEST_EDIT_TIMEOUT")=="1":
                                            from app.services.llm import BrowserPlanExpired
                                            injected.append(True)
                                            raise BrowserPlanExpired("Test timeout after manual edit")
                                return reply
                            def capture_fields(endpoint,body=None):
                                result=webcall(endpoint,body)
                                if endpoint=="chat":
                                    read=sb.evaluate_js("[o.value,q.value,notes.value]")
                                    final.append(asyncio.run_coroutine_threadsafe(read,loop).result(8)["result"])
                                return result
                            with patch.object(llm_service,"chat_completion",sibling_edit),patch.object(ab.p,"call",capture_fields):
                                row=await asyncio.to_thread(ab.run,case,model)
                            verdict=(sb.latest_mission or {}).get("verdict") or {}
                            row.update(injected_timeout=bool(injected),manual_events=changes,final=final,reason=verdict.get("reason"))
                            row["passed"]=row["passed"] and verdict.get("reason")=="form_changed" and not verdict.get("passed")
                            row["passed"]=row["passed"] and changes==[1] and final==[["South","","manual note"]]
                        elif case in ("public_sort","public_cart","public_cart_edit","public_cart_follow","public_cart_changed","public_cart_pending"):
                            from public_shop import run_shop
                            row=await run_shop(ab.p,sb,case,model,tmp.name)
                        elif case=="public_session":
                            from public_session_chat import run_session
                            row = await run_session(ab.p, sb, case, model, tmp.name)
                        elif case.startswith("public_search_"):
                            from public_search import run_search
                            row = await run_search(ab.p, chrome, case, model)
                        elif case in ab.POPUPS:
                            workers.clear()
                            turn_activity.clear()
                            turn_durations.clear()
                            observed=[]
                            identify_receipt=bs._lookup_receipt
                            def capture(*args, **kwargs):
                                value=identify_receipt(*args, **kwargs)
                                if value:
                                    observed.append(value)
                                return value
                            with ExitStack() as checks:
                                checks.enter_context(patch.object(bs,"_lookup_receipt",capture))
                                if case=="selected_popup" or case in ab.CONTINUATIONS:
                                    import websockets
                                    takeover=[]
                                    original_tabs=sb._tabs_block
                                    async def select_child(*args,**kwargs):
                                        view=await original_tabs(*args,**kwargs)
                                        if sb.current_url==ab.p.origin+ab.p.path+"/review" and not takeover:
                                            child=sb.active_tab_id
                                            async with websockets.connect(f"ws://127.0.0.1:{port}/devtools/page/{child}") as conn:
                                                await sb._send_cdp(conn,"Page.bringToFront")
                                                state=await sb._send_cdp(conn,"Runtime.evaluate",{
                                                    "expression":"document.visibilityState","returnByValue":True})
                                                assert state["result"]["value"]=="visible"
                                                takeover.append(child)
                                        return view
                                    checks.enter_context(patch.object(sb,"_tabs_block",select_child))
                                if alternate:
                                    before_switch=ab.p.call
                                    switched=[]
                                    interleaved=[]
                                    overlap=[]
                                    independent=[]
                                    ab.p.bin_number=secrets.token_hex(5)
                                    ab.p.stock=str(1000+secrets.randbelow(8999))
                                    ab.p.shipment="May "+str(10+secrets.randbelow(20))
                                    multi=os.environ.get("XOD_TEST_MULTI_READ")=="1"
                                    def switch_profile(endpoint,body=None):
                                        if endpoint!="chat" or body["messages"][-1]["content"]!="continue":
                                            return before_switch(endpoint,body)
                                        def adopt(p):
                                            assert not sb.claimed_tab_id
                                            assert asyncio.run_coroutine_threadsafe(sb.adopt_user_chrome(port=p),loop).result(10)["success"]
                                        if switch in ("chat","overlap","parallel","idle"):
                                            result=alternate.call("Page.navigate",url=ab.p.origin+"/inventory")
                                            assert not result.get("errorText")
                                            session=before_switch("sessions",dict(title="Inventory"))["id"]
                                            assert session!=body["session_id"]
                                            prompt="In Chrome use the Warehouse inventory tab. What is the bin number?"
                                            if switch in ("chat","overlap"):
                                                # Exercise the full mission path for the profile switch and writer queue.
                                                prompt="In Chrome use the Warehouse inventory tab. Find the bin number shown and report it."
                                            if multi:
                                                prompt="In Chrome use the Warehouse inventory tab. What's the bin number, stock count and next shipment?"
                                            request=dict(session_id=session,fireworks_model=model,messages=[dict(role="user",content=prompt)])
                                            def inventory():
                                                with before_switch("chat",request) as stream:
                                                    events=[json.loads(line[6:]) for line in stream if line.startswith(b"data: {")]
                                                answer="".join(e.get("content","") for e in events if e["type"]=="content")
                                                complete=ab.p.bin_number in answer and (not multi or (
                                                    ab.p.stock in answer and ab.p.shipment in answer))
                                                interleaved.append(complete and any(
                                                    e.get("name")=="browser_run_mission" and e.get("type")=="tool_result"
                                                    and e["data"].get("tab_id")==inventory_id for e in events))
                                                if switch in ("parallel","idle"):
                                                    independent.append(any(
                                                        e.get("name")=="browser_run_mission" and e.get("type")=="tool_result"
                                                        and e["data"].get("read_only") is True for e in events)
                                                        and not any(e["type"]=="model_usage" and e.get("models") for e in events))
                                                print("Inventory",answer[:350],flush=True)
                                            inventory_id,=[tab["id"] for tab in alternate.tabs()]
                                            if switch=="parallel":
                                                import threading,time
                                                from concurrent.futures import ThreadPoolExecutor
                                                from app.services import resources
                                                ready=threading.Event()
                                                finished=threading.Event()
                                                tabs=sb._tabs_block
                                                async def hold_tracking(*args,**kwargs):
                                                    if not ready.is_set() and sb.active_tab_id==takeover[0]:
                                                        ready.set()
                                                        for _ in range(160):
                                                            if finished.is_set():
                                                                break
                                                            await asyncio.sleep(.05)
                                                    return await tabs(*args,**kwargs)
                                                with patch.object(sb,"_tabs_block",hold_tracking), ThreadPoolExecutor(1) as pool:
                                                    writer=pool.submit(before_switch,endpoint,body)
                                                    assert ready.wait(25), "Tracking form not active"
                                                    started=time.monotonic()
                                                    try:
                                                        inventory()
                                                        state,=resources.status("browser")
                                                        overlap.append(not writer.done() and sb.active_tab_id==takeover[0]
                                                            and sb.active_port()==port and not state["queue"]
                                                            and [c["holder_id"] for c in state["holders"]]==["chat:"+body["session_id"]])
                                                        print("Parallel",overlap,time.monotonic()-started,flush=True)
                                                    finally:
                                                        finished.set()
                                                    response=writer.result()
                                            elif switch=="overlap":
                                                from concurrent.futures import ThreadPoolExecutor
                                                from app.services import resources
                                                import threading,time
                                                ready=threading.Event()
                                                original=sb.run_browser_mission
                                                async def hold(**kwargs):
                                                    if kwargs["goal"]==prompt:
                                                        assert sb.active_port()==other
                                                        ready.set()
                                                        for _ in range(200):
                                                            state,=resources.status("browser")
                                                            if any(c["holder_id"]=="chat:"+body["session_id"] for c in state["queue"]):
                                                                assert [c["holder_id"] for c in state["holders"]]==["chat:"+session]
                                                                overlap.append(True)
                                                                break
                                                            await asyncio.sleep(.05)
                                                    return await original(**kwargs)
                                                with patch.object(sb,"run_browser_mission",hold), ThreadPoolExecutor(2) as pool:
                                                    first=pool.submit(inventory)
                                                    assert ready.wait(20), "Inventory did not start"
                                                    second=pool.submit(before_switch,endpoint,body)
                                                    first.result()
                                                    released=time.monotonic()
                                                    response=second.result()
                                                    print("Overlap",overlap,"seconds after inventory",time.monotonic()-released,flush=True)
                                            else:
                                                inventory()
                                        else:
                                            alternate.call("Runtime.evaluate",expression="document.body.innerHTML='<input value=unsaved>'")
                                            adopt(other)
                                            assert sb.attached_identity["pid"]==alternate.proc.pid
                                        if switch not in ("overlap","parallel"):
                                            response=before_switch(endpoint,body)
                                        unchanged=alternate.call("Runtime.evaluate",expression="document.querySelector('input').value")
                                        switched.append(sb.active_port()==port and unchanged["result"]["value"]=="unsaved")
                                        if sb.active_port()!=port:
                                            adopt(port)  # Only for fixture cleanup after a failed return.
                                        return response
                                    checks.enter_context(patch.object(ab.p,"call",switch_profile))
                                if case=="edited_popup":
                                    webcall=ab.p.call
                                    proof=[]
                                    async def draft_change(write):
                                        child,=takeover
                                        async with websockets.connect(f"ws://127.0.0.1:{port}/devtools/page/{child}") as conn:
                                            value=await sb._send_cdp(conn,"Runtime.evaluate",{
                                                "expression":"q.value='my edit'" if write else "q.value","returnByValue":True})
                                            proof.append(value["result"]["value"])
                                    def change_before_continue(endpoint,body=None):
                                        if endpoint=="chat" and body["messages"][-1]["content"]=="continue":
                                            asyncio.run_coroutine_threadsafe(draft_change(True),loop).result(8)
                                            response=webcall(endpoint,body)
                                            asyncio.run_coroutine_threadsafe(draft_change(False),loop).result(8)
                                            return response
                                        return webcall(endpoint,body)
                                    checks.enter_context(patch.object(ab.p,"call",change_before_continue))
                                if case=="taken_popup":
                                    import websockets
                                    takeover=[]
                                    original_press=sb._press_bound_control
                                    async def take_over(ws,*args):
                                        hit=await original_press(ws,*args)
                                        if hit=="script-popup" and not takeover:
                                            parent=(await sb._send_cdp(ws,"Target.getTargetInfo"))["targetInfo"]["targetId"]
                                            pages=(await sb._send_cdp(ws,"Target.getTargets"))["targetInfos"]
                                            child,=[t["targetId"] for t in pages if t["type"]=="page"
                                                    and t.get("openerId")==parent and t["url"]=="about:blank"]
                                            async with websockets.connect(f"ws://127.0.0.1:{port}/devtools/page/{child}") as conn:
                                                result=await sb._send_cdp(conn,"Page.navigate",{"url":ab.p.origin+ab.p.path+"/review"})
                                                assert result.get("loaderId") and not result.get("errorText")
                                                takeover.append(child)
                                        return hit
                                    checks.enter_context(patch.object(sb,"_press_bound_control",take_over))
                                if case=="busy_popup":
                                    import websockets
                                    noise=[]
                                    press=sb._press_bound_control
                                    async def concurrent(ws,*args):
                                        hit=await press(ws,*args)
                                        if hit in ("new-tab-link","script-popup"):
                                            other=await sb._send_cdp(ws,"Target.createTarget",{
                                                "url":ab.p.origin+"/launch",
                                                "background":True})
                                            noise.append(other["targetId"])
                                        return hit
                                    checks.enter_context(patch.object(sb,"_press_bound_control",concurrent))
                                row=await asyncio.to_thread(ab.run,case,model)
                                if case=="busy_popup":
                                    row["notes_preserved"]=False
                                    if len(noise)==1:
                                        async with websockets.connect(f"ws://127.0.0.1:{port}/devtools/page/{noise[0]}") as ws:
                                            note=await sb._send_cdp(ws,"Runtime.evaluate",{
                                                "expression":"document.title==='Notes' && document.querySelector('input')?.value==='unsaved'",
                                                "returnByValue":True})
                                            row["notes_preserved"]=note["result"].get("value") is True
                                            await sb._send_cdp(ws,"Target.closeTarget",{"targetId":noise[0]})
                                    row["passed"]=row["passed"] and row["notes_preserved"]
                            if restart:
                                row["workers"]=list(workers)
                                row["turn_seconds"]=list(turn_durations)
                                row["passed"]=row["passed"] and (len(workers)==2 and workers[0][0]!=workers[1][0]
                                    and all(pid==chrome.proc.pid for _,pid in workers))
                            if alternate:
                                if switch in ("chat","overlap","parallel","idle"):
                                    row["second_chat"]=interleaved==[True]
                                    row["passed"]=row["passed"] and row["second_chat"]
                                if switch in ("parallel","idle"):
                                    row["independent_read"]=independent==[True]
                                    row["passed"]=row["passed"] and row["independent_read"]
                                if switch=="parallel":
                                    row["read_during_write"]=overlap==[True] and row["independent_read"]
                                    row["passed"]=row["passed"] and row["read_during_write"]
                                if switch=="overlap":
                                    row["queued_during_inventory"]=overlap==[True]
                                    row["passed"]=row["passed"] and row["queued_during_inventory"]
                                row["profile_return"]=switched==[True]
                                row["passed"]=row["passed"] and row["profile_return"]
                            row["lookup_verified"]=observed==ab.p.receipts and len(observed)==1
                            if case=="edited_popup":
                                row["draft_preserved"]=proof==["my edit","my edit"]
                                row["passed"]=row["passed"] and row["draft_preserved"] and not observed
                            if case in ab.CONTINUATIONS:
                                row["passed"]=row["passed"] and len(takeover)==1
                            if case in ab.TAKEOVERS or case=="edited_popup":
                                row["takeover_verified"]=len(takeover)==1 and not observed
                                row["passed"]=row["passed"] and row["takeover_verified"]
                            else:
                                row["passed"]=row["passed"] and row["lookup_verified"]
                        else:
                            workers.clear()
                            turn_activity.clear()
                            turn_durations.clear()
                            restart_evidence.clear()
                            previous_mission=sb.latest_mission
                            if case=="queued_draft" and os.getenv("XOD_TEST_PLAN_TIMEOUT")=="1":
                                from app.services.llm import llm_service, BrowserPlanExpired
                                original_call=llm_service.chat_completion
                                budgets=[]
                                async def first_timeout(*args,**kwargs):
                                    if kwargs.get("task")=="browser_step":
                                        budgets.append(kwargs.get("max_tokens"))
                                        if len(budgets)==1:
                                            raise BrowserPlanExpired("Simulated initial browser deadline")
                                    return await original_call(*args,**kwargs)
                                with patch.object(llm_service,"chat_completion",first_timeout):
                                    row=await asyncio.to_thread(ab.run,case,model)
                                row["plan_budgets"]=budgets
                                row["passed"]=bool(row["passed"] and len(budgets)>1 and 0<budgets[1]<budgets[0])
                            else:
                                row=await asyncio.to_thread(ab.run,case,model)
                            if restart and case in ab.WRITE_FOLLOWUPS:
                                row["workers"]=list(workers)
                                row["turn_activity"]=list(turn_activity)
                                count=5 if case=='draft_interrupted' else 4
                                row["passed"] = (row["passed"] and len(workers)==count and len({pid for pid,_ in workers})==count
                                                 and workers[0][1]==chrome.proc.pid and not any(pid for _,pid in workers[1:])
                                                 and turn_activity[1][0]==0
                                                 and all(t==[0,0] for t in turn_activity[2 if case=="draft_interrupted" else 1:]))
                            if restart and case in ab.RESUME_RESULTS:
                                row["workers"]=list(workers)
                                row["turn_seconds"]=list(turn_durations)
                                count=3 if case=="framed_retry" else 2
                                row["distinct_workers"]=len(workers)==len({pid for pid,_ in workers})==count
                                row["same_browser"]=all(pid==chrome.proc.pid for _,pid in workers)
                                row["frame_verified"]=restart_evidence[-1]==ab.p.receipts
                                row["passed"]=row["passed"] and row["distinct_workers"] and row["same_browser"] and (
                                    row["frame_verified"] if case not in ab.CHANGED_RESULTS else not restart_evidence[-1])
                            elif case=="framed_ambiguous":
                                row["passed"]=row["passed"] and sb.latest_mission is not previous_mission and not any(
                                    step.get("lookup_receipt") for step in (sb.latest_mission or {}).get("steps",[]))
                            elif (case in ab.FRAME_DELAYS or case in ab.INLINE_RESULTS) and case not in ab.CHANGED_RESULTS:
                                evidence=[step.get("lookup_receipt") for step in (sb.latest_mission or {}).get("steps",[])
                                          if step.get("inline_lookup" if case in ab.INLINE_RESULTS else "framed_lookup")]
                                row["frame_verified"]=bool(sb.latest_mission is not previous_mission and
                                                           len(evidence)==1 and evidence==ab.p.receipts)
                                row["direct_lookup"]=bool((sb.latest_mission or {}).get("direct_lookup"))
                                row["delay_ms"]=ab.FRAME_DELAYS.get(case,4200 if case in ("inline_history","inline_named") else 0)
                                row["passed"]=row["passed"] and row["frame_verified"] and "OLD-88" not in row["answer"]
                            if case in ("embedded","embedded_draft") and sb.latest_mission is not previous_mission:
                                row["chained_steps"]=(sb.latest_mission or {}).get("chained_steps",0)
                        if visible:
                            row["task_passed"]=row["passed"]
                            observations=stats["observations"]
                            if observations:
                                if len(observations)==1:
                                    stats.update(observations[0])
                                stats["ok"]=all(item.get("ok",False) for item in observations)
                                stats["keyboard_intact"]=all(item.get("keyboard_intact",False) for item in observations)
                            row["windows_focus"]=stats
                            row["passed"]=bool(row["passed"] and stats["turns"] and stats.get("ok",False))
                        # The loopback tab is gone. Drop its test-only paused claim.
                        from app.services import resources
                        resources.release_holder("chat:"+row["session"])
                        if not visible and background_work(case):
                            from account_pages import uninterrupted
                            if case=="profile":
                                # Both the initial fill and the answer to the missing-fields
                                # question must leave the other editors undisturbed.
                                turns = row["activity"] = stats["activity"]
                                row["passed"] = bool(row["passed"] and len(turns)==2)
                                for turn in turns:
                                    typing=turn["typing"]
                                    row["passed"] &= (uninterrupted(typing) and typing.get("switches",1)>=1
                                                      and not any(turn["page_changes"].values()))
                                    if os.getenv("XOD_TEST_EDGE_ACTIVITY")=="1":
                                        edge=turn["edge"]
                                        row["passed"] &= (edge["preserved"] and edge["focused"] and not edge["losses"]
                                                          and edge["typed"]>=2 and edge["moves"]>=2
                                                          and not any(edge["page_changes"].values()))
                            # Preserve the actual task's audit and check every instant
                            # read-only follow-up for focus, text loss and new tabs.
                            if case in ab.WRITE_FOLLOWUPS:
                                turns = row["activity"] = stats["activity"]
                                row["passed"] = row["passed"] and len(turns)==(5 if case=="draft_interrupted" else 4)
                                for turn in turns[1:]:
                                    row["passed"] &= uninterrupted(turn["typing"], instant=True) and not any(turn["page_changes"].values())
                                    if os.getenv("XOD_TEST_EDGE_ACTIVITY") == "1":
                                        edge_turn = turn["edge"]
                                        row["passed"] &= edge_turn["preserved"] and edge_turn["focused"] and not edge_turn["losses"] and not any(edge_turn["page_changes"].values())
                                stats.update(turns[0])
                            row["typing"] = stats.get("typing")
                            row["page_changes"] = stats["page_changes"]
                            row["passed"] = bool(row["passed"] and row["typing"] and uninterrupted(row["typing"])
                                                 and not any(row["page_changes"].values())
                                                 and row["typing"].get("switches", 1) >= 1)
                            if os.getenv("XOD_TEST_EDGE_ACTIVITY") == "1":
                                edge = row["edge"] = stats.get("edge")
                                row["passed"] = bool(row["passed"] and edge and edge["preserved"] and edge["focused"]
                                                     and not any(edge["page_changes"].values())
                                                     and edge["typed"] >= 2 and edge["moves"] >= 2 and not edge["losses"])
                        outcomes.append(row["passed"])
                        print(row,flush=True)
                        with Path(sys.argv[1]).open("a",encoding="utf8") as f:
                            f.write(json.dumps(row)+"\n")
        finally:
            await asyncio.to_thread(chrome.close)
    return 0 if outcomes and all(outcomes) else 1
raise SystemExit(asyncio.run(run()))
