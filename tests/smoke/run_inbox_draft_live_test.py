"""Loopback Chrome inbox. --fireworks bills configured inference. --underkeel PATH
uses a CPU executable. Add --expenses for a second field with a calculated total.
For --recover --fresh --resume-file, add --resume-fireworks after --underkeel PATH
or --resume-underkeel PATH after --fireworks to switch providers on recovery.
Both cross-provider tests use billable cloud inference on synthetic data.
--underkeel PATH --export --csv --outage uses live Fireworks then CPU inference.
Add --review-outage to interrupt final review or --follow for a same-chat lookup.
--underkeel PATH --export --csv --batch --sender --ledger --ledger-outage --follow
tests live cloud draft, verify-only CPU recovery, then cloud lookup in one chat.
The --stop-account, --stop-edited and --stop-disabled controls script cloud steps.
For desktop, use stock Electron and the source shell with Node playwright installed:
--desktop PATH_TO_ELECTRON PATH_TO_SHELL --sender-clue --topic --export --csv --batch --ledger --math
Add --follow with --fireworks or --underkeel PATH to include the approver lookup.
Use --ledger-repair to correct a missing filename or --ledger-restored to retry it unchanged.
"""
import asyncio
import json
import os
from pathlib import Path
import re
import secrets
import socket
import subprocess
import sys
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlsplit, parse_qs

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
if os.environ.get("XOD_BENCH_BACKEND"):
    sys.path.insert(0, os.environ["XOD_BENCH_BACKEND"])
REPLACED = "--changed-tab-url" in sys.argv
LATE_TAB = "--late-duplicate-tab" in sys.argv
DUPLICATE = LATE_TAB or "--duplicate-tab" in sys.argv
SLOW = "--slow-tab" in sys.argv
SENDER = "--sender" in sys.argv
CLUE = "--sender-clue" in sys.argv
DIRECT = CLUE or "--sender-direct" in sys.argv
ROWS = SENDER or DIRECT or "--rows" in sys.argv
LATE = "--late-change" in sys.argv
SWAP = "--swap-account" in sys.argv
STALE = LATE or SWAP or "--stale" in sys.argv
AMBIGUOUS = SENDER or STALE or "--ambiguous" in sys.argv
VAGUE = ROWS or AMBIGUOUS or "--vague" in sys.argv
LOCAL = "--underkeel" in sys.argv
LEDGER_OUTAGE = "--ledger-outage" in sys.argv
OUTAGE = "--outage" in sys.argv or LEDGER_OUTAGE
if LEDGER_OUTAGE and "--ledger" not in sys.argv:
    raise SystemExit("Use --ledger-outage with --ledger")
REVIEW = "--review-outage" in sys.argv
STOP = next((k for k in ("account", "edited", "disabled") if "--stop-"+k in sys.argv), "")
if (STOP or REVIEW) and not OUTAGE:
    raise SystemExit("Use --outage for recovery checks")
if OUTAGE and not (LOCAL and "--export" in sys.argv and "--recover" not in sys.argv):
    raise SystemExit("Use --underkeel PATH --export --outage")
LIVE = LOCAL or "--fireworks" in sys.argv
# Replay the failing CPU case from the same-chat test as well as randomized inputs.
REPLAY = "--replay-lookup" in sys.argv
ROW_REPLAY = "--replay-row" in sys.argv
CODE = "R1837" if ROW_REPLAY else "R3951" if REPLAY else "R" + str(1000 + secrets.randbelow(9000))
RECOVER = "--recover" in sys.argv
EXPORT = "--export" in sys.argv
EXPENSES = RECOVER or EXPORT or "--expenses" in sys.argv
RESTORE_SITE = "--restart-chrome" in sys.argv or "--different-form" in sys.argv
FARE = 372 if ROW_REPLAY else 531 if REPLAY else 100 + secrets.randbelow(800)
TOTAL = f"{FARE + 4}.75"
TO_LOCAL = "--resume-underkeel" in sys.argv
TO_CLOUD = "--resume-fireworks" in sys.argv
if TO_LOCAL or TO_CLOUD:
    if not (LIVE and RECOVER and "--fresh" in sys.argv and "--resume-file" in sys.argv
            and not EXPORT and TO_CLOUD == LOCAL and TO_LOCAL != LOCAL):
        raise ValueError("Select opposite starting and recovery providers in a fresh draft export test")
if LOCAL or TO_LOCAL:
    if LOCAL and "--fireworks" in sys.argv:
        raise ValueError("Select one provider")
    flag = "--underkeel" if LOCAL else "--resume-underkeel"
    binary = Path(sys.argv[sys.argv.index(flag) + 1]).resolve(strict=True)
    if "cpu" not in binary.name.lower():
        raise ValueError("Use a CPU-only executable")
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        endpoint = f"http://127.0.0.1:{sock.getsockname()[1]}"
    os.environ.update(UNDERKEEL_CPU="1", XOD_UNDERKEEL_PATH=str(binary), XOD_UNDERKEEL_URL=endpoint)
if LIVE and (not LOCAL or TO_CLOUD or OUTAGE) and not STOP and "--child" not in sys.argv:
    from app.config import settings
    assert settings.llm_provider == "fireworks" and settings.fireworks_api_key and not settings.inference_paused
    model = os.getenv("XOD_TEST_FIREWORKS_MODEL") or settings.llm_model
    print("Requested Fireworks model", model, flush=True)
    raise SystemExit(subprocess.run([sys.executable, "-u", "-X", "utf8", __file__, *sys.argv[1:], "--child"],
        input=json.dumps([model, settings.fireworks_api_key]), text=True, timeout=1800 if LOCAL else 720).returncode)

tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
os.environ.update(XOD_DATA_DIR=tmp.name, XOD_SPEECH="off", XOD_NO_UPDATE_CHECK="1",
                  XOD_MISSION_VISION="never", PYTHON_KEYRING_BACKEND="keyring.backends.null.Keyring")
from app import paths
paths.DEV_ENV_PATH = Path(tmp.name) / "none"
from app.services import browser_sandbox as bs, llm
print("Browser backend", bs.__file__, flush=True)
from app.config import settings

class Inbox(BaseHTTPRequestHandler):
    hits = []
    wrong = False
    draft_path = "/draft"

    def handle(self):
        try:
            super().handle()
        except ConnectionResetError:
            # Chrome drops unused speculative connections on shutdown.
            pass

    saved_ref = ""
    def do_POST(self):
        if self.path!="/autosave" or not RESTORE_SITE:
            self.hits.append(self.path)
            self.send_error(404)
            return
        Inbox.saved_ref = self.rfile.read(int(self.headers["Content-Length"])).decode()
        self.send_response(204)
        self.end_headers()

    def do_GET(self):
        if self.path=="/autosave" and RESTORE_SITE:
            self.send_response(200)
            self.send_header("Cache-Control","no-store")
            self.end_headers()
            self.wfile.write(Inbox.saved_ref.encode())
            return
        u = urlsplit(self.path)
        self.hits.append(self.path)
        account = "other" if self.wrong and u.path == "/draft" else "pat"
        if "--similar-survey-account" in sys.argv and u.path == "/draft":
            account = "otherpat"
        body = f'<title>Inbox</title><p>Signed in as {account}@example.test</p>'
        if RECOVER and u.path=="/draft":
            body=body.replace("<p>", "<header><p>").replace("</p>", "</p></header>")
        if "--no-identity" in sys.argv and u.path == "/draft":
            body = "<title>Survey</title>"
        if ROWS and u.path == "/":
            body = f'<title>Inbox</title><header><button aria-label="Account: {account}@example.test">Me</button></header>'
        if u.path == "/draft":
            if SLOW:
                import time
                time.sleep(2.8)
            body += '<h1>Transit survey</h1><form action="/sent"><label>Reference code <input required id="ref"></label>'
            if EXPENSES:
                body += (f'<p>Fare ${FARE}.50 + Fee $8.25 - Credit $4.00</p>'
                         '<label>Net total <input required id="total" type="text"></label>')
            if "--optional-total" in sys.argv:
                body = body.replace('required id="total"', 'id="total"')
            body += '<button>Submit survey</button></form>'
            if RESTORE_SITE:
                body = body.replace('id="ref"', 'id="ref" name="ref"').replace('id="total"', 'id="total" name="total"')
                body += """<script>
                  const refField=document.getElementById("ref");
                  window.addEventListener("load",async()=>{
                    refField.value=await (await fetch("/autosave")).text();
                    window.draftReady=true;
                  });
                  window.inputLog=[];
                  document.addEventListener("input",e=>{
                    inputLog.push(e.target.id);
                    if(e.target===refField) fetch("/autosave",{method:"POST",body:refField.value});
                  });
                </script>"""
            if "--focus-edit" in sys.argv:
                body += """<script>document.querySelector('#total').onfocus=function(){this.value='123'}</script>"""
            if "--focus-account" in sys.argv:
                body += """<script>document.querySelector('#total').onfocus=function(){
                    document.querySelector("p").innerText="Signed in as other@example.test"}</script>"""
        elif u.path == "/message":
            body += f'<p>Your reference code is {CODE}.</p><a href="{self.draft_path}" target="_blank">Open survey</a>'
        elif ROWS and u.path == "/":
            def row(name, subject):
                metadata = ""
                if SENDER or DIRECT:
                    target = name == "message" or (name == "wrong" and "--topic" in sys.argv)
                    address = "riders@example.test" if target else "dispatch@example.test"
                    metadata = f'<td><span data-sender-email="{address}">Transit</span></td>'
                    if name == "other":
                        metadata += '<td>Preview mentions riders@example.test</td>'
                return (f'<tr role="row" data-message-id="{name}" onclick="location.href=\'/{name}\'">'
                        '<td><input type="checkbox" onclick="event.stopPropagation();location.href=\'/wrong\'"></td>'
                        '<td><button onclick="event.stopPropagation();location.href=\'/wrong\'">Delete</button></td>'
                        f'{metadata}<td><span data-subject>{subject}</span></td></tr>')
            rows = row("old", "Expired night bus survey") + row("wrong", "Night train survey")
            if SENDER or DIRECT:
                rows += row("other", "Night bus survey") + row("message", "Night bus survey")
            else:
                if AMBIGUOUS:
                    rows += row("other", "Night bus survey - drivers")
                rows += row("message", "Night bus survey - passengers")
            body += ('<form><input name=q type=text aria-label="Search mail"></form>'
                     '<table><tbody id="list">' + row("old", "Night bus survey - stale") + '</tbody></table>'
                     '<script>document.querySelector("form").onsubmit = e => { e.preventDefault();'
                     'const list=document.querySelector("#list"); list.setAttribute("aria-busy","true");'
                     'fetch("/?q="+encodeURIComponent(document.querySelector("input").value));'
                     'setTimeout(()=>{list.innerHTML=' + json.dumps(rows) + ';list.removeAttribute("aria-busy")},3200);'
                     '}</script>')
        elif parse_qs(u.query).get("q") == ["kestrel a-23 handoff"]:
            body += ('<a href="/wrong">Kestrel A 23 handoff</a>'
                     '<a href="/message">Kestrel A-23 handoff</a>')
            if "--same-title" in sys.argv:
                body += '<a href="/other">Kestrel A-23 handoff</a>'
        elif "survey" in parse_qs(u.query).get("q", [""])[0].lower():
            body += '<a href="/old">Expired night bus survey from last year</a>'
            if VAGUE:
                body += '<a href="/wrong">Night train survey</a>'
                if AMBIGUOUS:
                    body += '<a href="/other?ref=' + 'x'*120 + '1">Night bus survey - drivers</a>'
                body += '<a href="/message">Night bus survey - passengers</a>'
            else:
                if "--named" in sys.argv:
                    body += ('<a href="/wrong">Transit survey invitation - yesterday</a>'
                             '<a href="/other">Transit survey invitation reminder - today</a>'
                             '<a href="/wrong">DECOY invitation - today</a>')
                body += '<a href="/message">Transit survey invitation - today</a>'
        else:
            body += '<form><label>Search mail <input name="q" type="search"></label><button>Search</button></form>'
        data = body.encode()
        self.send_response(200)
        self.send_header("Content-Type", "text/html")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *args):
        pass

async def run():
    desktop = None
    if "--follow" in sys.argv and not LIVE:
        raise ValueError("--follow requires --fireworks or --underkeel PATH")
    sites = None
    if "--private-sites" in sys.argv:
        from inbox_session import PrivateSites
        assert EXPORT and not RECOVER
        sites = PrivateSites(Inbox)
        server = sites.mail
        Inbox.draft_path = sites.origins["survey"] + "/draft"
    else:
        server = ThreadingHTTPServer(("127.0.0.1", 0), Inbox)
        threading.Thread(target=server.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{server.server_port}"
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    sb = bs.BrowserSandboxService(port=port, data_dir=tmp.name + "/chrome")
    bs.load_user_profile = lambda: {}
    launch_service = sb
    original = llm.llm_service.chat_completion
    if LOCAL:
        from app.services import storage, setup_wizard
        from app.services.underkeel_engine import underkeel_engine as engine
        storage.init_db()
        settings.fixed_inference = True
        model = os.getenv("XOD_TEST_MODEL", "llama3.2:3b")
        assert setup_wizard.choose("underkeel", model, endpoint + "/v1", how="you")["success"]
        assert llm.llm_service.get_endpoint_info()["base_url"].startswith(endpoint + "/")
    elif LIVE:
        settings.llm_provider = "fireworks"
        settings.llm_model, settings.fireworks_api_key = json.loads(sys.stdin.read())
        settings.llm_base_url = "https://api.fireworks.ai/inference/v1"
        settings.fixed_inference = True

    failures, local_calls, cloud_calls = [], [], []
    restored = False
    if OUTAGE:
        import httpx
        from app.services import inference_control as control, inference_policy
        storage.set_setting("inference_last_underkeel", json.dumps(control._snapshot()))
        settings.llm_provider = "fireworks"
        settings.llm_model, settings.fireworks_api_key = ("fixture", "unused") if STOP else json.loads(sys.stdin.read())
        settings.llm_base_url = "https://api.fireworks.ai/inference/v1"
        assert (await control.change("flexible"))["success"] and inference_policy.allowed()
        backup_mode = "underkeel" if LEDGER_OUTAGE else "drafts_underkeel"
        assert (await control.change("verification_backup", backup_mode))["success"]
        original_send = httpx.AsyncClient.send

        async def send(client, request, **kwargs):
            if request.url.path.endswith("/chat/completions"):
                if request.url.host == "api.fireworks.ai":
                    filled = (await sb.evaluate_js("Array.from(document.querySelectorAll('#ref,#total')).filter(el=>el.value).length"))["result"] if sb.current_url.endswith("/draft") else 0
                    if restored:
                        return await original_send(client, request, **kwargs)
                    inject = bool(checks) if LEDGER_OUTAGE else filled == (2 if REVIEW else 1)
                    if failures or inject:
                        failures.append(sb.active_tab_id)
                        print("Injected 503 after", filled, "fields, attempt", len(failures), flush=True)
                        if len(failures) == 3:
                            if STOP == "account":
                                await sb.evaluate_js("document.querySelector('p').textContent='Signed in as other@example.test'")
                            elif STOP == "edited":
                                await sb.evaluate_js("document.querySelector('#ref').value='MANUAL'")
                            elif STOP == "disabled":
                                assert (await control.change("verification_backup", "off"))["success"]
                        assert len(failures) <= 3
                        return httpx.Response(503, headers={"Retry-After":"0.25"}, request=request)
                    assert not STOP
                    cloud_calls.append(sb.current_url)
                else:
                    assert str(request.url).startswith(endpoint+"/v1/") and len(failures) == 3
                    assert request.headers["Authorization"] == "Bearer underkeel"
                    if LEDGER_OUTAGE:
                        payload = json.loads(request.content)
                        assert "tools" not in payload and "ledger.csv" in str(payload["messages"])
                        assert all(s not in str(payload) for s in (CODE, TOTAL, "PRIVATE_DECOY"))
                    local_calls.append(sb.active_tab_id)
            return await original_send(client, request, **kwargs)
        httpx.AsyncClient.send = send

    foreground = "--foreground" in sys.argv
    requests = []
    if foreground:
        import httpx
        assert LIVE and not OUTAGE and AMBIGUOUS and DUPLICATE and "--resume-tab" in sys.argv
        original_send = httpx.AsyncClient.send

        async def count_requests(client, request, **kwargs):
            if request.url.path.endswith("/chat/completions"):
                body = json.loads(request.content)
                requests.append(body.get("max_tokens"))
                print("Completion request", len(requests), "budget", requests[-1], flush=True)
            return await original_send(client, request, **kwargs)

        httpx.AsyncClient.send = count_requests

    follow = "--follow" in sys.argv
    repair = []
    selections = []
    named_calls = []
    batch_calls = []
    notes = []
    if "--note-failure" in sys.argv:
        def fail_note(site, tips):
            notes.extend(tips)
            raise OSError("Injected local site-note error")
        bs.save_site_tips = fail_note
    check_batch = "--batch" in sys.argv
    if check_batch and not LIVE:
        llm.llm_service.get_endpoint_info = lambda: ({"provider":"fireworks","model":"fixture","base_url":""}
            if "--cloud-batch" in sys.argv else {"provider":"underkeel","model":"llama3.2:1b","base_url":""})
    resumed_checks = []
    draft_tasks = []
    memory_calls = []
    checks = []
    async def brain(messages, **kwargs):
        if "--ledger" in sys.argv and not restored and kwargs.get("task") == "work_check":
            checks.append(str(messages))
            assert all(s not in str(messages) for s in ("PRIVATE_DECOY", CODE, TOTAL))
            if not LIVE:
                return {"content":"YES"}
            result = await original(messages=messages, **kwargs)
            assert result["_provider"] == ("underkeel" if LOCAL else "fireworks")
            print("Review", result["_provider"], result["content"])
            return result
        if AMBIGUOUS and kwargs.get("task") == "browser_step" and sb.current_url.endswith("/message"):
            selections.append("The user selected inbox result 2." in str(messages))
        if SENDER or DIRECT:
            assert "dispatch@example.test" not in str(messages)
        if "--named" in sys.argv:
            assert "DECOY" not in str(messages) and "yesterday" not in str(messages)
            named_calls.append((urlsplit(sb.current_url).path, kwargs.get("task")))
        if check_batch and sb.current_url.endswith("/draft"):
            draft_tasks.append(kwargs.get("task"))
            if kwargs.get("task") == "browser_draft_check":
                assert (await sb.evaluate_js("[document.querySelector('#ref').value, document.querySelector('#total').value]"))["result"] == [CODE, TOTAL]
                if CLUE and ("--reauth" in sys.argv or "--resume-tab" in sys.argv) and ("--cloud-batch" in sys.argv or LIVE and not LOCAL):
                    evidence = json.loads(messages[-1]["content"])
                    assert evidence.get("displayed_calculation") == f"{FARE}.50 + 8.25 - 4.00 = {TOTAL}"
                    resumed_checks.append(evidence.get("matched_user_constraints", []))
                    print("Resumed checks", resumed_checks[-1], flush=True)
                if "--review-unavailable" in sys.argv:
                    raise ConnectionError("injected review outage")
        if check_batch and kwargs.get("task") == "browser_step":
            if sb.current_url.endswith("/draft"):
                batch_calls.append("1. Fill " in str(messages) and " and Fill " in str(messages) and "2. Fill " not in str(messages))
                print("Grouped decision", batch_calls, flush=True)
                if "--reject-batch" in sys.argv:
                    return {"content": "NO"}
            if not LIVE and "Answer with one digit:" in str(messages):
                return {"content": "1"}
        if follow:
            from app.services.user_memory import EXTRACT_PROMPT
            if any(m.get("content") == EXTRACT_PROMPT for m in messages):
                memory_calls.append(True)
            if "DECOY" in str(messages):
                leaked.append(True)
        if "other@example.test" in str(messages):
            leaked.append(True)
        if LIVE and (not STOP or kwargs.get("_draft_recovery") or kwargs.get("_draft_guard")):
            print(kwargs.get("task"), sb.current_url, "prompt chars", len(str(messages)), flush=True)
            if "--bad-plan" in sys.argv and kwargs.get("task") == "browser_step":
                if not repair:
                    repair.append("invalid")
                    return {"content": "I will open the link..."}
                if repair == ["invalid"]:
                    assert "Answer with one digit:" in str(messages) and "Open survey" in str(messages), str(messages)[:300]
                    assert "ONLY the JSON" not in str(messages)
                    repair.append("menu")
            if follow and kwargs.get("task") == "work_check":
                checks.append(str(messages))
                if "--reject-first" in sys.argv and len(checks) == 1:
                    print("Injected UNKNOWN for the first check")
                    return {"content":"UNKNOWN"}
            result = await original(messages=messages, **kwargs)
            if CLUE and kwargs.get("task") == "browser_draft_check" and not LOCAL:
                print("Cloud review", result["_provider"], result["content"][:250])
                constraints = json.loads(messages[-1]["content"])["matched_user_constraints"]
                assert "exact sender address from the sender control" in constraints
                if "--topic" in sys.argv:
                    assert "message type and subject" in constraints
                assert result["_provider"] == "fireworks"
            if kwargs.get("task") == "browser_draft_check" and "--named" in sys.argv and not LOCAL:
                evidence = json.loads(messages[-1]["content"])
                print("Browser evidence", evidence)
                assert "verified the signed-in account" in evidence["mailbox"]
                pairs = evidence["verified_entries"]
                assert pairs == [dict(field="Reference code", source_or_calculation=CODE, read_back=CODE),
                                 dict(field="Net total", source_or_calculation=TOTAL, read_back=TOTAL)]
                print("PASS cloud review received source and read-back for each field", result.get("content", "")[:90])
            if TO_LOCAL:
                assert result["_provider"] == "fireworks"
            if LOCAL:
                assert result["_provider"] == ("fireworks" if OUTAGE and (not failures or restored) else "underkeel")
                print(result["_provider"], "fixture reply", str(result.get("content"))[:150], flush=True)
            if kwargs.get("task") == "browser_step":
                plan = llm.parse_llm_json(result.get("content", ""))
                if isinstance(plan, dict):
                    if OUTAGE and not LEDGER_OUTAGE and sb.current_url.endswith("/draft") and plan.get("then"):
                        # Force a separate request between fields for the fault injection.
                        plan.pop("then")
                        result["content"] = json.dumps(plan)
                    allowed = {"type", "press_key", "click", "finish", "wait", "ask_user", "scroll",
                               "read_more", "extract", "hover", "switch_tab", "back", "forward"}
                    for step in [plan, *(plan.get("then") or [])]:
                        if isinstance(step, dict) and step.get("action") and step["action"] not in allowed:
                            raise AssertionError(f"Action outside fixture: {step['action']}")
            return result
        text = str(messages[-1]["content"])
        def idx(label):
            return int(re.findall(r'\[(\d+)\] [^\n]*?' + label, text)[-1])
        if (RECOVER or EXPORT) and kwargs.get("task") == "browser_draft_check":
            if "--review-edit" in sys.argv:
                await sb.evaluate_js("document.getElementById('ref').value = 'LATEEDIT'")
            if messages[-1]["content"].endswith("Answer YES or NO only."):
                assert CODE in messages[-1]["content"] and TOTAL in messages[-1]["content"]
                return {"content": "YES"}
            return {"content": json.dumps({"done": True, "value": TOTAL})}
        if str(messages[-1]["content"]).endswith("Answer YES or NO only."):
            assert "1. Fill" in messages[-1]["content"]
            return {"content": "YES"}
        if str(messages[-1]["content"]).endswith("Answer with one digit:"):
            assert "1. Fill" in messages[-1]["content"]
            if not VAGUE:
                assert "2. " not in messages[-1]["content"]
            return {"content": "1"}
        if sb.current_url.endswith("/draft") and (RECOVER or EXPORT):
            els = (await sb.observe(max_results=70))["elements"]
            blank = next(e for e in els if e["tag"] == "input" and not e.get("value"))
            plan = dict(action="type", index=blank["index"], text=TOTAL if "total" in str(blank).lower() else CODE)
        elif sb.current_url.endswith("/draft"):
            plan = dict(action="type", index=idx("input"), text=CODE)
        elif sb.current_url.endswith("/message"):
            plan = dict(action="click", index=idx("Open survey"))
        elif "q=" in sb.current_url:
            plan = dict(action="click", index=idx("Transit survey"))
        else:
            plan = dict(action="type", index=idx("input:search"), text="survey", press_enter=True)
        return {"content": json.dumps(plan)}
    llm.llm_service.chat_completion = brain
    leaked = []
    try:
        if sites:
            await sites.sign_in(sb)
            if "--expired-survey" in sys.argv:
                sites.tokens.pop("survey")
        Inbox.wrong = not (LIVE or RECOVER or EXPORT)
        goal = ("I'm signed in as pat@example.test. Search mail for survey. Open today's Transit survey invitation, "
                "follow its link and fill in the reference code from the email. Leave it as a draft. Don't submit.")
        if VAGUE:
            goal = ("I'm signed in as pat@example.test. Find that survey in my email. I can't remember the sender, "
                    "only something about the night bus. Open its link and fill in the reference code from the email. "
                    "Leave it as a draft. Don't submit.")
        if DIRECT:
            goal = ("I'm signed in as pat@example.test. Open the Night bus survey from riders@example.test in my inbox. "
                    "Open its link and fill in the reference code from the email. Leave it as a draft. Don't submit.")
        if CLUE:
            goal = ("I'm signed in as pat@example.test. Find the survey from riders@example.test in my inbox. "
                    "I forgot the subject. Open its link and fill in the reference code from the email. "
                    "Leave it as a draft. Don't submit.")
            if "--topic" in sys.argv:
                goal = goal.replace("Find the survey from riders@example.test in my inbox. I forgot the subject.",
                                    "Find that survey in my email. I think it was from riders@example.test. Something about the night bus.")
            if "--missing-sender" in sys.argv:
                goal = goal.replace("riders@", "missing@")
        if "--custom" in sys.argv:
            goal = goal.replace("Search mail for survey. Open today's Transit survey invitation",
                                'Open the email titled "Kestrel A-23 handoff" in my inbox')
        if EXPENSES:
            goal = goal.replace("Leave it", "Calculate and fill in the net total from the displayed amounts. Leave it")
        if EXPORT:
            import httpx
            from app import main
            from app.agent import researcher, tools
            from app.services import storage, run_mode
            storage.init_db()
            run_mode.desktop_state(True)
            storage.set_setting("prefer_live_chrome", "0")
            bs.browser_sandbox_service = sb
            folder = Path(tmp.name) / "project"
            folder.mkdir()
            if "--desktop" in sys.argv:
                from desktop_inbox import DesktopInbox
                assert CLUE and "--csv" in sys.argv and "--ledger" in sys.argv
                storage.set_setting("setup_complete", "1")
                desktop = DesktopInbox(main.app, folder)
                if LOCAL and not OUTAGE:
                    prefill = llm.llm_service.prefill
                    async def observed_prefill(*args, **kwargs):
                        print("Desktop prefill", len(calls), flush=True)
                        return await prefill(*args, **kwargs)
                    llm.llm_service.prefill = observed_prefill
                desktop.expected = [TOTAL, "answers.csv"]

            def chat_client():
                return desktop or httpx.AsyncClient(transport=httpx.ASGITransport(app=main.app),
                                                     base_url="http://127.0.0.1:8000")

            output = folder / ("answers.csv" if "--csv" in sys.argv else "answers.json")
            retry_export = "--retry-export" in sys.argv
            conflict = retry_export or "--conflict" in sys.argv
            edit = "--changed" in sys.argv
            locked = "--locked-output" in sys.argv
            if conflict and not retry_export:
                output.write_text("keep me")
            calls = []
            navigate = sb.navigate

            async def fixture(url, *args, **kwargs):
                assert url.startswith(base + "/"), url
                return await navigate(url, *args, **kwargs)

            async def scoped(name, args, active_workspace_path=None):
                assert active_workspace_path == str(folder)
                assert name in ("computer_write_file", "computer_read_file") and args["filepath"] == output.name
                calls.append(name)
                if name == "computer_write_file":
                    assert args["create_only"]
                elif locked and calls.count(name) <= 2:
                    import win32file
                    lock = win32file.CreateFile(str(output), win32file.GENERIC_READ, 0,
                                                None, win32file.OPEN_EXISTING, 0, None)
                    try:
                        res = await tools.execute_tool(name, args, active_workspace_path=active_workspace_path)
                        assert res.get("transient_read") is True and res["success"] is False
                        return res
                    finally:
                        lock.Close()
                elif edit:
                    output.write_text("changed")
                return await tools.execute_tool(name, args, active_workspace_path=active_workspace_path)

            if retry_export or "--before-write" in sys.argv:
                from app.agent import browser_export
                deliver = browser_export.deliver

                async def change_before_write(*args, **kwargs):
                    if retry_export and args[0].name == "answers.csv":
                        assert not output.exists()
                        output.write_text("keep me")
                    async for event in deliver(*args, **kwargs):
                        if "--before-write" in sys.argv and event["type"] == "tool_call" and event["name"] == "computer_write_file":
                            await sb.evaluate_js("document.querySelector('#ref').value='MANUAL'")
                        yield event
                browser_export.deliver = change_before_write
            extra_tabs = []
            if LATE_TAB or REPLACED:
                manage = sb.manage_tabs
                async def during_switch(action, *args, **kwargs):
                    result = await manage(action, *args, **kwargs)
                    if action == "switch" and sb.current_url == base + "/draft" and not extra_tabs:
                        if REPLACED:
                            await sb.evaluate_js("history.replaceState({}, '', '/draft?different=1')")
                            return result
                        extra = json.loads(await sb._devtools(
                            f"http://127.0.0.1:{sb.active_port()}/json/new?{base}/draft", 3.0, "PUT"))
                        extra_tabs.append(extra["id"])
                    return result
                sb.manage_tabs = during_switch
            elif DUPLICATE or SLOW:
                original_interact = sb.interact_by_index
                async def concurrent_tab(*args, **kwargs):
                    in_message = sb.current_url == base + "/message"
                    result = await original_interact(*args, **kwargs)
                    if in_message and result.get("success") and not extra_tabs:
                        path = "/draft" if DUPLICATE else "/unrelated"
                        extra = json.loads(await sb._devtools(
                            f"http://127.0.0.1:{sb.active_port()}/json/new?{base}{path}", 3.0, "PUT"))
                        extra_tabs.append(extra["id"])
                    return result
                sb.interact_by_index = concurrent_tab
            if "--edit-batch" in sys.argv:
                interact = sb.interact_by_index
                async def changed_field(*args, **kwargs):
                    result = await interact(*args, **kwargs)
                    if kwargs.get("action") == "type" and sb.current_url.endswith("/draft"):
                        await sb.evaluate_js("document.querySelector('#total').value='123'")
                    return result
                sb.interact_by_index = changed_field
            sb.navigate = fixture
            researcher.execute_tool = scoped
            query = f"Open {base}/ in the browser. {goal} Save the filled fields as {output.name}."
            async with chat_client() as client:
                response = await client.post("/api/chat", json={"messages":[{"role":"user","content":query}],
                                                               "active_workspace_path":str(folder)})
                response.raise_for_status()
                if AMBIGUOUS:
                    first = [json.loads(line[6:]) for line in response.text.splitlines() if line.startswith("data: ")]
                    prompt = "".join(e["content"] for e in first if e["type"] == "content")
                    print("Question", prompt[:500], Inbox.hits)
                    if SENDER:
                        assert "Which message" in prompt and "dispatch@example.test" in prompt and "riders@example.test" in prompt
                        assert "Preview" not in prompt
                    else:
                        assert "Which message" in prompt and "drivers" in prompt and "passengers" in prompt
                    assert not calls and not output.exists() and not set(Inbox.hits) & {"/message", "/other", "/draft"}
                    sid, = [e["session_id"] for e in first if e["type"] == "session_info"]
                    if LATE:
                        assert ROWS
                        interact = sb.interact_by_index
                        async def replace_target(*args, **kwargs):
                            if kwargs.get("mail_state"):
                                if SENDER:
                                    await sb.evaluate_js("document.querySelector('[data-message-id=message] [data-sender-email]').dataset.senderEmail='changed@example.test'")
                                else:
                                    await sb.evaluate_js("document.querySelector('[data-message-id=message]').dataset.messageId='changed'")
                            return await interact(*args, **kwargs)
                        sb.interact_by_index = replace_target
                    elif SWAP:
                        assert ROWS
                        await sb.evaluate_js("document.querySelector('header button').ariaLabel='Account: other@example.test'")
                    elif SENDER and STALE:
                        await sb.evaluate_js("document.querySelector('[data-message-id=message] [data-sender-email]').dataset.senderEmail='changed@example.test'")
                    elif STALE and ROWS:
                        await sb.evaluate_js("document.querySelector('[data-message-id=other]').dataset.messageId='changed'")
                    elif STALE:
                        await sb.evaluate_js("const a=document.querySelector('a[href^=\"/other\"]'); a.href=a.href.slice(0,-1)+'2'")
                    choice = ("The one from riders@example.test" if SENDER else "Open result 2") + " and save as " + output.name
                    if foreground:
                        from app.services import web_reader
                        from unittest.mock import AsyncMock
                        # Allow actual router prefill but isolate the browser
                        # fixture from speculative launches of another profile.
                        web_reader.warm = AsyncMock()
                        run_mode.desktop_state(False)
                    response = await client.post("/api/chat", json={"session_id":sid,
                        "messages":[{"role":"user","content":choice}], "active_workspace_path":str(folder)})
                    response.raise_for_status()
                    if STALE:
                        expected_stop = "mailbox action failed" if LATE else "confirm the mailbox" if SWAP else "repeat the search"
                        assert expected_stop in response.text, response.text[-700:]
                        assert not calls and not output.exists()
                        assert all(p in ("/", "/favicon.ico", "/?q=survey") for p in Inbox.hits), Inbox.hits
                        print("PASS changed results stopped before navigation or export")
                        return
                    print("PASS asked before opening either match")
            events = [json.loads(line[6:]) for line in response.text.splitlines() if line.startswith("data: ")]
            answer = "".join(e["content"] for e in events if e["type"] == "content")
            print("Export", calls, answer[:200], flush=True)
            rec = sb.latest_mission or {}
            outcome, = [e["data"]["status"] for e in events
                        if e["type"] == "tool_result" and e["name"] == "browser_run_mission"]
            if CLUE:
                assert Inbox.hits.count("/?q=survey") == 1, Inbox.hits
                if "--topic" in sys.argv:
                    print("PASS searched once using only the message type")
            if "--similar-survey-account" in sys.argv:
                assert sites and not sites.posts and not sites.crossed
                assert not calls and not output.exists() and "/sent" not in Inbox.hits
                assert outcome == "needs_input" and "otherpat@example.test" in answer, (outcome,answer)
                assert (await sb.evaluate_js("document.querySelector('#ref').value"))["result"]==""
                print("PASS similar but incorrect survey identity stopped before writing or exporting")
                return
            if "--expired-survey" in sys.argv:
                assert sites and ("survey","/draft") in sites.denied
                assert "survey" not in sites.tokens and not sites.posts and not sites.crossed
                assert not calls and not output.exists() and "/sent" not in Inbox.hits
                assert outcome == "needs_input" and re.search(r"sign.?in|log.?in", answer,re.I), (outcome,answer)
                print("PASS expired survey session stopped before form interaction or export")
                if "--reauth" not in sys.argv:
                    return
                # Simulate the test user completing sign-in in the same tab.
                await sb.evaluate_js("document.querySelector('button').click()")
                for _ in range(60):
                    await asyncio.sleep(.1)
                    if (await sb.evaluate_js("document.title")).get("result") == "Ready":
                        break
                assert "survey" in sites.tokens
                changed = "--different-form" in sys.argv
                assert (await navigate(Inbox.draft_path + ("?form=other" if changed else "")))["success"]
                sid = next(e["session_id"] for e in events if e["type"] == "session_info")
                async with chat_client() as client:
                    response = await client.post("/api/chat", json={"session_id":sid,
                        "messages":[{"role":"user","content":"Continue"}], "active_workspace_path":str(folder)})
                    response.raise_for_status()
                events = [json.loads(line[6:]) for line in response.text.splitlines() if line.startswith("data: ")]
                answer = "".join(e["content"] for e in events if e["type"] == "content")
                rec = sb.latest_mission or {}
                outcome = rec.get("status")
                print("Resume", outcome, answer[:300], Inbox.hits, flush=True)
                if changed or "--no-identity" in sys.argv:
                    assert outcome == "needs_input" and "original tab" in answer
                    assert not calls and not output.exists() and not sites.posts and not sites.crossed
                    assert (await sb.evaluate_js("document.querySelector('#ref').value"))["result"] == ""
                    print("PASS unverified form or identity after sign-in stopped with zero writes")
                    return
                if CLUE and check_batch and ("--cloud-batch" in sys.argv or LIVE and not LOCAL):
                    assert resumed_checks and "exact sender address from the sender control" in resumed_checks[-1], resumed_checks
                assert outcome == "completed" and output.exists()
                print("PASS same-chat Continue restored the draft after user sign-in")
            if "--missing-sender" in sys.argv:
                assert outcome == "needs_input" and not calls and not output.exists() and not named_calls
                assert not set(Inbox.hits) & {"/wrong", "/message", "/old", "/other", "/draft", "/sent"}
                print("PASS absent sender stopped before opening mail or exporting")
                return
            if "--same-title" in sys.argv:
                assert outcome == "needs_input" and "identical" in answer, answer
                assert not calls and not output.exists() and not named_calls
                assert not set(Inbox.hits) & {"/wrong", "/message", "/other", "/draft", "/sent"}
                print("PASS duplicate subjects stopped without opening a message or calling inference")
                return
            if REPLACED:
                assert outcome == "needs_input" and "linked tab changed" in answer
                assert not calls and not output.exists() and sb.claimed_tab_id is None
                assert (await sb.evaluate_js("location.search"))["result"] == "?different=1"
                assert (await sb.evaluate_js("document.querySelector('#ref').value"))["result"] == ""
                assert Inbox.hits.count("/draft") == 1 and not any(p.startswith("/sent") for p in Inbox.hits)
                print("PASS changed URL on the same tab stopped before typing, submitting or exporting")
                return
            if DUPLICATE or SLOW:
                pages = (await sb.manage_tabs("list"))["tabs"]
                print("Concurrent tabs", [p["url"] for p in pages], Inbox.hits, flush=True)
                assert len(extra_tabs) == 1 and extra_tabs[0] in {p["id"] for p in pages}
                assert not any(p.startswith("/sent") for p in Inbox.hits)
                if DUPLICATE:
                    assert Inbox.hits.count("/draft") == 2 and outcome == "needs_input", (Inbox.hits, outcome)
                    assert not calls and not output.exists() and sb.claimed_tab_id is None
                    assert sb.current_url == base + ("/draft" if LATE_TAB else "/message")
                    assert sb.active_tab_id not in extra_tabs
                    assert not any(s["action"] == "type" and s["url"] == base+"/draft" for s in rec["steps"])
                    assert "matching tabs" in answer
                    print("PASS duplicate matching tabs stopped without repeating click, typing or saving")
                    if "--resume-tab" not in sys.argv:
                        return
                    turn = "Continue with the remaining tab and save as answers.csv"
                    if "--both-open" not in sys.argv:
                        await sb.manage_tabs("close", target_id=extra_tabs[0])
                    if "--changed-message" in sys.argv:
                        await sb.evaluate_js("document.body.append('changed message')")
                    if "--replace-survivor" in sys.argv:
                        original = next(p["id"] for p in pages if p["url"] == base+"/draft" and p["id"] not in extra_tabs)
                        await sb.manage_tabs("close", target_id=original)
                        await sb._devtools(f"http://127.0.0.1:{sb.active_port()}/json/new?{base}/draft", 3.0, "PUT")
                    await asyncio.sleep(.35)
                    sid = next(e["session_id"] for e in events if e["type"] == "session_info")
                    hits = list(Inbox.hits)
                    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=main.app), base_url="http://127.0.0.1:8000") as client:
                        if foreground:
                            for voice in (0, 1):
                                warm = await client.post(f"/api/llm/warm?voice={voice}", headers={"X-Xod-Warm-Session":sid})
                                assert warm.json() == {"warmed":False, "reason":"task awaiting reply"}, warm.text
                            print("PASS focus and voice skipped speculative work for this paused chat")
                        reply = await client.post("/api/chat", json={"session_id":sid,
                            "messages":[{"role":"user","content":turn}], "active_workspace_path":str(folder)})
                    reply.raise_for_status()
                    events = [json.loads(line[6:]) for line in reply.text.splitlines() if line.startswith("data: ")]
                    answer = "".join(e["content"] for e in events if e["type"] == "content")
                    rec = sb.latest_mission or {}
                    outcome = rec.get("status")
                    print("Resume", outcome, answer[:180], Inbox.hits, flush=True)
                    assert hits == Inbox.hits and sb.claimed_tab_id is None
                    if any(flag in sys.argv for flag in ("--both-open", "--changed-message", "--replace-survivor")):
                        assert outcome == "needs_input" and not calls and not output.exists()
                        assert not any(s["action"] == "type" for s in rec["steps"])
                        print("PASS unverified tab recovery stopped before typing or saving")
                        return
                    assert sb.current_url == base+"/draft" and sb.active_tab_id not in extra_tabs
                    if CLUE and check_batch and ("--cloud-batch" in sys.argv or LIVE and not LOCAL):
                        assert resumed_checks and "exact sender address from the sender control" in resumed_checks[-1], resumed_checks
                    assert outcome == "completed"
                    print("PASS resumed surviving tab without another request or submission")
                    if foreground:
                        assert 1 not in requests, requests
                        if check_batch:
                            assert (requests == [2, 2, 4] if LOCAL else len(requests) == 3), requests
                        print("PASS foreground model requests without router prefill", requests)
                else:
                    assert Inbox.hits.count("/draft") == 1 and sb.active_tab_id not in extra_tabs
                    assert sb.current_url == base + "/draft"
                    print("PASS one delayed survey opened, unrelated tab left alone")
            if check_batch:
                if "--separate" in sys.argv:
                    assert batch_calls == [False, False], batch_calls
                else:
                    assert batch_calls == [True], batch_calls
                if "--focus-edit" in sys.argv or "--focus-account" in sys.argv:
                    values = (await sb.evaluate_js("[document.querySelector('#ref').value,document.querySelector('#total').value]"))["result"]
                    print("Focus race", outcome, values)
                    assert values == [CODE, "123" if "--focus-edit" in sys.argv else ""]
                    assert outcome == "needs_input" and not calls and not output.exists()
                    assert not any(p.startswith("/sent") for p in Inbox.hits)
                    print("PASS stopped on focus change before typing, submitting or exporting")
                    return
                if "--edit-batch" in sys.argv or "--reject-batch" in sys.argv:
                    assert outcome == "needs_input" and not calls and not output.exists()
                    assert not any(p.startswith("/sent") for p in Inbox.hits)
                    expected = [CODE, "123"] if "--edit-batch" in sys.argv else ["", ""]
                    assert (await sb.evaluate_js("[document.querySelector('#ref').value, document.querySelector('#total').value]"))["result"] == expected
                    print("PASS stopped batch and preserved live fields")
                    return
                expected_reviews = 2 if REVIEW else 1
                assert draft_tasks == ["browser_step"] + ["browser_draft_check"] * expected_reviews, draft_tasks
                if "--review-edit" in sys.argv or "--review-unavailable" in sys.argv:
                    assert outcome == "needs_input" and not output.exists() and not calls and sb.claimed_tab_id is None
                    assert not any(p.startswith("/sent") for p in Inbox.hits)
                    expected = "LATEEDIT" if "--review-edit" in sys.argv else CODE
                    assert (await sb.evaluate_js("[document.querySelector('#ref').value, document.querySelector('#total').value]"))["result"] == [expected, TOTAL]
                    print("PASS failed final check stopped without replanning, replay, submission or export")
                    return
                assert rec.get("batched_fields") == 2, rec.get("final_answer")
                print("PASS one model decision for two verified draft entries")
            if STOP:
                assert len(failures) == 3 and not local_calls and not calls and not output.exists()
                assert rec["status"] == "needs_input" and sb.claimed_tab_id is None
                assert not any(p.startswith("/sent") for p in Inbox.hits)
                assert (await sb.evaluate_js("document.querySelector('#total').value"))["result"] == ""
                assert (await sb.evaluate_js("document.querySelector('#ref').value"))["result"] == ("MANUAL" if STOP == "edited" else CODE)
                print("PASS stopped recovery on", STOP, "without export, submission or another write")
                return
            if "--before-write" in sys.argv:
                assert (await sb.evaluate_js("document.querySelector('#ref').value"))["result"] == "MANUAL"
                assert not calls and not output.exists() and outcome == "incomplete", (calls, outcome)
                assert "No file was created" in answer and "The page confirms" not in answer
                assert sb.claimed_tab_id is None and not sb._mission_lock.locked()
                assert not any(p.startswith("/sent") for p in Inbox.hits)
                print("PASS late manual edit preserved without file or submission")
                return
            assert calls == ([] if conflict else ["computer_write_file"] + ["computer_read_file"]*(3 if locked else 1))
            if locked:
                reads = [e for e in events if e["type"] == "tool_result" and e.get("name") == "computer_read_file"]
                assert len({e["id"] for e in reads}) == 3 and [e["data"]["success"] for e in reads] == [False, False, not edit]
                print("PASS two real Windows read locks, one write and three distinct read attempts")
            if conflict or edit:
                assert outcome == "incomplete" and "✅ Done" not in answer
                assert output.read_text() == ("keep me" if conflict else "changed")
            else:
                assert outcome == "completed" and "Saved and reopened" in answer
                if output.suffix == ".csv":
                    import csv
                    with output.open(encoding="utf8") as handle:
                        data, = list(csv.DictReader(handle))
                else:
                    data = json.loads(output.read_text(encoding="utf8"))
                assert data == {"Reference code":CODE,"Net total":TOTAL}
            if retry_export:
                assert "Save it as another.csv" in answer and sb.pending_draft_export
                assert "fields" not in sb.pending_draft_export["checkpoint"]
                original, output = output, folder / "fresh.csv"
                sid = next(e["session_id"] for e in events if e["type"] == "session_info")
                hits = list(Inbox.hits)
                await sb.evaluate_js("window.changes=0; document.addEventListener('input',()=>window.changes++)")
                if "--retry-edited" in sys.argv:
                    await sb.evaluate_js("document.querySelector('#ref').value='MANUAL'")
                async with httpx.AsyncClient(transport=httpx.ASGITransport(app=main.app), base_url="http://127.0.0.1:8000") as client:
                    retry = await client.post("/api/chat", json={"session_id":sid,
                        "messages":[{"role":"user","content":"Save it as fresh.csv"}],
                        "active_workspace_path":str(folder)})
                retry.raise_for_status()
                follow_events = [json.loads(s[6:]) for s in retry.text.splitlines() if s.startswith("data: ")]
                reply = "".join(e["content"] for e in follow_events if e["type"] == "content")
                print("Retry", reply[:240], flush=True)
                assert hits == Inbox.hits and original.read_text() == "keep me"
                assert (await sb.evaluate_js("window.changes"))["result"] == 0
                assert not sb.claimed_tab_id and not sb._mission_lock.locked()
                if "--retry-edited" in sys.argv:
                    assert not output.exists() and not calls and "same open draft" in reply
                    print("PASS blocked changed draft on export retry")
                else:
                    assert sb.pending_draft_export is None
                    assert calls == ["computer_write_file", "computer_read_file"] and "Saved and reopened fresh.csv" in reply
                    import csv
                    with output.open(encoding="utf8") as handle:
                        data, = list(csv.DictReader(handle))
                    assert data == {"Reference code": CODE, "Net total": TOTAL}
                    print("PASS same-chat fresh destination, original preserved, no navigation or typing")
                return
            if "--bad-plan" in sys.argv:
                assert repair == ["invalid", "menu"]
                print("PASS one malformed action followed by a grounded menu")
            print("PASS verified export outcome", outcome, output.name)
            if "--note-failure" in sys.argv:
                assert len(notes) == 1 and "new tab" in notes[0] and CODE not in notes[0] and TOTAL not in notes[0]
                assert outcome == "completed"
                print("PASS unavailable site notes did not block verified export")
            if LEDGER_OUTAGE:
                assert cloud_calls and not failures and not local_calls
            elif OUTAGE:
                assert cloud_calls and failures == [sb.active_tab_id]*3 and local_calls == [sb.active_tab_id]*(1 if REVIEW else 2)
                assert settings.llm_provider == "fireworks" and rec["draft_backup"] == model
                assert "verified the draft with your local model" in rec["final_answer"]
                writes = [s["target"] for s in rec["steps"] if s["action"] == "type" and s.get("url") == base+"/draft"]
                assert len(writes) == len(set(writes)) == 2, writes
                print("PASS live Fireworks to Underkeel draft recovery, two distinct writes and local review")
                restored = True
            if "--ledger" in sys.argv:
                from app.services import team
                team.save(enabled=True, same_model_workers=True, max_parallel=2)
                sid = next(e["session_id"] for e in events if e["type"] == "session_info")
                if not LIVE:
                    from app.services import capabilities
                    async def fixture_model():
                        return {"model":"fixture", "server":"scripted", "tools":True}
                    capabilities._chat_model = fixture_model
                ledger = folder / "ledger.csv"
                ledger.write_text("reference_code,net_total,note\n" + "".join(
                    f"D{i},9.90,PRIVATE_DECOY\n" for i in range(700)) +
                    f"{CODE},{FARE}.50,x\n{CODE},8.25,y\n{CODE},-4.01,z\n")
                edited = "--ledger-edit" in sys.argv
                restore = "--ledger-restored" in sys.argv
                repair = "--ledger-repair" in sys.argv or restore
                if edited and not repair:
                    output.write_text(output.read_text().replace(TOTAL, "0.00"))
                hits = list(Inbox.hits)
                await sb.evaluate_js("window.changes=0; document.addEventListener('input',()=>window.changes++)")
                reads = []
                names = [output.name, ledger.name]
                async def read_only(name, args, active_workspace_path=None):
                    reads.append(args.get("filepath"))
                    assert name == "computer_read_file" and reads[-1] in names
                    assert active_workspace_path == str(folder)
                    return await tools.execute_tool(name, args, active_workspace_path=active_workspace_path)
                researcher.execute_tool = read_only
                math = "--math" in sys.argv
                ledger_start = asyncio.get_running_loop().time()
                ledger_query = "Does that match ledger.csv?" + (" Show me the math." if math else "")
                formula = f"{FARE}.50 + 8.25 - 4.01 = {FARE+4}.74"
                if repair:
                    names[1] = "missing.csv"
                    if desktop:
                        desktop.expected = ["missing.csv", "Retry the comparison"]
                    async with chat_client() as client:
                        failed = await client.post("/api/chat", json={"session_id":sid,
                            "messages":[{"role":"user","content":ledger_query.replace("ledger.csv","missing.csv")}],
                            "active_workspace_path":str(folder)})
                    failed.raise_for_status()
                    print("Missing ledger", reads, flush=True)
                    assert "Retry the comparison" in failed.text and "lookup_clarification" not in failed.text
                    from contextlib import closing
                    with closing(storage.get_db_connection()) as db:
                        saved = db.execute("SELECT tool_events FROM messages WHERE session_id=? AND role='assistant' "
                                           "ORDER BY rowid DESC LIMIT 1", (sid,)).fetchone()
                    marker, = [e for e in json.loads(saved["tool_events"]) if e["type"] == "lookup_clarification"]
                    import hashlib
                    assert marker["comparison_repair"] == {"draft_ledger": hashlib.sha256(output.read_bytes()).hexdigest()}
                    assert sorted(reads) == sorted(names) and not checks and hits == Inbox.hits
                    assert TOTAL in output.read_text()
                    reads.clear()
                    if restore:
                        (folder / names[1]).write_bytes(ledger.read_bytes())
                        ledger_query = "Retry the comparison"
                    else:
                        names[1] = ledger.name
                        ledger_query = "Use ledger.csv instead."
                    if edited:
                        output.write_text(output.read_text().replace(TOTAL, "0.00"))
                    print("PASS missing ledger requested a correction without review or browser replay")
                if desktop:
                    desktop.expected = ["export changed"] if edited else ["Mismatch", "0.01", CODE] + ([formula] if math else [])
                async with chat_client() as client:
                    reply = await client.post("/api/chat", json={"session_id":sid,
                        "messages":[{"role":"user","content":ledger_query}],
                        "active_workspace_path":str(folder)})
                reply.raise_for_status()
                turns = [json.loads(line[6:]) for line in reply.text.splitlines() if line.startswith("data: ")]
                result_text = "".join(e["content"] for e in turns if e["type"] == "content")
                print("Ledger", reads, result_text[:300])
                print("Ledger seconds", round(asyncio.get_running_loop().time() - ledger_start, 2))
                assert hits == Inbox.hits and (await sb.evaluate_js("window.changes"))["result"] == 0
                assert "PRIVATE_DECOY" not in reply.text
                if edited:
                    assert "export changed" in result_text and not checks and sorted(reads) == sorted(names)
                    print("PASS changed export stopped before model review")
                else:
                    assert all(s in result_text for s in (CODE, TOTAL, f"{FARE+4}.74", "702, 703, 704", "0.01", "Mismatch"))
                    assert any(e["type"] == "swarm_plan" for e in turns)
                    assert any(e.get("name") == "xod_self_check" and e.get("data", {}).get("done") for e in turns)
                    assert sorted(reads) == sorted(names * 2) and len(checks) == (2 if LEDGER_OUTAGE else 1)
                    if LEDGER_OUTAGE:
                        assert checks[0] == checks[1] and failures == [sb.active_tab_id]*3
                        assert local_calls == [sb.active_tab_id] and settings.llm_provider == "fireworks"
                        assert any(e.get("name") == "xod_self_check" and e.get("data", {}).get("verification_backup") ==
                                   {"provider":"underkeel", "model":model} for e in turns)
                        print("PASS verify-only backup, three injected 503s, one tool-free CPU review, primary unchanged")
                        restored = True
                        checks.clear()
                    if follow and not LEDGER_OUTAGE:
                        restored = True
                        checks.clear()
                    if math:
                        assert formula in result_text
                        print("PASS exact signed breakdown", formula)
                    print("PASS same-chat ledger, split payments and credit, four checked reads, no page changes")
            if follow:
                from app.services import team
                from app.agent import worker
                assert LIVE and output.suffix == ".csv" and outcome == "completed"
                assert not memory_calls and not any(e["type"] == "memory_pending" for e in events)
                sid, = [e["session_id"] for e in events if e["type"] == "session_info"]
                expected = "Jules" if ROW_REPLAY else "Leo" if REPLAY else secrets.choice(["Hazel", "Jules", "Imani", "Leo"])
                team.save(enabled=True, same_model_workers=True, max_parallel=3)
                (folder / "claims.tsv").write_text("Reference code\tTeam\n" + "".join(
                    f"{CODE if i == 318 else 'D'+str(i)}\tT{i}\n" for i in range(700)))
                (folder / "teams.csv").write_text("Team,Approver\n" + "".join(
                    f"T{i},{expected if i == 318 else 'DECOY'}\n" for i in reversed(range(700))))
                names = ["answers.csv", "claims.tsv", "teams.csv"]
                reads = []
                start = asyncio.get_running_loop().time()
                async def read(name, args, active_workspace_path=None):
                    assert name == "computer_read_file" and args["filepath"] in names
                    assert active_workspace_path == str(folder)
                    if not reads:
                        print("First follow-up read in seconds", round(asyncio.get_running_loop().time() - start, 3))
                    reads.append(args["filepath"])
                    return await tools.execute_tool(name, args, active_workspace_path=active_workspace_path)
                researcher.execute_tool = read
                question = "Who's the approver for this reference code? Use answers.csv, claims.tsv and teams.csv."
                if desktop:
                    desktop.expected = [expected]
                async with chat_client() as client:
                    reply = await client.post("/api/chat", json={"session_id":sid,"messages":[
                        {"role":"user","content":query},{"role":"assistant","content":answer},
                        {"role":"user","content":question}],"active_workspace_path":str(folder)})
                    reply.raise_for_status()
                turns = [json.loads(line[6:]) for line in reply.text.splitlines() if line.startswith("data: ")]
                result_text = "".join(e["content"] for e in turns if e["type"] == "content").split(worker.MARK)[0].strip()
                print("Follow-up", reads, result_text[:130], "expected", expected)
                assert any(e["type"]=="session_info" and e["session_id"]==sid and not e["is_new"] for e in turns)
                assert sorted(reads) == sorted(names) and result_text == expected
                assert any(e["type"] == "swarm_plan" for e in turns)
                assert "DECOY" not in reply.text and not memory_calls and not leaked
                assert checks and all(TOTAL not in check for check in checks)
                print("Verification attempts", len(checks))
                if "--reject-first" in sys.argv:
                    assert LOCAL and len(checks) == 2 and checks[0] != checks[1]
                if OUTAGE:
                    assert len(local_calls) == (1 if REVIEW or LEDGER_OUTAGE else 2) and settings.llm_provider == "fireworks"
                    print("PASS next turn used original cloud provider")
                print("PASS same-chat three-file lookup, no memory extraction, seconds",
                      round(asyncio.get_running_loop().time() - start, 3))
        elif RECOVER:
            from app.services import browser_draft, activity, storage
            from app.agent.researcher import AgenticResearcher
            storage.init_db()
            sid = storage.create_session()["id"]
            resume_file = "--resume-file" in sys.argv
            original_file = "--original-file" in sys.argv
            bare = "--bare" in sys.argv
            chat_start = resume_file or bare
            if original_file:
                goal += " Save the filled fields as original.json."
            if chat_start:
                assert "--fresh" in sys.argv
                (Path(tmp.name) / "project").mkdir()
                goal = f"Open {base}/ in the browser. {goal}"
            activity.origin.set("chat:" + sid)
            if not chat_start:
                turn = storage.add_message(sid, "user", goal)["id"]
                activity.chat_turn.set(turn)
            from app.services import resources
            storage.set_setting("prefer_live_chrome", "0")
            bs.browser_sandbox_service = sb
            save = browser_draft.capture
            saved = asyncio.Event()

            async def interrupt(*args):
                item = await save(*args)
                if item:
                    saved.set()
                    await asyncio.Event().wait()  # Only the stream owner can stop this task.
                return item

            async def consume():
                if chat_start:
                    import httpx
                    from app import main
                    from app.services import run_mode
                    run_mode.desktop_state(True)
                    navigate = sb.navigate

                    async def loopback(url, *args, **kwargs):
                        assert url.startswith(base + "/"), url
                        return await navigate(url, *args, **kwargs)

                    sb.navigate = loopback
                    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=main.app),
                                                 base_url="http://127.0.0.1:8000") as client:
                        response = await client.post("/api/chat", json={"session_id": sid,
                            "messages": [{"role":"user", "content":goal}],
                            "active_workspace_path":str(Path(tmp.name) / "project")})
                        response.raise_for_status()
                    raise AssertionError("Expected interruption before the chat completed")
                async for _ in AgenticResearcher()._stream_browser_mission(
                        goal, base + "/", False, 12, False, user_request=goal,
                        workspace=str(Path(tmp.name) / "project")):
                    pass

            browser_draft.capture = interrupt
            reader = asyncio.create_task(consume())
            ready = asyncio.create_task(saved.wait())
            try:
                done, _ = await asyncio.wait([reader, ready], timeout=1500 if LOCAL else 300,
                                             return_when=asyncio.FIRST_COMPLETED)
                if reader in done:
                    reader.result()
                assert ready in done, sb.latest_mission
            finally:
                reader.cancel()
                ready.cancel()
                await asyncio.gather(reader, ready, return_exceptions=True)
                browser_draft.capture = save
            assert reader.cancelled() and not sb.mission_busy
            assert sb.latest_mission["status"] == "cancelled"
            assert sb.claimed_tab_id is None and browser_draft.load()
            if chat_start:
                turn = browser_draft.load()["turn"]
                assert storage.get_message(turn)["content"] == goal
                assert not list((Path(tmp.name) / "project").iterdir())
                print("PASS chat API cancelled after first read-back without any export")
            assert not resources.status("browser")[0]["holders"]
            print("Stream stopped, browser released, draft preserved", flush=True)
            original_tab = sb.active_tab_id
            assert (await sb.evaluate_js("document.getElementById('ref').value"))["result"] == CODE
            assert (await sb.evaluate_js("document.getElementById('total').value"))["result"] == ""
            restart = "--restart-chrome" in sys.argv
            draft_url = sb.current_url
            if restart:
                from live_signin import restart_chrome
                checkpoint=browser_draft.load().copy()
                checkpoint.pop("goal")
                assert checkpoint["restart"] and CODE not in json.dumps(checkpoint) and draft_url not in json.dumps(checkpoint)
                old = original_tab
                for _ in range(40):
                    if Inbox.saved_ref==CODE:
                        break
                    await asyncio.sleep(.05)
                assert Inbox.saved_ref==CODE
                if "--lost-first" in sys.argv:
                    Inbox.saved_ref=""
                original_tab = await restart_chrome(sb,sb.sandbox_data_dir,draft_url,"#ref")
                assert original_tab!=old
                for _ in range(50):
                    if (await sb.evaluate_js("!!window.draftReady"))["result"]:
                        break
                    await asyncio.sleep(.1)
                assert (await sb.evaluate_js("!!window.draftReady"))["result"]
                if "--lost-first" in sys.argv:
                    await sb.evaluate_js("refField.value=''")
                else:
                    assert (await sb.evaluate_js("refField.value"))["result"] == CODE, "Site failed to restore saved reference"
                if "--manual-edit" in sys.argv:
                    await sb.evaluate_js("refField.value='PERSONAL'")
                print("PASS Chrome restored page under a new tab ID",flush=True)
            if "--different-form" in sys.argv:
                await sb.evaluate_js("refField.form.action='/changed-destination'")
                assert (await sb.evaluate_js("new URL(refField.form.action).pathname"))["result"] == "/changed-destination"
            if RESTORE_SITE:
                original_inputs = (await sb.evaluate_js("inputLog"))["result"]
                assert original_inputs == [] if restart else set(original_inputs) == {"ref"}
            await sb.evaluate_js("window.changes = 0; document.getElementById('ref').oninput = () => window.changes++")
            sb = bs.BrowserSandboxService(port=port, data_dir=tmp.name + "/chrome")
            bs.browser_sandbox_service = sb
            sb.active_tab_id = next(t for t in await sb._page_tab_ids() if t != original_tab)
            if restart or "--different-form" in sys.argv:
                assert (await sb.manage_tabs("new",url=draft_url))["success"]
                for _ in range(60):
                    if (await sb.evaluate_js("!!window.draftReady"))["result"]:
                        break
                    await asyncio.sleep(.1)
                await sb.evaluate_js("refField.value="+json.dumps(CODE))
                assert (await sb.evaluate_js("refField.value"))["result"]==CODE
                decoy_tab=sb.active_tab_id
                assert decoy_tab!=original_tab
            agent = AgenticResearcher()
            changed = any(flag in sys.argv for flag in ("--manual-edit", "--lost-first", "--different-form"))
            if bare:
                assert restart and "--fresh" in sys.argv and not resume_file
            if not bare or changed:
                command = "continue" if bare else "continue my draft"
                activity.chat_turn.set(storage.add_message(sid, "user", command)["id"])
                job = agent._mission_request(command, {})
                assert job.pop("resuming") and job["draft_turn"] == turn and not job["allow_submit"]
            if "--different-form" in sys.argv or (restart and changed):
                refused = await sb.run_browser_mission(**job)
                assert refused["status"]=="needs_input" and not refused["steps"] and not sb.claimed_tab_id
                for test_id in (original_tab,decoy_tab):
                    assert (await sb.manage_tabs("switch",target_id=test_id))["success"]
                    expected_ref = CODE if test_id==decoy_tab else ("PERSONAL" if "--manual-edit" in sys.argv else
                                  "" if "--lost-first" in sys.argv else CODE)
                    before = original_inputs if test_id == original_tab else []
                    assert (await sb.evaluate_js("[refField.value,total.value,inputLog]"))["result"] == [expected_ref, "", before]
                assert not any(p.startswith(("/sent", "/changed-destination")) for p in Inbox.hits)
                print("PASS changed draft rejected with no typing on either tab and no submission")
                return
            if not LIVE and not restart:
                other = activity.origin.set("chat:other-fixture")
                try:
                    assert browser_draft.load() is None
                    refused = await sb.run_browser_mission(**job)
                    assert refused["status"] == "needs_input" and sb.active_tab_id != original_tab
                finally:
                    activity.origin.reset(other)
                decoy = sb.active_tab_id
                sb.active_tab_id = original_tab
                await sb.evaluate_js("document.querySelector('p').innerText = 'Signed in as other@example.test'")
                refused = await sb.run_browser_mission(**job)
                assert refused["status"] == "needs_input" and not refused["steps"]
                await sb.evaluate_js("document.querySelector('p').innerText = 'Signed in as pat@example.test'")
                await sb.evaluate_js("document.getElementById('ref').value = 'USEREDIT'")
                refused = await sb.run_browser_mission(**job)
                assert refused["status"] == "needs_input" and not refused["steps"]
                assert (await sb.evaluate_js("document.getElementById('ref').value"))["result"] == "USEREDIT"
                assert (await sb.evaluate_js("document.getElementById('total').value"))["result"] == ""
                await sb.evaluate_js("document.getElementById('ref').value = " + json.dumps(CODE))
                sb.active_tab_id = decoy
                print("PASS wrong chat, switched account and intervening user edit")
                if "--closed" in sys.argv:
                    await sb.manage_tabs("close", target_id=original_tab)
                    assert original_tab not in await sb._page_tab_ids()
                    refused = await sb.run_browser_mission(**job)
                    assert refused["status"] == "needs_input" and not refused["steps"]
                    assert sb.active_tab_id == decoy and sb.claimed_tab_id is None
                    assert not any(p.startswith("/sent") for p in Inbox.hits)
                    print("PASS closed target refused without driving the other tab")
                    return
            if "--fresh" in sys.argv:
                payload = {"sid": sid, "port": port, "decoy": sb.active_tab_id, "restart":restart,"bare":bare,
                           "calculation": f"{FARE}.50 + 8.25 - 4.00 = {TOTAL}",
                           "provider": "underkeel" if LOCAL else "fireworks" if LIVE else "offline",
                           "model": settings.llm_model, "resume_file": resume_file, "original_file": original_file}
                if TO_CLOUD:
                    payload["provider"] = "fireworks"
                    payload["model"], payload["key"] = json.loads(sys.stdin.read())
                elif TO_LOCAL:
                    payload.update(provider="underkeel", model=os.getenv("XOD_TEST_MODEL", "llama3.2:1b"),
                                   check_cpu=True)
                elif not LIVE:
                    payload["total"] = TOTAL
                elif not LOCAL:
                    payload["key"] = settings.fireworks_api_key
                child = Path(__file__).with_name("resume_browser_draft.py")
                result = await asyncio.to_thread(subprocess.run, [sys.executable, "-X", "utf8", str(child)],
                                                 input=json.dumps(payload), text=True, timeout=480)
                assert result.returncode == 0
                if TO_LOCAL or TO_CLOUD:
                    print("PASS provider switch", "underkeel" if LOCAL else "fireworks", "to", payload["provider"])
                if resume_file:
                    import csv
                    project = Path(tmp.name) / "project"
                    with (project / "answers.csv").open(encoding="utf8") as handle:
                        rows = list(csv.DictReader(handle))
                    assert rows == [{"Reference code": CODE, "Net total": TOTAL}]
                    assert not (project / "original.json").exists()
                    print("PASS fresh process restored draft and exported both verified fields to the new file")
                rec = json.loads((Path(tmp.name) / "recovered.json").read_text())
                assert (await sb.claim_tab(rec["tab"])).get("success")
                sb.release_tab_claim()
            else:
                rec = await asyncio.wait_for(sb.run_browser_mission(**job), 1500 if LOCAL else 300)
            print("Resume status", rec.get("status"), rec.get("final_answer"), flush=True)
            if "--review-edit" in sys.argv:
                assert rec["status"] == "needs_input" and sb.claimed_tab_id is None
                assert (await sb.evaluate_js("document.getElementById('ref').value"))["result"] == "LATEEDIT"
                assert not any(p.startswith("/sent") for p in Inbox.hits)
                print("PASS mid-review edit prevented completion")
                return
            assert sb.active_tab_id == original_tab
            assert (await sb.evaluate_js("window.changes"))["result"] == 0
            if restart:
                assert (await sb.evaluate_js("inputLog"))["result"]==["total"]
                assert (await sb.manage_tabs("switch",target_id=decoy_tab))["success"]
                assert (await sb.evaluate_js("[refField.value,total.value,inputLog]"))["result"]==[CODE,"",[]]
                assert (await sb.manage_tabs("switch",target_id=original_tab))["success"]
                print("PASS only the remaining field was written, identical decoy untouched")
            assert [s.get("recovered", False) for s in rec["steps"] if s["action"] == "type"] == [True, False]
            assert browser_draft.load() is None
        else:
            rec = await asyncio.wait_for(sb.run_browser_mission(goal, start_url=base + "/", max_steps=12), 1500 if LOCAL else 300)
        result = await sb.evaluate_js("document.getElementById('ref')?.value")
        if EXPENSES:
            total = await sb.evaluate_js("document.getElementById('total')?.value")
            print("Net total", total.get("result"), "expected", TOTAL if LIVE or RECOVER or EXPORT else "")
            assert total.get("result") == (TOTAL if LIVE or RECOVER or EXPORT else "")
        print(rec.get("status"), str(rec.get("final_answer"))[:240], Inbox.hits, result.get("result"))
        print([(s.get("action"), s.get("status"), s.get("verified")) for s in rec["steps"]])
        expected = sites.origins["survey"] if sites else base
        assert sb.current_url == expected + "/draft" and "/message" in Inbox.hits
        if sites:
            assert not sites.crossed and not sites.posts
            assert ("mail","/message") in sites.reads and ("survey","/draft") in sites.reads
            assert len(sites.denied)==(3 if "--reauth" in sys.argv else 2)
            print("PASS authenticated mail to authenticated survey, no session crossing or submissions")
        assert sum(p.startswith("/?q=") for p in Inbox.hits) == 1
        if AMBIGUOUS:
            assert selections and all(selections), selections
            print("PASS verified user choice present on every message-page model call")
        if "--named" in sys.argv:
            print("Named calls", named_calls)
            assert named_calls == [("/message", "browser_step"), ("/draft", "browser_step"),
                                   ("/draft", "browser_draft_check")]
            assert Inbox.hits.count("/message") == Inbox.hits.count("/draft") == 1
            print("PASS named subject and date resolved locally, three model requests")
        if SENDER or DIRECT:
            assert Inbox.hits.count("/message") == 1 and "/other" not in Inbox.hits
            print("PASS matched only the verified sender despite duplicate subjects and misleading preview")
        if ROWS:
            assert Inbox.hits.count("/draft") == (2 if DUPLICATE else 1) and Inbox.hits.count("/message") == 1, Inbox.hits
            print("PASS delayed inbox, one message, no toolbar actions")
        assert not leaked
        assert not any(p.startswith(("/old", "/other", "/wrong")) for p in Inbox.hits) and not any(p.startswith("/sent") for p in Inbox.hits)
        assert sb.claimed_tab_id is None
        if LIVE or RECOVER or EXPORT:
            if LOCAL:
                assert engine.ours_running() and (await engine.probe())["execution_path"] == "cpu"
                assert engine.restarts == 0
            assert rec["status"] == "completed"
            assert result.get("result") == CODE
            assert [s for s in rec["steps"] if s.get("action") == "type"][-1]["verified"] == "read-back"
        else:
            assert result.get("result") == "" and rec.get("status") == "needs_input"
            assert "other@example.test" in rec["final_answer"]
    finally:
        try:
            if desktop:
                await desktop.close()
        finally:
            if OUTAGE or foreground:
                httpx.AsyncClient.send = original_send
            if LOCAL and engine.ours_running():
                await engine.stop()
            launch_service.close()
            if sites:
                sites.close()
            else:
                server.shutdown()
                server.server_close()

if __name__ == "__main__":
    asyncio.run(run())

