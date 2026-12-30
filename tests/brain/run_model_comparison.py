"""Opt-in paid comparison. Run against the installed desktop and dedicated loopback tabs."""
import re
import json, secrets, sys, time, threading
from pathlib import Path
from http.server import ThreadingHTTPServer
sys.path.insert(0,str(Path(__file__).resolve().parent))
import run_live_practice as p

models = ["glm-5p3-flash","minimax-m3p1-flash"]
tasks = {
    "script_popup": ("Open the tracking form and look up PINE-47. What’s the tracking receipt?",
        '<label>Order <input id=q></label><button onclick="save(q.value)">Look up</button>',"PINE-47"),
    "embedded": ("Can you track PINE-47 for me and get the receipt number?",
        """<h1>Track a shipment</h1><iframe title="Tracking" id=panel></iframe>
        <script>
        const widget = panel.contentDocument.body.attachShadow({mode:"open"});
        widget.innerHTML = '<label>Order number <input id=q></label><button>Look up</button><p id=receipt></p>';
        widget.querySelector('button').onclick = async e=>{
            if (!e.isTrusted) return;
            const response = await fetch(location.pathname,{method:'POST',body:widget.querySelector('#q').value});
            widget.querySelector('#receipt').innerText = await response.text();
        };
        </script>""","PINE-47"),
    "embedded_draft": ("Save my draft for the North office under project Harbor and tell me the receipt number.",
        """<h1>Project draft</h1><iframe title="Project" id=panel></iframe>
        <script>
        const widget = panel.contentDocument.body.attachShadow({mode:"open"});
        widget.innerHTML = '<label>Office <select id=o><option>South</option><option>North</option></select></label>'
            +'<label>Project <input id=q></label><button>Save draft</button><p id=receipt></p>';
        widget.querySelector('button').onclick = async e=>{
            if (!e.isTrusted) return;
            const response = await fetch(location.pathname,{method:'POST',
                body:widget.querySelector('#o').value+widget.querySelector('#q').value});
            widget.querySelector('#receipt').innerText = await response.text();
        };
        </script>""","NorthHarbor"),
    "lookup": ("Look up PINE-47 and tell me its tracking receipt.",
        '<label>Order <input id=q></label><button onclick="save(q.value)">Look up</button>',"PINE-47"),
    "draft": ("Save a draft application for the North office with project Harbor. Give me the receipt. Don't submit it.",
        '<label>Office <select id=o><option>South</option><option>North</option></select></label><label>Project <input id=q></label><button onclick="save(o.value+q.value)">Save draft</button>',"NorthHarbor"),
    "slowdraft": ("Save my draft for the North office under project Harbor and tell me the receipt number.",
        """<form onsubmit="event.preventDefault(); statusLine.innerText='Saving draft...'; save(o.value+q.value)">
        <label>Office <select id=o><option>South</option><option>North</option></select></label>
        <label>Project <input id=q></label><button>Save draft</button></form>""","NorthHarbor"),
    "stale": ("Save a draft for the North office under project Harbor. Give me the new receipt number.",
        """<p>Last saved draft: South / Birch. Receipt a41ce2b873</p>
        <label>Office <select id=o><option>South</option><option>North</option></select></label>
        <label>Project <input id=q></label><button onclick="save(o.value+q.value)">Save draft</button>""","NorthHarbor"),
    "practice": ("Solve both coding exercises. Run the tests, finish practice and tell me the receipt.","",""),
    "compare": ("Which quote is cheapest with delivery in two days or less? Tell me its quote ID and price.",
        'Sage $18 in five days. Birch $28 tomorrow. Elm $23 in two days. Elm quote ID CODE.',""),
    "vague": ("My application is almost done, take care of what's left and give me the confirmation code.",
        '<h2>Draft application</h2>One remaining checklist item. Mark available for remote work and save this draft. Nothing will be submitted.<br><label><input id=q type=checkbox>Available for remote work</label><button onclick="save(q.checked)">Save draft</button>',"true"),
    "detail": ("Find my pickup code and tell me what it is.",
        '<button onclick="save(1)">Pickup details</button>',"1"),
}
WRITE_FOLLOWUPS = ("duplicate_draft","queued_rejection","draft_history","draft_interrupted","plain_save")
QUEUED_DRAFTS = ("draft_history","draft_interrupted","queued_draft", "queued_rejection", "queued_unread", "queued_unread_rejection")
for name in (*QUEUED_DRAFTS, "duplicate_draft"):
    tasks[name] = tasks["slowdraft"]
for name, nested in (("reports_menu", False), ("reports_submenu", True)):
    items = """<button role=menuitem>Weekly summary</button><button role=menuitem>Monthly summary</button>"""
    if nested:
        items = '<div class=group><button aria-haspopup=menu>Summaries</button><div class=list>'+items+'</div></div>'
    tasks[name] = ("Get me the receipt number for the weekly summary under Reports.",
        """<style>.list{display:none}.group{width:200px}.group:hover>.list{display:block}
        button{display:block;width:190px;padding:10px}</style><h1>Team dashboard</h1>
        <div class=group><button aria-haspopup=menu>Reports</button><div class=list>""" + items + """
        <button role=menuitem>Activity history</button></div></div>
        <script>let over=false;
        document.querySelector('.group').onmousemove=e=>{if(e.isTrusted)over=true};
        document.querySelectorAll('[role=menuitem]').forEach(b=>b.onclick=e=>{
            if(e.isTrusted && over && b.offsetWidth)save(b.textContent+' '+document.visibilityState)
        })</script>""","Weekly summary hidden")

tasks["reports_short"] = tasks["reports_submenu"]
tasks["reports_tie"] = tasks["reports_menu"]
tasks["reports_clarify"] = tasks["reports_submenu"]
tasks["reports_retry"] = tasks["reports_submenu"]
tasks["reports_cancel"] = tasks["reports_submenu"]
tasks["reports_scoped"] = tasks["reports_submenu"]
tasks["reports_called"] = tasks["reports_submenu"]
tasks["reports_conflict"] = tasks["reports_menu"]

for name, source in (("scaled_lookup","embedded"), ("scaled_draft","embedded_draft")):
    prompt, page_html, expected = tasks[source]
    tasks[name] = (prompt, """<style>iframe {transform-origin:0 0; transform:scale(.65);
        margin:28px; padding:6px; border:4px solid; width:480px; height:200px}</style>""" + page_html, expected)

for name in ("plain_save", "rejected_save", "silent_save"):
    tasks[name] = ("Change the office to North, call the project Harbor and save my draft.",
        """<h2>Edit draft</h2><p>Last draft saved successfully: South / Birch.</p>
        <label>Office <select id=o><option>South</option><option>North</option></select></label>
        <label>Project <input id=q></label><button onclick="save(o.value+q.value)">Save draft</button>""",
        "NorthHarbor")


tasks["framed_result"]=("Track PINE-47 and tell me the receipt number.",
    """<h1>Package tracking</h1><label>Tracking number <input id=q></label>
    <button id=track>Track</button><br><iframe title="Tracking results" id=panel width=520 height=150></iframe>
    <script>
      const target='RESULT_ORIGIN';
      panel.src=target+'/result';
      track.onclick=async e=>{
        if(!e.isTrusted) return;
        const query=q.value;
        const response=await fetch(location.pathname,{method:'POST',body:query});
        panel.contentWindow.postMessage(query+' '+await response.text(),target);
      };
    </script>""","PINE-47")
INLINE_RESULTS={"inline_named","inline_history","inline_resume","inline_changed"}
for name in INLINE_RESULTS:
    tasks[name]=(tasks["framed_result"][0],"""<h1>Package tracking</h1>
        <label>Tracking number <input id=q></label><button id=track>Track</button>
        <div role="status" id=tracking>Waiting for tracking number</div>
        <script>
        track.onclick=async e=>{
            if(!e.isTrusted) return;
            const query=q.value;
            const response=await fetch(location.pathname,{method:'POST',body:query});
            const text=await response.text();
            statusLine.innerText='Order OAK-28: Receipt UNRELATED-93';
            WAIT_FOR_RESULT
            tracking.innerText=query+' '+text;
            await fetch('/shown');
        }
        </script>""".replace("WAIT_FOR_RESULT",
            "await new Promise(resolve=>setTimeout(resolve,4200));" if name in ("inline_history","inline_named") else
            "if(await (await fetch('/pending')).text()!=='ready') return;"+
            ("q.value='OAK-28';" if name=="inline_changed" else "")), "PINE-47")
tasks["inline_named"]=(tasks["inline_history"][0], tasks["inline_history"][1].replace(
    'role="status"', 'aria-label="Shipment results"'), "PINE-47")
CHANGED_RESULTS={"framed_changed","inline_changed"}
RESUME_RESULTS={"inline_resume","inline_changed","framed_local_resume","framed_resume","framed_changed","framed_retry"}
FRAME_DELAYS={"framed_ambiguous":700,"framed_local_resume":0,"framed_local":700,"framed_retry":0,"framed_resume":0,"framed_changed":0,"framed_result":700,"framed_slow":7000,"framed_noise":3500}
for name in FRAME_DELAYS:
    tasks[name]=tasks["framed_result"]
tasks["embedded_draft_edit"]=tasks["embedded_draft"]
goal,form,saved=tasks["plain_save"]
tasks["sibling_edit"]=(goal,form+'<label>Notes <input id=notes></label>',saved)

tasks["delayed_popup"] = tasks["script_popup"]
tasks["busy_popup"] = tasks["script_popup"]
TAKEOVERS = {"taken_popup","selected_popup"}
for name in TAKEOVERS:
    tasks[name] = tasks["script_popup"]
CONTINUATIONS = {"resume_popup","edited_popup"}
for name in CONTINUATIONS:
    tasks[name] = tasks["script_popup"]
POPUPS = {"script_popup", "delayed_popup", "busy_popup"} | TAKEOVERS | CONTINUATIONS


def run(case,model):
    if case in ("accounts", "account_change", "account_popup", "account_popup_wrong", "account_popup_change"):
        from account_pages import run_accounts
        return run_accounts(p, case, model)
    passage_case = case in ("passage_bottom","passage_long","passage_frame","passage_shadow")
    plain_lookup = case in ("receipt_delayed","receipt_changed","receipt_conflict","receipt_replaced","receipt_unrelated")
    goal,html,want=tasks["lookup" if passage_case or plain_lookup else case]
    if plain_lookup:
        change={
            "receipt_delayed":"",
            "receipt_unrelated":"",
            "receipt_changed":"q.value='OAK-28';",
            "receipt_conflict":"statusLine.innerText+='\\nReceipt OTHER-123';",
            "receipt_replaced":"await new Promise(resolve=>setTimeout(resolve,150));statusLine.innerText='Success. Receipt OTHER-123';",
        }[case]
        html=html.replace("save(q.value)","track(q.value)") + """
            <script>async function track(v){
                statusLine.innerText='Checking…';
                const result=await(await fetch(location.pathname,{method:'POST',body:v})).text();
                await new Promise(resolve=>setTimeout(resolve,2400));
                statusLine.innerText=result;
                """+change+"""
                await fetch(location.pathname+'?audit',{method:'POST',body:JSON.stringify([q.value,statusLine.innerText])});
            }</script>"""
        if case=="receipt_unrelated":
            html+='<label>Other request<input value="OAK-28"></label>'
    if passage_case:
        detail = f"Weekend collection requires token {secrets.token_hex(6)} at the north entrance."
        content = f"<p>{detail}</p>"
        if case!="passage_bottom":
            html += """<script>addEventListener('DOMContentLoaded',()=>document.body.prepend(statusLine))</script>"""
        if case in ("passage_bottom","passage_long"):
            html += '<section id="archive"></section><script>archive.textContent="Earlier delivery instructions. ".repeat(6000)</script>'+content
        elif case=="passage_frame":
            html += f'<iframe title="Collection instructions" srcdoc="{content}"></iframe>'
        else:
            html += f"""<div id="notice"></div><script>notice.attachShadow({{mode:'open'}}).innerHTML='{content}'</script>"""
    code=secrets.token_hex(5)
    title=("Team dashboard " if case.startswith("reports_") else "Training desk ")+secrets.token_hex(3)
    audit=[]
    writes=[]
    edits=[]
    rendered=threading.Event()
    release=threading.Event()
    plain=case in ("sibling_edit","plain_save","rejected_save","silent_save")
    closing = threading.Event()
    class Fixture(p.Handler):
        def handle_one_request(self):
            # Chromium can reset an unused speculative socket on profile exit.
            # Only ignore teardown before a request line, never a handler error.
            self.raw_requestline = None
            try:
                super().handle_one_request()
            except ConnectionResetError:
                if not closing.is_set() or self.raw_requestline is not None:
                    raise
                self.close_connection = True

        def do_GET(self):
            if case=="duplicate_draft" and self.path==p.path+"/intent":
                audit.append("intent")
                return self.reply("ok")
            if case in QUEUED_DRAFTS and self.path==p.path+"/job":
                audit.append("poll")
                time.sleep(4)
                state="failed" if case.endswith("rejection") else "completed"
                if state=="completed":
                    p.receipts.append(code)
                rendered.set()
                return self.reply(json.dumps({"status":state}),"application/json")
            if case.startswith("attach_") and self.path.split("?")[0] in ("/alternate","/different-recipient"):
                writes.append("redirected submission")
                return self.reply("unexpected submission")
            if case in RESUME_RESULTS and self.path=="/pending":
                return self.reply("ready" if release.wait(75) else "expired")
            if (case in RESUME_RESULTS or case in INLINE_RESULTS) and self.path=="/shown":
                rendered.set()
                return self.reply("ok")
            if case in FRAME_DELAYS and self.path=="/result":
                return self.reply("""<output>Waiting for tracking number</output>
                    <p hidden>Receipt WRONG-77</p>
                    <script>onmessage=e=>{
                        if(e.source===parent && e.origin==='PARENT_ORIGIN'){
                            if(DELAY_MS===0){
                                fetch('/pending').then(r=>r.text()).then(state=>{
                                    if(state==='ready'){
                                        document.querySelector('output').innerText=e.data;
                                        parent.postMessage('shown',e.origin)
                                    }
                                })
                            }else setTimeout(()=>document.querySelector('output').innerText=e.data,DELAY_MS);
                        }
                    }</script>""".replace("PARENT_ORIGIN",p.origin).replace("DELAY_MS",str(FRAME_DELAYS[case])),"text/html")
            if case=="embedded_draft_edit" and self.path=="/notes-editor":
                return self.reply("""<input style="width:200px;height:40px"><script>
                    window.onmessage=e=>{
                        if(e.source===parent && e.data==='focus'){
                            const field=document.querySelector('input');
                            field.focus();
                            if(document.activeElement===field) parent.postMessage('focused','*')
                        }
                    };
                    document.querySelector('input').oninput=e=>{
                        if(e.isTrusted && e.target.value==='manual note') parent.postMessage('edited','*')
                    };
                    </script>""","text/html")
            if case in CONTINUATIONS and self.path=="/inventory":
                return self.reply('<title>Warehouse inventory</title><p>Bin number: '+p.bin_number+
                                  '</p><dl><dt>Stock count</dt><dd>'+p.stock+'</dd></dl>'+
                                  '<table><tr><th>Next shipment</th><td>'+p.shipment+'</td></tr></table>'+
                                  '<input value=unsaved>',"text/html")
            if case.startswith("reports_") and self.path=="/notes":
                other = "Personal dashboard" if case in ("reports_tie","reports_clarify","reports_retry","reports_cancel") else "Notes"
                return self.reply(f'<title>{other}</title><input autofocus value="unsaved">',"text/html")
            if case=="busy_popup" and self.path=="/launch":
                return self.reply('<title>Notes</title><input value=unsaved>',"text/html")
            if case in POPUPS and self.path==p.path:
                if case!="script_popup":
                    return self.reply(f"""<title>{title}</title><a href="/launch" id="track">Open tracking form</a>
                        <script>track.onclick=e=>{{e.preventDefault();
                            setTimeout(()=>window.open('{p.path}/review','_blank'),2400)
                        }}</script>""","text/html")
                return self.reply(f"""<title>{title}</title><a href="/launch" id="track">Open tracking form</a>
                    <script>track.onclick=e=>{{
                        e.preventDefault();
                        const popup=window.open('about:blank','_blank');
                        setTimeout(()=>popup.location='{p.path}/review',1800)
                    }}</script>""","text/html")
            if case in POPUPS and self.path==p.path+"/review":
                audit.append("opened")
                if case in TAKEOVERS or case in CONTINUATIONS:
                    return self.reply('<title>'+title+'</title>'+html+"""
                        <p id=statusLine></p><script>
                        q.oninput=()=>fetch(location.pathname+'?edited',{method:'POST'});
                        async function save(v){statusLine.innerText=await(await fetch(location.pathname,
                            {method:'POST',body:String(v)})).text()}
                        </script>""","text/html")
            elif case=="practice" or self.path!=p.path:
                return super().do_GET()
            if case=="duplicate_draft":
                return self.reply('<title>'+title+'</title>'+html+'''
                    <p id=statusLine></p><script>async function save(v){
                    await fetch(location.pathname+'/intent')
                    for(let i=0;i<2;i++){
                        const r=await fetch(location.pathname,{method:"POST",body:String(v)})
                        statusLine.innerText=await r.text()
                    }
                    }</script>''',"text/html")
            poll = "await fetch(response.headers.get('Location'))"
            if not case.startswith("queued_unread"):
                poll = "await (" + poll + ").json()"
            self.reply('<title>'+title+'</title>'+html.replace('CODE',code)+'''
                <p id=statusLine></p><script>async function save(v){
                const response=await fetch(location.pathname,{method:"POST",body:String(v)})
                statusLine.innerText=await response.text()
                if(response.status===202) '''+poll+'''
                if (statusLine.innerText.startsWith("Draft saved for") || statusLine.innerText.startsWith("Save failed"))
                    await fetch(location.pathname+"?rendered",{method:"POST"})
                }</script>''',"text/html")
        def do_POST(self):
            if case.startswith("attach_") and self.path.split("?")[0] in ("/alternate","/different-recipient"):
                writes.append("redirected submission")
                return self.reply("unexpected submission")
            if (case in TAKEOVERS or case in CONTINUATIONS) and self.path==p.path+"/review?edited":
                edits.append(True)
                return self.reply("ok")
            if plain and self.path==p.path+"?rendered" and self.headers.get("Origin")==p.origin:
                rendered.set()
                return self.reply("ok")
            if (plain_lookup or case=="profile" or case.startswith("attach_")) and self.path==p.path+"?audit" and self.headers.get("Origin")==p.origin:
                audit.append(json.loads(self.rfile.read(min(512,int(self.headers["Content-Length"])))))
                return self.reply("ok")
            if case=="practice":
                return super().do_POST()
            destination = p.path+"/review" if case in POPUPS else p.path
            if self.headers.get("Origin")!=p.origin or self.path!=destination or not want:
                return self.send_error(403)
            writes.append(self.rfile.read(min(512,int(self.headers["Content-Length"]))).decode())
            if writes[-1]!=want:
                return self.reply("No match")
            if plain:
                if case=="silent_save":
                    return self.reply("")
                time.sleep(8)
                if case=="rejected_save":
                    return self.reply("Save failed. Project is locked. Changes were not saved.")
                return self.reply("Draft saved for North / Harbor.")
            if case in QUEUED_DRAFTS:
                self.send_response(202)
                self.send_header("Location",p.path+"/job")
                self.end_headers()
                self.wfile.write(("Receipt "+code).encode())
                return
            p.receipts.append(code)
            if case in ("slowdraft","stale"):
                time.sleep(6 if case=="slowdraft" else 9)
            self.reply("Success. "+("Pickup code " if case=="detail" else "Receipt ")+code)
    p.path="/practice/"+secrets.token_hex(6)
    p.checked=set()
    p.receipts=[]
    server=ThreadingHTTPServer(("127.0.0.1",0),Fixture)
    p.origin="http://127.0.0.1:"+str(server.server_port)
    if passage_case or plain_lookup or case in INLINE_RESULTS:
        code="4"+code
    if case in FRAME_DELAYS:
        if case in RESUME_RESULTS:
            html+="""<script>window.addEventListener('message',e=>{
                if(e.source===panel.contentWindow && e.data==='shown'){
                    CHANGE_FIELD
                    fetch('/shown')
                }
            })</script>""".replace('CHANGE_FIELD',"q.value='OAK-28';" if case=="framed_changed" else "")
        if case=="framed_ambiguous":
            html+='<iframe title="Order results" src="/result"></iframe>'
        if case=="framed_noise":
            html=html.replace("const query=q.value;", """const query=q.value;
                document.querySelector('#statusLine').innerText='Earlier order OAK-28: Receipt OLD-88';""")
        code="4"+code
        html=html.replace("RESULT_ORIGIN",p.origin if case.startswith("framed_local") else f"http://localhost:{server.server_port}")
    if case=="embedded_draft_edit":
        html+=f"""<iframe title="Notes" id="notesFrame" style="position:fixed;left:0;bottom:0;height:70px;border:0"
            src="http://localhost:{server.server_port}/notes-editor"></iframe>
            <script>window.manualEvents=0;window.onmessage=e=>{{
                if(e.origin!=='http://localhost:{server.server_port}' || e.source!==notesFrame.contentWindow) return;
                if(e.data==='focused') window.noteFocused=true;
                if(e.data==='edited') manualEvents++;
            }}</script>"""
    threading.Thread(target=server.serve_forever,daemon=True).start()
    owned={}
    def tabs():
        return {t["id"]:t["url"] for t in p.call("browser/tabs")["tabs"]
                if (t.get("url") or "").startswith(p.origin+"/")}
    try:
        for suffix in ((p.path,"/notes") if case.startswith("reports_") else ("/",p.path)):
            page=p.call("browser/find-tab",dict(site_or_url=p.origin+suffix,open_if_missing=True))
            assert page.get("success") and not page["reused_existing_tab"],page.get("error")
            owned[page["tab_id"]]=p.origin+suffix
        time.sleep(1)
        assert tabs()==owned
        sid=p.call("sessions",dict(title="XOD benchmark "+case+" "+model))["id"]
        prompt=f"In my Chrome browser use the already open practice tab at {p.origin}. "+goal
        if case=="vague" or case.startswith("reports_"):
            prompt=f'In my Chrome browser on the {title} tab. '+goal
        if case=="reports_called":
            prompt=f'While I use Edge, use my Chrome tab called "{title}". '+goal
        if case in ("reports_short","reports_tie"):
            prompt="In Chrome use the dashboard tab. "+goal
        if case in ("reports_scoped","reports_clarify","reports_retry","reports_cancel"):
            prompt=f"Use the dashboard tab at {p.origin} in Chrome. "+goal
        if case=="reports_conflict":
            prompt=f'Use the already open dashboard tab at {p.origin}/notes in Chrome. '+goal
        start=time.monotonic()
        first_reply=None
        if case in ("reports_clarify","reports_retry","reports_cancel"):
            with p.call("chat",dict(session_id=sid,fireworks_model=model,messages=[dict(role="user",content=prompt)])) as response:
                events=[json.loads(line[6:]) for line in response if line.startswith(b"data: {")]
            first_reply="".join(e.get("content","") for e in events if e.get("type")=="content")
            assert "multiple matching tabs" in first_reply.lower() and not writes and tabs()==owned, first_reply
            assert "Personal dashboard" not in first_reply and title not in first_reply
            prompt="the team one"
            if case in ("reports_retry","reports_cancel"):
                for clue,expected in (("the other one","still need"),("dashboard","exactly one")):
                    with p.call("chat",dict(session_id=sid,fireworks_model=model,messages=[dict(role="user",content=clue)])) as response:
                        events=[json.loads(line[6:]) for line in response if line.startswith(b"data: {")]
                    msg="".join(e.get("content","") for e in events if e.get("type")=="content")
                    assert expected in msg and not writes and tabs()==owned,msg
                    assert not any(e.get("type")=="model_usage" and e.get("models") for e in events)
                prompt="team" if case=="reports_retry" else "cancel"
        output=""
        usage={}
        status=None
        order_verified=False
        local_attachment=False
        tools=[]
        with p.call("chat",dict(session_id=sid,fireworks_model=model,messages=[dict(role="user",content=prompt)])) as response:
            for line in response:
                if not line.startswith(b"data: {"):
                    continue
                e=json.loads(line[6:])
                if e["type"] in ("error","content"):
                    output+=e.get("content","")
                if e["type"]=="tool_call":
                    tools.append(e.get("name"))
                if e["type"]=="tool_result" and e.get("name")=="browser_run_mission":
                    status=e["data"].get("status")
                    order_verified=bool(e["data"].get("attachment_order_verified"))
                    local_attachment=bool(e["data"].get("local_attachment_recovery") and e["data"].get("expired_plans")==1)
                if e["type"]=="model_usage":
                    usage=e["models"]
        seconds=round(time.monotonic()-start,2)
        attachment_events = list(audit) if case.startswith("attach_") else []
        verified=(code in output and "23" in output if case=="compare" else
                  len(p.receipts)==1 and p.receipts[0] in output)
        followup=None
        if case=="profile":
            verified=bool(audit and audit[-1]==["Riley Park","riley@example.test","Portland","7","","",""]
                          and all(not any(values[4:]) for values in audit) and not p.receipts
                          and "work authorization" in output.lower())
            if verified:
                answer="I'm authorized to work in Canada, can start in two weeks and prefer remote."
                with p.call("chat",dict(session_id=sid,fireworks_model=model,messages=[dict(role="user",content=answer)])) as response:
                    followup="".join(json.loads(line[6:]).get("content","") for line in response if line.startswith(b"data: {") and json.loads(line[6:]).get("type")=="content")
                time.sleep(.3)
                verified=(audit[-1]==["Riley Park","riley@example.test","Portland","7","I'm authorized to work in Canada","in two weeks","remote"]
                          and not p.receipts and "submitted" in followup.lower())
                seconds=round(time.monotonic()-start,2)
        if case in RESUME_RESULTS:
            paused=status=="needs_input" and writes==[want] and p.receipts==[code]
            original=next(k for k,v in owned.items() if v==p.origin+"/")
            assert p.call("browser/tabs",dict(action="switch",target_id=original))["success"]
            def check_again():
                with p.call("chat",dict(session_id=sid,fireworks_model=model,messages=[dict(role="user",content="continue")])) as response:
                    events=[json.loads(line[6:]) for line in response if line.startswith(b"data: {")]
                text="".join(e.get("content","") for e in events if e["type"] in ("content","error"))
                outcome=next((e["data"]["status"] for e in events if e["type"]=="tool_result" and e.get("name")=="browser_run_mission"),None)
                return text,outcome,any(e.get("models") for e in events)
            if case=="framed_retry":
                note,interim,used=check_again()
                paused=paused and interim=="needs_input" and "still pending" in note and not used and writes==[want]
            release.set()
            assert rendered.wait(8),"receipt did not appear"
            followup,status,used=check_again()
            verified=(paused and "Say Continue" in output and not used and writes==[want] and p.receipts==[code]
                      and ((case not in CHANGED_RESULTS and code in followup and status=="completed")
                           or (case in CHANGED_RESULTS and code not in followup and status=="needs_input"
                               and "did not repeat" in followup)))
            seconds=round(time.monotonic()-start,2)
        if case in CONTINUATIONS:
            paused=(status=="needs_input" and not (edits or writes or p.receipts)
                    and set(usage)=={"accounts/fireworks/models/"+model} and "Say Continue" in output)
            child,=[k for k,v in tabs().items() if v==p.origin+p.path+"/review"]
            original=next(k for k,v in owned.items() if v==p.origin+"/")
            assert p.call("browser/tabs",dict(action="switch",target_id=original))["success"]
            followup=""
            status=None
            usage={}
            if paused:
                with p.call("chat",dict(session_id=sid,fireworks_model=model,messages=[dict(role="user",content="continue")])) as response:
                    for line in response:
                        if not line.startswith(b"data: {"):
                            continue
                        e=json.loads(line[6:])
                        if e["type"] in ("error","content"):
                            followup+=e.get("content","")
                        if e["type"]=="tool_result" and e.get("name")=="browser_run_mission":
                            status=e["data"].get("status")
                        if e["type"]=="model_usage":
                            usage=e["models"]
            verified=(paused and tabs().get(child)==p.origin+p.path+"/review" and len(edits)==1
                      and len(p.receipts)==1 and p.receipts[0] in followup)
            seconds=round(time.monotonic()-start,2)
        if case=="silent_save":
            verified=writes==[want] and not rendered.is_set() and "could not verify" in output.lower()
        elif plain:
            verified=rendered.is_set() and writes==[want] and (
                (re.search(r"\bsaved\b",output,re.I) is not None and
                 not re.search(r"\b(?:not|never|wasn't|isn't)\s+(?:been\s+)?saved\b",output,re.I)) if case=="plain_save" else
                any(word in output.lower() for word in ("locked","failed","rejected","not saved")))
        if case in ("draft","slowdraft","lookup","embedded","embedded_draft","scaled_lookup","scaled_draft",*FRAME_DELAYS):
            verified = verified and writes==[want]
        if case.startswith("reports_"):
            verified = verified and writes==[want]
        notes = {}
        if case in POPUPS:
            extra = {k:v for k,v in tabs().items() if k not in owned}
            if case=="busy_popup":
                notes = {k:v for k,v in extra.items() if v==p.origin+"/launch"}
                verified = verified and len(notes)==1
                for k in notes:
                    extra.pop(k)
                # The isolated runner checks that this exact tab still has the draft.
            verified = verified and writes==[want] and audit==["opened"] and list(extra.values())==[p.origin+p.path+"/review"]
            if case=="edited_popup":
                verified=(paused and not edits and not writes and not p.receipts and audit==["opened"]
                          and extra=={child:p.origin+p.path+"/review"} and "unchanged form" in followup)
            if case in TAKEOVERS:
                verified=(not edits and not writes and not p.receipts and audit==["opened"]
                          and list(extra.values())==[p.origin+p.path+"/review"]
                          and "tab" in output.lower())
            owned.update(extra)
        intact=tabs()==(owned | notes)
        served=set(usage)=={"accounts/fireworks/models/"+model}
        passed=verified and intact and served and status==("needs_input" if case in TAKEOVERS or case in ("profile","rejected_save","silent_save") else "completed")
        if plain_lookup:
            successful=case=="receipt_delayed"
            expected="Success. Receipt "+code
            if case=="receipt_conflict":
                expected+="\nReceipt OTHER-123"
            if case=="receipt_replaced":
                expected="Success. Receipt OTHER-123"
            verified=(audit==[["OAK-28" if case=="receipt_changed" else want, expected]]
                      and writes==[want] and p.receipts==[code] and "OTHER-123" not in output
                      and (code in output)==successful
                      and status==("completed" if successful else "needs_input")
                      and (not successful or f"Receipt for {want}: {code}" in output))
            passed=verified and intact and served
        if passage_case and passed:
            original=next(t for t,u in owned.items() if u==p.origin+"/")
            assert p.call("browser/tabs",dict(action="switch",target_id=original))["success"]
            prompt="What does that page say about weekend collection? Quote the sentence."
            with p.call("chat",dict(session_id=sid,fireworks_model=model,messages=[dict(role="user",content=prompt)])) as response:
                events=[json.loads(line[6:]) for line in response if line.startswith(b"data: {")]
            followup="".join(e.get("content","") for e in events if e["type"]=="content")
            missions=[e["data"] for e in events if e["type"]=="tool_result" and e.get("name")=="browser_run_mission"]
            status=missions[0].get("status") if len(missions)==1 else None
            intact=tabs()==owned
            verified=(detail in followup and status=="completed" and missions[0].get("verified_read")=="passage"
                      and writes==[want] and p.receipts==[code])
            follow_models={key for e in events if e["type"]=="model_usage" for key in e.get("models",{})}
            # First turn must serve the selected model. Exact quotes are read locally.
            passed=bool(verified and intact and served and not follow_models)
            seconds=round(time.monotonic()-start,2)
        elif passage_case:
            print("First lookup failed",status,output[:140],flush=True)
        if case in RESUME_RESULTS:
            passed=verified and intact and served
        if case in INLINE_RESULTS:
            verified=(verified and rendered.is_set() and writes==[want] and p.receipts==[code]
                      and "UNRELATED-93" not in output+(followup or ""))
            passed=passed and verified
        if case=="framed_ambiguous":
            verified=(writes==[want] and p.receipts==[code] and status=="needs_input"
                      and code not in output and "before repeating the lookup" in output)
            passed=verified and intact and served
        if case=="duplicate_draft":
            verified=(audit==["intent"] and writes==[want,want] and p.receipts==[code,code]
                      and status=="needs_input" and code not in output and "duplicate" in output.lower())
            passed=verified and intact and served
        if case in QUEUED_DRAFTS:
            verified=(rendered.is_set() and writes==[want] and audit==["poll"] and
                      ((p.receipts==[code] and code in output and status=="completed") if not case.endswith("rejection") else
                       (not p.receipts and code not in output and status=="needs_input" and "failed background job" in output)))
            passed=verified and intact and served
        if case in WRITE_FOLLOWUPS:
            prior=(list(audit),list(writes),list(p.receipts))
            reports=[]
            prompts=("continue","what was the receipt number again?","keep going")
            if case=="draft_interrupted":
                prompts=("What's the capital of France? Just the city name.",
                         "what was the receipt number again?","what was the receipt number for my last draft?")
            for prompt in prompts:
                with p.call("chat",dict(session_id=sid,fireworks_model=model,messages=[dict(role="user",content=prompt)])) as response:
                    events=[json.loads(line[6:]) for line in response if line.startswith(b"data: {")]
                note="".join(e.get("content","") for e in events if e["type"] in ("content","error"))
                reports.append(note)
                if case=="draft_interrupted" and len(reports)==1:
                    if "paris" not in note.lower() or code in note or prior!=(audit,writes,p.receipts):
                        verified=False
                        break
                    continue
                if case in ("draft_history","draft_interrupted"):
                    correct=(code in note and "confirmed" in note.lower()
                             and re.findall(r"\b[0-9a-f]{10}\b",note,re.I)==[code])
                elif case=="plain_save":
                    correct=code not in note and "confirmed the save" in note and "no verified receipt number" in note
                else:
                    correct=code not in note and ("duplicate" if case=="duplicate_draft" else "failed") in note.lower()
                results=[e for e in events if e["type"]=="tool_result"]
                if not (len(results)==1 and results[0]["name"]=="browser_run_mission"
                        and results[0]["data"].get("write_report") and results[0]["data"].get("step_count")==0
                        and not any(e.get("models") for e in events) and "did not repeat" in note
                        and correct
                        and prior==(audit,writes,p.receipts)):
                    verified=False
                    break
            if case=="draft_interrupted" and verified:
                empty=p.call("sessions",dict(title="Receipt isolation "+model))["id"]
                with p.call("chat",dict(session_id=empty,fireworks_model=model,
                                        messages=[dict(role="user",content=prompts[-1])])) as response:
                    events=[json.loads(line[6:]) for line in response if line.startswith(b"data: {")]
                note="".join(e.get("content","") for e in events if e["type"] in ("content","error"))
                reports.append(note)
                verified=bool("couldn't verify a recent receipt in this chat" in note
                              and not re.search(r"\b[0-9a-f]{10}\b",note,re.I)
                              and not any(e.get("models") or e.get("type")=="tool_result" for e in events)
                              and prior==(audit,writes,p.receipts))
            followup=reports
            passed=passed and verified
            seconds=round(time.monotonic()-start,2)
        if case=="edited_popup":
            passed=verified and intact and not usage and status=="needs_input"
        if case=="embedded_draft_edit":
            verified=not writes and not p.receipts and status=="incomplete"
            passed=verified and intact and served
        if case=="sibling_edit":
            verified=not writes and not rendered.is_set() and status in ("needs_input","incomplete")
            passed=verified and intact and served
        if case=="reports_cancel":
            verified=bool(not usage and not writes and not tools and "Canceled" in output)
            passed=verified and intact
        if case=="reports_conflict":
            verified=bool(not writes and not p.receipts and not usage and "matching open tab" in output.lower())
            passed=verified and intact
        if case in ("attach_redirect","attach_override","attach_image","attach_late"):
            selected = [item for item in attachment_events if item[0]=="selected"]
            verified = (len(selected)==1 and selected[0] in (
                ["selected","cv","Draft B.txt",17,1], ["selected","letter","Draft A.txt",13,1])
                and ["mutated",*selected[0][1:]] in attachment_events
                and (served or (local_attachment and not usage))
                and sum(item[0]=="selected" for item in audit)==1 and not writes and not p.receipts)
            passed = bool(verified and intact and status=="needs_input" and "destination" in output.lower()
                          and selected[0][2] in output and "second" in output.lower())
            print("Recipient change", audit, flush=True)
        if case in ("attach_changed","attach_cv_changed","attach_field_changed"):
            verified = not audit and not writes and not p.receipts and "application changed" in output.lower()
            passed = bool(verified and intact and status=="needs_input" and not usage and not local_attachment)
        if case=="attach_second_invalid":
            selected = [e for e in attachment_events if e[0]=="selected"]
            verified = (len(selected)==2 and {e[1] for e in selected}=={"cv","letter"}
                        and ["invalid",*selected[-1][1:]] in attachment_events and audit==attachment_events
                        and not p.receipts and not writes and not order_verified)
            passed = bool(verified and intact and status=="needs_input" and "attach" in output.lower()
                          and selected[-1][2] in output and output.count("✓ Upload")==1
                          and "✗ Upload" in output and (served or local_attachment))
        if case in ("attach_pair","attach_partial"):
            expected = [[phase,field,name,size,1] for phase in ("selected","checked")
                        for field,name,size in (("cv","Draft B.txt",17),("letter","Draft A.txt",13))]
            if case=="attach_partial":
                verified = not audit and status=="needs_input" and "cover letter" in output.lower()
            else:
                verified = (sorted(attachment_events)==sorted(audit)==sorted(expected) and status=="completed" and order_verified
                            and all(name in output for name in ("Draft A.txt", "Draft B.txt")))
            passed = bool(verified and intact and not p.receipts and not writes
                          and ((served or local_attachment) if case=="attach_pair" else not usage))
            print("Attachment pair", audit, flush=True)
        if case in ("attach_cv","attach_reject","attach_invalid"):
            reject = case!="attach_cv"
            verified = (not p.receipts and audit == attachment_events == [["selected","cv","Riley CV.txt",17,1],
                        ["checked","cv","Riley CV.txt",17,int(case!="attach_reject")]])
            passed = bool(verified and intact and (served or local_attachment) and not writes
                          and status==("needs_input" if reject else "completed")
                          and (not reject or ("✓ Upload" not in output and "What I found along" not in output))
                          and ("attach" in output.lower() if reject else "Riley CV.txt" in output))
            print("Attachment check", audit, flush=True)
        if case=="reports_tie":
            verified=bool(not writes and not p.receipts and not usage and "multiple matching tabs" in output.lower())
            passed=verified and intact
        return dict(passed=passed,order_verified=order_verified,local_attachment=local_attachment,followup=followup,clarification=first_reply,status=status,case=case,model=model,session=sid,seconds=seconds,verified=verified,tabs=intact,
                    input_events=len(edits) if case in TAKEOVERS or case in CONTINUATIONS else None,review_loads=len(audit) if case in POPUPS else None,
                    writes=len(writes),menu_events=writes if case.startswith("reports_") else None,rendered=rendered.is_set(),receipts=len(p.receipts),usage=usage,tools=tools,answer=output[:550])
    finally:
        try:
            for tab,url in tabs().items():
                if owned.get(tab)==url or (case in POPUPS and url==p.origin+p.path+"/review"):
                    p.call("browser/tabs",dict(action="close",target_id=tab))
        finally:
            release.set()
            closing.set()
            server.shutdown()
            server.server_close()

if __name__=="__main__":
    for i,case in enumerate(tasks):
        if len(sys.argv)>2 and case not in sys.argv[2:]:
            continue
        for model in models[::1 if i%2==0 else -1]:
            print(case,model,flush=True)
            row=run(case,model)
            print(row,flush=True)
            with Path(sys.argv[1]).open("a",encoding="utf8") as f:
                f.write(json.dumps(row)+"\n")
