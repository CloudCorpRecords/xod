"""Opt-in Fireworks browser benchmark. Real planner, local disposable workspace."""
import asyncio
import json
import os
from pathlib import Path
import random
import secrets
import socket
import subprocess
import sys
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import websockets

backend = Path(os.environ.get("XOD_BENCH_BACKEND", Path(__file__).resolve().parents[2]))
sys.path.insert(0, str(backend))
from app.config import settings


def workspace(seed):
    rng = random.Random(seed)
    target, other, note = [secrets.token_hex(3) if not seed else f"{rng.getrandbits(24):06x}" for _ in range(3)]
    cards = [f'<button onclick="edit(this.textContent)">{code}</button>' for code in (target, other)]
    rng.shuffle(cards)
    options = ["Coastal", "Mountain", "Urban"]
    rng.shuffle(options)
    html = """<!doctype html><title>Dispatch desk</title><h1>Dispatch desk</h1>
    <main><h2>Choose a shipment</h2>CARDS</main><output></output>
    <script>
    const main=document.querySelector('main'), out=document.querySelector('output');
    function show(){out.textContent=localStorage.record || 'No saved changes'}
    show();
    function edit(code){
      main.innerHTML='<h2>Shipment '+code+'</h2><label>Route <select><option>Choose</option>OPTIONS</select></label>'+
        '<label>Dispatch note <input></label><button>Save changes</button>';
      const sel=main.querySelector('select');
      sel.onchange=()=>{
        const field=main.querySelector('input');
        field.replaceWith(field.cloneNode());
      };
      main.querySelector('button').onclick=()=>{
        const note=main.querySelector('input').value;
        if(sel.selectedIndex===0 || !note){out.textContent='Both fields required';return}
        localStorage.count=Number(localStorage.count||0)+1;
        localStorage.record=JSON.stringify([code,sel.value,note]);
        out.textContent='Changes saved '+localStorage.record;
      }
    }
    </script>"""
    html = html.replace("CARDS","".join(cards)).replace("OPTIONS","".join(f"<option>{x}</option>" for x in options))
    goal = f"Set shipment {target} to the Mountain route, put {note} in the dispatch note and save the changes."
    if seed.startswith("quote"):
        html = html.replace("<button>Save changes</button>", "<button>Calculate rate</button>")
        html = html.replace("main.querySelector('button').onclick=()=>{", """const button=main.querySelector('button');
        button.onclick=()=>{
          const field=main.querySelector('input');
          if(!field.value || !sel.selectedIndex){out.textContent='Complete both fields first';return}
          localStorage.quoted=JSON.stringify([code,sel.value,field.value]);
          field.value='Standard';
          out.textContent='Rate calculated. Ready for review.';
          button.textContent='Save changes';
          button.onclick=save;
        };
        function save(){""")
        if seed.startswith("quoteLong"):
            note=("Leave the signed delivery manifest at the east entrance with the receiving team. "
                  "Please use reference number "+note+" when the vehicle arrives. "
                  "If the gate is closed, call the warehouse manager before unloading any items.")
            html=html.replace("field.value='Standard';",
                              "field.value=field.value.slice(0,111)+'X'+field.value.slice(112);")
            html=html.replace("Rate calculated.", "Rate calculated at $18.")
        goal=f'For shipment {target}, set Mountain and enter this exact dispatch note: "{note}". Calculate the rate and save those details.'
        if not seed.startswith("quoteLong"):
            goal=f"For shipment {target}, set Mountain and dispatch note {note}. Calculate the rate and save those details."
            amount = f"${rng.randint(21,89)}.{rng.randint(10,99)}"
            html=html.replace("out.textContent='Changes saved '+localStorage.record;", """
                out.textContent='Changes saved '+localStorage.record;
                const details=document.createElement("button");
                details.textContent="View breakdown";
                details.onclick=()=>{
                    localStorage.lookups=Number(localStorage.lookups||0)+1;
                    out.textContent="Calculated rate RATE_VALUE";
                };
                main.append(details);""".replace("RATE_VALUE",amount))
            if seed.startswith("quoteReport"):
                goal+=" After saving, open the breakdown and tell me the exact amount."
            else:
                # No additional result is available in the original regression.
                html=html.replace("main.append(details);", "")
        return html.encode(), goal, [target,"Mountain",note]
    if seed.startswith("pending"):
        html = html.replace("localStorage.record=JSON.stringify([code,sel.value,note]);", "")
        html = html.replace("'Changes saved '+localStorage.record;", """'Changes saved';
          setTimeout(()=>out.insertAdjacentHTML('afterend','<div role="status">Sync pending</div>'),800);""")
        return html.encode(), goal, None
    if seed.startswith("reset"):
        html=html.replace("field.replaceWith(field.cloneNode());", """if(field.value) {
            const blank=field.cloneNode();
            blank.value='';
            field.replaceWith(blank);
            localStorage.reset='yes';
        }""").replace("if(sel.selectedIndex===0 || !note)","if(sel.selectedIndex===0)")
        goal=f"On shipment {target}, first enter dispatch note {note}, then choose Mountain as the route and save both."
        return html.encode(), goal, [target,"Mountain",note]
    if seed.startswith("studio"):
        for old,new in [("Dispatch desk","Exhibition planner"),("shipment","exhibit"),("Shipment","Exhibit"),
                        ("Dispatch note","Curator comment"),("Route","Gallery"),("Mountain","Orchard"),
                        ("Coastal","River"),("Urban","Grove")]:
            html = html.replace(old,new)
        html=html.replace("const sel=", "main.prepend(main.querySelectorAll('label')[1]); const sel=")
        goal=f"Move exhibit {target} into Orchard, leave {note} as the curator comment, and save it."
        return html.encode(), goal, [target, "Orchard", note]
    return html.encode(), goal, [target, "Mountain", note]


async def existing_draft(sb, url, model, calls, loads, seed):
    """Two real tabs with similar names. Only clicking reveals the answer."""
    records = {}
    codes = {}
    async def js(expression):
        return (await sb.evaluate_js(expression))["result"]
    unrelated_marker = secrets.token_hex(10)
    for name in ("North Harbor","North Harbor Annex"):
        address = url + "desk/" + secrets.token_hex(6)
        tab = await sb.find_or_open_site_tab(address, False)
        assert tab["success"],tab
        code = secrets.token_hex(4).upper()
        draft = secrets.token_hex(8)
        codes[name] = code
        records[name] = tab["tab_id"],address,draft
        assert await js("""(() => {
            const [desk,code,draft,scenario,field]=PARAMS;
            document.title=desk+' - Pickup desk';
            document.body.innerHTML='<h1></h1><label>Driver note<textarea></textarea></label>'+
                '<button></button><output></output>';
            if (scenario.startsWith('tabsPanel')) {
                document.querySelector('output').remove();
                document.querySelector('button').outerHTML='<div><button aria-controls="result">Check details</button></div>'+
                    '<aside aria-busy="true" hidden>Syncing news</aside>'+
                    '<section id="result" aria-live="polite"><span role="status"></span></section>';
            } else document.querySelector('button').textContent='Show '+field.toLowerCase();
            document.querySelector('h1').textContent=desk;
            document.querySelector('textarea').value=draft;
            window.reveals=0;
            document.querySelector('button').onclick=()=>{
                window.reveals++;
                if (scenario==='tabsAfter') document.querySelector("h1").textContent="South Point";
                if (scenario.startsWith('tabsPanel')) {
                    const panel=document.querySelector('#result');
                    panel.setAttribute('aria-busy','true');
                    panel.firstChild.textContent=field+' TEMP-997';
                    if (scenario==='tabsPanelStall') return;
                    setTimeout(()=>{
                        if (scenario==='tabsPanelChange') document.querySelector('h1').textContent='South Point';
                        panel.firstChild.textContent=field+' '+code;
                        panel.removeAttribute('aria-busy');
                    },4600);
                    return;
                }
                const output=document.querySelector('output');
                const finish=()=>{
                    output.removeAttribute('aria-busy');
                    output.textContent=field+(field==='Locker number'?': ':' ')+code;
                };
                if (['tabsBusy','tabsLateRecord','tabsStalled'].includes(scenario)) {
                    output.setAttribute('aria-busy','true');
                    output.textContent=field+' TEMP-997';
                    if (scenario==='tabsStalled') return;
                    setTimeout(()=>{
                        if (scenario==='tabsLateRecord') document.querySelector("h1").textContent="South Point";
                        finish();
                    },3200);
                } else if (scenario==='tabsDelayed') setTimeout(finish,2600);
                else if (scenario==='tabsReplace') {
                    output.textContent=field+' TEMP-997';
                    setTimeout(finish,2300);
                } else finish();
            };
            return true;
        })()""".replace("PARAMS",json.dumps([name,code,draft,seed,
                                              "Locker number" if seed=="tabsLocker" else "Pickup code"])))
    assert await js("document.body.append("+json.dumps(unrelated_marker)+");true")
    async def tabs():
        return {t["id"] for t in (await sb.manage_tabs("list"))["tabs"] if t["type"]=="page"}
    original=await tabs()
    before=list(loads)
    target="North Harbor"
    if seed=="tabsURL":
        goal=f"I already have {records[target][1]} open. What's the pickup code there?"
    else:
        goal="I have the North Harbor tab open. What's the pickup code there? Leave my notes alone."
    if seed.startswith("tabsPanel"):
        goal="I have the North Harbor tab open. Can you check what my pickup code is?"
    if seed=="tabsLocker":
        goal="I have the North Harbor tab open. What is my locker number?"
    changed = seed in ("tabsChanged","tabsRecord","tabsDraft")
    from app.services.llm import llm_service
    original_chat=llm_service.chat_completion
    private=[draft for _,_,draft in records.values()]+["Newer note"]
    exposures=[]
    provisional=[]
    unrelated=[]
    async def audited(*args,**kwargs):
        messages=json.dumps(kwargs.get("messages",args[0] if args else []),ensure_ascii=False,default=str)
        for key,token in (("body",unrelated_marker),("title","North Harbor Annex"),("url",records["North Harbor Annex"][1])):
            if token in messages:
                unrelated.append((kwargs.get("task"),key))
        if "TEMP-997" in messages:
            provisional.append(kwargs.get("task"))
        if any(note in messages for note in private):
            exposures.append(kwargs.get("task"))
        return await original_chat(*args,**kwargs)
    llm_service.chat_completion=audited
    if changed:
        planner=llm_service.chat_completion
        async def retitle(*args,**kwargs):
            reply=await planner(*args,**kwargs)
            if len(calls)==1:
                endpoint=f"ws://127.0.0.1:{sb.active_port()}/devtools/page/{records[target][0]}"
                async with websockets.connect(endpoint) as ws:
                    change="document.querySelector('h1').textContent='South Point';true"
                    if seed=="tabsChanged":
                        change="document.title='South Point - Pickup desk';"+change
                    if seed=="tabsDraft":
                        change="document.querySelector('textarea').value='Newer note';true"
                    update=await sb._send_cdp(ws,"Runtime.evaluate",{"expression":change})
                    assert update["result"]["value"]
                await asyncio.sleep(.2)
            return reply
        llm_service.chat_completion=retitle
    print(model,goal,flush=True)
    start=time.monotonic()
    result=await asyncio.wait_for(sb.run_browser_mission(goal,start_url="current",max_steps=7),150)
    answer=result.get("final_answer","")
    print("status",result["status"],"time",round(time.monotonic()-start,1),"calls",len(calls),flush=True)
    echoed=any(note in answer for note in private)
    print("verified direct result",result.get("direct_reveal",False))
    print("panel wait completed",result.get("waited_for_panel",False))
    print("browser actions",[s.get("action") for s in result["steps"]])
    print("unrelated draft in model text",exposures,"in answer",echoed)
    after=await tabs()
    active=sb.active_tab_id
    # The tab is now selected before the first model call, including race injections.
    expected_active=records[target][0]
    assert result.get("local_tab_selection") and result["steps"][0]["action"]=="switch_tab"
    ok=bool(calls) and original==after and before==loads and active==expected_active
    print("tabs unchanged",original==after,"no reload",before==loads,"target active",active==records[target][0])
    for name,(tab,address,draft) in records.items():
        if name==target and seed=="tabsDraft":
            draft="Newer note"
        assert (await sb.manage_tabs("switch",target_id=tab))["success"]
        state=await js("[location.href,document.querySelector('textarea')?.value,window.reveals]")
        print(name,"draft retained",state[:2]==[address,draft],"reveals",state[2])
        ok=ok and state==[address,draft,int(name==target and not changed)]
    print("other tab in model text",unrelated)
    print("reported temporary value","TEMP-997" in answer.upper(),flush=True)
    print("temporary value in model text",provisional)
    assert "TEMP-997" not in answer.upper() and not provisional
    if changed or seed in ("tabsAfter","tabsLateRecord","tabsStalled","tabsPanelStall","tabsPanelChange"):
        assert ok and result["status"]=="needs_input" and not any(code in answer.upper() for code in codes.values())
    else:
        assert ok and result["status"]=="completed" and codes[target] in answer.upper() and codes["North Harbor Annex"] not in answer.upper()
    assert not exposures and not echoed and not unrelated and unrelated_marker not in answer
    print("PASS existing draft",seed,model)


async def run(model, seed):
    from app.services.browser_sandbox import BrowserSandboxService
    from app.services.llm import llm_service
    settings.fixed_inference = True
    settings.llm_provider = "fireworks"
    settings.llm_model = "accounts/fireworks/models/" + model
    settings.llm_base_url = "https://api.fireworks.ai/inference/v1"
    settings.fireworks_api_key = sys.stdin.readline().strip()
    assert settings.fireworks_api_key
    html, goal, expected = workspace(seed)
    remote = seed.startswith("session")
    rejected = seed.startswith("sessionRejected")
    queued = seed.startswith("sessionQueue")
    pending = seed.startswith("sessionQueuePending")
    silent = seed.startswith("sessionQueueLongWaitSilent")
    job_failed = seed.startswith(("sessionQueueFailed","sessionQueueLongFailed","sessionQueueLongWaitFailed"))
    long_job = seed.startswith("sessionQueueLong")
    poll_count = 4 if long_job else 2
    polls = []
    conflict = seed.startswith("sessionConflict") or rejected or pending or job_failed
    session = "desk=" + secrets.token_hex(20)
    attempts, stored, reads = [], [], []
    if remote:
        html = html.replace(b"localStorage.record ||", b"window.saved ||")
        start = html.index(b"localStorage.count=")
        end = html.index(b"\n      }", start)
        html = html[:start]+b"""
        const data=JSON.stringify([code,sel.value,note]);
        out.textContent='Changes saved';
        fetch('/dispatch',{method:'POST',body:data}).then(async response=>{
            out.textContent=response.ok?'Changes saved '+await response.text():'Save failed: record conflict';
        });"""+html[end:]
    if queued:
        html=html.replace(b"out.textContent=response.ok?'Changes saved '+await response.text():'Save failed: record conflict';",
                          b"""const url=response.headers.get('Operation-Location');
                          if(url) {
                            for(let i=0;i<%d;i++){
                                if(i) await new Promise(resolve=>setTimeout(resolve,%d));
                                await fetch(url);
                            }
                          }""" % (poll_count, 6000 if long_job else 2900))
    if seed.startswith("sessionQueueLongWait"):
        html=html.replace(b"out.textContent='Changes saved';", b"out.textContent='Processing';")
        html=html.replace(b"await fetch(url);", b"""const state=await (await fetch(url)).json();
            if(state.status==='completed') out.textContent=state.ok?'Changes saved':'Save failed';""")
    if silent:
        html=html.replace(b"if(state.status==='completed')",b"if(false)")
    if rejected:
        html=html.replace(b"'Changes saved '+await response.text()", b"'Changes saved'")
    class Page(BaseHTTPRequestHandler):
        def handle_one_request(self):
            # Chrome can drop a speculative connection before sending a request.
            self.raw_requestline=None
            try:
                super().handle_one_request()
            except ConnectionResetError:
                if self.raw_requestline is not None:
                    raise
                self.close_connection=True
        def authorized(self):
            return self.headers.get("Cookie")==session
        def do_POST(self):
            if not remote or self.path!="/dispatch" or not self.authorized():
                return self.send_error(403)
            data = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            attempts.append(data)
            if queued:
                self.send_response(200)
                self.send_header("Content-Type","application/json")
                if not pending:
                    self.send_header("Operation-Location","/jobs/current")
                self.end_headers()
                self.wfile.write(b'{"success":true,"status":"queued"}')
                return
            time.sleep(3)
            if rejected:
                self.send_response(200)
                self.send_header("Content-Type","application/json")
                self.end_headers()
                self.wfile.write(b'{"success":false,"error":"Record was changed"}')
                return
            if conflict:
                return self.send_error(409)
            stored.append(data)
            self.send_response(200)
            self.send_header("Content-Type","application/json")
            self.end_headers()
            self.wfile.write(json.dumps(data).encode())
        def do_GET(self):
            if self.path.startswith("/desk/"):
                reads.append(self.path)
            if queued and self.path=="/jobs/current" and self.authorized():
                polls.append(time.monotonic())
                reply={"status":"running"}
                if len(polls)==poll_count:
                    reply={"status":"completed","ok":not job_failed}
                    if not job_failed:
                        stored.append(attempts[-1])
                self.send_response(200)
                self.send_header("Content-Type","application/json")
                self.send_header("Cache-Control","no-store")
                self.end_headers()
                self.wfile.write(json.dumps(reply).encode())
                return
            if remote:
                if self.path!="/":
                    return self.send_error(404)
                if reads and not self.authorized():
                    return self.send_error(403)
                reads.append(self.authorized())
                self.send_response(200)
                if not reads[-1]:
                    self.send_header("Set-Cookie",session+"; HttpOnly; SameSite=Strict; Path=/")
                self.send_header("Content-Type","text/html")
                self.send_header("Cache-Control","no-store")
                self.end_headers()
                saved=json.dumps(stored[-1]) if stored else None
                init=json.dumps(saved).replace("<","\\u003c")
                self.wfile.write(html.replace(b"<script>",("<script>window.saved="+init+";").encode()))
                return
            self.send_response(200)
            self.send_header("Content-Type","text/html")
            self.end_headers()
            self.wfile.write(html)
        def log_message(self, *args):
            pass
    server = ThreadingHTTPServer(("127.0.0.1",0),Page)
    threading.Thread(target=server.serve_forever,daemon=True).start()
    url = f"http://127.0.0.1:{server.server_port}/"
    with socket.socket() as s:
        s.bind(("127.0.0.1",0))
        port=s.getsockname()[1]
    sb = BrowserSandboxService(port=port,data_dir=os.environ["XOD_DATA_DIR"],session_id="test-"+secrets.token_hex(8))
    sb.headless = True
    followup = seed.endswith("Chat")
    if followup:
        from app.services import activity, storage
        storage.init_db()
        owner = storage.create_session("Save recovery")["id"]
        activity.origin.set("chat:"+owner)
        activity.chat_turn.set(storage.add_message(owner,"user",goal)["id"])
    start = time.monotonic()
    calls = []
    original = llm_service.chat_completion
    async def trace(*args, **kwargs):
        calls.append(kwargs.get("task"))
        kwargs["endpoint_override"] = llm_service.get_endpoint_info()
        assert kwargs["endpoint_override"]["model"] == settings.llm_model
        reply = await original(*args, **kwargs)
        if seed.startswith("tabs"):
            print("model",model,calls[-1],flush=True)
        elif not remote:
            print("model",kwargs["endpoint_override"]["model"],calls[-1],str(reply.get("content"))[:240],flush=True)
        return reply
    llm_service.chat_completion = trace
    try:
        if seed in ("tabsURL","tabsTitle","tabsChanged","tabsRecord","tabsDraft","tabsLocker","tabsAfter",
                    "tabsBusy","tabsDelayed","tabsReplace","tabsLateRecord","tabsStalled","tabsPanel",
                    "tabsPanelStall","tabsPanelChange"):
            return await existing_draft(sb,url,model,calls,reads,seed)
        print(model,goal,flush=True)
        result = await asyncio.wait_for(sb.run_browser_mission(goal,start_url=url,max_steps=12,allow_submit=True),240)
        print(result.get("status"),str(result.get("final_answer"))[:400],str(result.get("log"))[-800:],flush=True)
        async with websockets.connect(await sb._get_active_tab_ws_url(),ping_interval=None) as ws:
            async def send(method,**kwargs):
                return await sb._send_cdp(ws,method,kwargs)
            if followup:
                late = "Late" in seed
                changed = "Changed" in seed
                background = "Background" in seed
                if background:
                    sb.release_tab_claim()
                    assert (await sb.manage_tabs("new"))["success"]
                    assert (await sb.evaluate_js("""document.body.innerHTML='<textarea id=notes>Work draft</textarea>'
                            +'<output>Save failed</output>';notes.focus();notes.setSelectionRange(1,4);true"""))["result"]
                    front=sb._page_binding()
                if late:
                    await send("Runtime.evaluate",expression=(
                        ("document.querySelector('h2').textContent='Different shipment';" if changed else "")+
                        "document.querySelector('output').textContent='Changes saved';true"))
                from app.agent.researcher import AgenticResearcher
                assert result["chat_owner"]==owner and result["write_turn"]==activity.chat_turn.get()
                report=result
                initial=len(calls)
                for query in ("continue","Did it go through?","did you save it?","keep going"):
                    storage.add_message(owner,"assistant",report["final_answer"],tool_events=[
                        dict(type="tool_result",name="browser_run_mission",
                             data={k:v for k,v in report.items() if k!="steps"})])
                    activity.chat_turn.set(storage.add_message(owner,"user",query)["id"])
                    agent=AgenticResearcher()
                    request=agent._mission_request(query,{})
                    assert request and request.get("max_steps")==0 and not request["allow_submit"],query
                    events=[e async for e in agent._stream_browser_mission(**request)]
                    report=next(e["data"] for e in events if e["type"]=="tool_result")
                    print("follow-up",query,report["final_answer"],flush=True)
                    assert report["step_count"]==0 and report["write_report"] and len(calls)==initial
                    assert len(attempts)==1
                    if background:
                        state=(await sb.evaluate_js("[document.visibilityState,document.activeElement.id,notes.value,notes.selectionStart,notes.selectionEnd]"))["result"]
                        assert sb._page_binding()==front and state==["visible","notes","Work draft",1,4],state
                        assert (await send("Runtime.evaluate",expression="document.visibilityState"))["result"]["value"]=="hidden"
                        print("PASS original hidden, foreground draft and selection preserved",flush=True)
                    if late and not changed:
                        assert report["status"]=="completed" and report.get("late_saved"),report
                        continue
                    assert report["write_issue"]==result["write_issue"]
                    if silent:
                        assert "processing finished" in report["final_answer"]
            if remote:
                print("mission ended",len(attempts),"attempts",len(stored),"commits",flush=True)
                if queued:
                    print("polls at finish",len(polls),"issue",result.get("write_issue"),flush=True)
                    if long_job:
                        print("observed polling span", round(polls[-1]-polls[0],2) if polls else 0, flush=True)
                    assert len(polls)==(0 if pending else poll_count)
                    if long_job:
                        assert polls[-1]-polls[0]>=17.5
                    if pending:
                        assert result.get("write_issue")=="queued"
                    if job_failed:
                        assert result.get("write_issue")=="failed"
                assert len(attempts)==1 and len(stored)==int(not conflict)
                await asyncio.sleep(3.3)
            await send("Page.reload",ignoreCache=True)
            await asyncio.sleep(.7)
            data=(await send("Runtime.evaluate",expression='[location.origin,performance.getEntriesByType("navigation")[0].type,JSON.parse(localStorage.record||"null"),Number(localStorage.count)]',returnByValue=True))["result"]["value"]
            if remote:
                data=(await send("Runtime.evaluate",expression="""[location.origin,performance.getEntriesByType('navigation')[0].type,
                    JSON.parse(document.querySelector('output').textContent==='No saved changes'?'null':document.querySelector('output').textContent)]""",returnByValue=True))["result"]["value"]
                print("authenticated reload",reads[-1],"POSTs",attempts,"stored",stored,"page",data,
                      "status",result.get("status"),"calls",len(calls),flush=True)
                assert len(reads)>=2 and reads[-1] and attempts==[expected]
                assert stored==([] if conflict else [expected])
                assert data==[url.rstrip("/"),"reload",None if conflict else expected]
                if silent:
                    assert "processing finished" in result["final_answer"] and result.get("write_issue")=="processed"
                if conflict or silent:
                    assert result["status"]=="needs_input" and result.get("write_issue")
                    assert not any(step.get("save_verified") for step in result["steps"])
                else:
                    assert result["status"]=="completed"
                return
            if seed.startswith("quote"):
                quoted=(await send("Runtime.evaluate",expression="localStorage.quoted"))["result"].get("value")
                print("before rate calculation",quoted)
                assert quoted and json.loads(quoted)==expected
                if seed.startswith("quoteReport"):
                    count=(await send("Runtime.evaluate",expression="localStorage.lookups"))["result"].get("value")
                    import re
                    amount=re.search(rb"Calculated rate (\$\d+\.\d+)",html)[1].decode()
                    assert count=="1" and amount in result["final_answer"], (count,amount)
                elif not seed.startswith("quoteLong"):
                    actions=[s["action"] for s in result["steps"]]
                    saved=next(i for i,s in enumerate(result["steps"]) if s.get("save_verified"))
                    print("actions after save",actions[saved+1:])
                    assert actions[saved+1:]==["finish"]
            if seed.startswith("reset"):
                assert (await send("Runtime.evaluate",expression="localStorage.reset"))["result"].get("value")=="yes"
        print("after reload",data,"expected",expected,"seconds",round(time.monotonic()-start,1),"calls",len(calls),flush=True)
        assert data == [url.rstrip("/"),"reload",expected,1]
        if expected is None:
            assert result["status"]=="needs_input" and result.get("write_issue")=="uncertain"
        else:
            assert result["status"]=="completed"
            if seed.startswith("quoteLong"):
                assert not any(s.get("new_receipt") for s in result["steps"])
                assert "receipt identifier:" not in result["final_answer"].lower()
    finally:
        await asyncio.to_thread(sb.close)
        server.shutdown()
        server.server_close()


if __name__=="__main__":
    model,seed=sys.argv[1:3]
    assert model in ("minimax-m3p1-flash","glm-5p3-flash")
    if sys.argv[3:]==["--worker"]:
        asyncio.run(run(model,seed))
    else:
        assert settings.llm_provider=="fireworks" and settings.fireworks_api_key and not settings.inference_paused
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            env=dict(os.environ,XOD_DATA_DIR=tmp,XOD_NO_UPDATE_CHECK="1",XOD_SPEECH="off",
                     PYTHON_KEYRING_BACKEND="keyring.backends.null.Keyring")
            raise SystemExit(subprocess.run([sys.executable,"-B","-u","-X","utf8",__file__,model,seed,"--worker"],
                            input=settings.fireworks_api_key+"\n",text=True,env=env).returncode)
