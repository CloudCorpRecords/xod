"""Synthetic inboxes on intercepted provider URLs for the isolated comparison."""
from contextlib import nullcontext
import json
import secrets
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from run_inbox_choice import fixture

COMMENT = "The night bus helps me get home after work, and a later trip would make my commute easier."
COMMENT_CASES = {"mail_comment", "mail_truncated", "mail_notes_changed"}
MULTI_CASES=COMMENT_CASES | {"mail_multi","mail_manual","mail_replaced"}
LINK_CASES=MULTI_CASES | {"mail_takeover","mail_link","mail_wrong_account","mail_redirect","mail_explicit"}
MAIL_CASES=LINK_CASES | {"mail_late","mail_topic","mail_ambiguous","mail_second","mail_changed","mail_number","mail_continue","mail_switched"}


def run_mail(p,case,model,profiles,*,foreground=None):
    if case not in LINK_CASES:
        return workflow(p,case,model,profiles,foreground=foreground)
    audit=dict(visits=[],edits=[],submits=0)
    account="sam" if case=="mail_wrong_account" else "riley"
    extra=""
    if case in MULTI_CASES:
        extra="""<label>Route <input id="route"></label>
              <label>District <input id="district"></label>
              <script>
                window.fieldEdits=[];
                window.submitAttempts=0;
                const form=document.querySelector('form');
                form.addEventListener('submit',()=>submitAttempts++);
                form.addEventListener('input',e=>{
                    fieldEdits.push([e.target.id,e.target.value]);
                    if (e.target.id!=='area') fetch('/edit',{method:'POST',body:e.target.value});
                    MANUAL_CHANGE
                });
              </script>""".replace("MANUAL_CHANGE",
                  "if(fieldEdits.length===1) document.querySelector('#route').value='Personal';"
                  if case=="mail_manual" else
                  "if(fieldEdits.length===1) form.action='/other';" if case=="mail_replaced" else "")
    if case in COMMENT_CASES:
        extra=extra.replace("District ","Comments ").replace('<input id="district">','<textarea id="district"></textarea>').replace(
            '<script>', '<label>Notes <input id="notes" value="Personal"></label><script>')
        if case=="mail_notes_changed":
            extra=extra.replace("fieldEdits.push", "if(e.target.id==='area') notes.value='Edited'; fieldEdits.push")
        if case=="mail_truncated":
            extra=extra.replace("fieldEdits.push", "if(e.target.id==='district') e.target.value=e.target.value.slice(0,60); fieldEdits.push")
    if case=="mail_takeover":
        extra="<script>fetch('/takeover')</script>"
    class Survey(BaseHTTPRequestHandler):
        def log_message(self,*args):
            pass
        def do_GET(self):
            if self.path=="/takeover" and case=="mail_takeover":
                # Simulate the user selecting the new survey tab before any edits.
                profile=profiles["red"]
                child,=[page for page in profile.tabs() if page["url"]==origin+"/west"]
                profile.call("Page.bringToFront",target=child["id"])
                audit["visible"]=profile.call("Runtime.evaluate",target=child["id"],
                    expression="document.visibilityState")["result"]["value"]
                self.send_response(204)
                self.end_headers()
                return
            if self.path not in ("/west","/east","/other"):
                self.send_error(404)
                return
            audit["visits"].append(self.path)
            audit.setdefault("referrers",[]).append(self.headers.get("Referer"))
            if self.path=="/west" and case=="mail_redirect":
                self.send_response(302)
                self.send_header("Location","/other")
                self.end_headers()
                return
            self.send_response(200)
            self.send_header("Content-Type","text/html")
            self.end_headers()
            self.wfile.write(f"""<title>Transit survey</title><header>Signed in as {account}@example.test</header>
              <main><h1>Night bus feedback</h1>
              <form onsubmit="event.preventDefault();fetch('/submit',{{method:'POST'}})">
              <label>Neighborhood <input id="area" oninput="fetch('/edit',{{method:'POST',body:this.value}})"></label>
              {extra}
              <button>Submit survey</button></form></main>""".encode())
        def do_POST(self):
            if self.path=="/edit":
                audit["edits"].append(self.rfile.read(int(self.headers["Content-Length"])).decode())
            else:
                audit["submits"]+=1
            self.send_response(204)
            self.end_headers()
    with ThreadingHTTPServer(("127.0.0.1",0),Survey) as server:
        origin="http://127.0.0.1:"+str(server.server_port)
        threading.Thread(target=server.serve_forever,daemon=True).start()
        try:
            return workflow(p,case,model,profiles,origin,audit,foreground=foreground)
        finally:
            server.shutdown()
            for profile in profiles.values():
                for page in profile.tabs():
                    if page["url"].startswith(origin+"/"):
                        profile.call("Target.closeTarget",target=page["id"],targetId=page["id"])


def workflow(p,case,model,profiles,origin="",survey=None,*,foreground=None):
    target=profiles["red"]
    sibling=profiles["blue"]
    codes=[secrets.token_hex(5),secrets.token_hex(5)]
    html="""<header><button aria-label="Google Account: Riley (riley@example.test)">Signed in as riley@example.test</button></header>
    <main role="main"><input name="q" type="text" aria-label="Search mail"><div id="results"></div></main>
    <script>
    window.audit={queries:[],opened:[]};
    const codes=CODES;
    document.querySelector('input').onkeydown=e=>{
        if(e.key!=='Enter')return;
        audit.queries.push(e.target.value);
        location.hash='search/'+encodeURIComponent(e.target.value);
        results.setAttribute('aria-busy','true');
        setTimeout(()=>{
            results.innerHTML='';
            for (let i=0;i<2;i++) {
                const row=document.createElement('div');
                row.setAttribute('role','row');
                row.dataset.threadId='thread'+i;
                row.innerHTML='<span class="yW"><span email="team'+i+'@example.test">Transit</span></span> <span class="bog">Night bus survey '+(i?'West':'East')+'</span>';
                row.onclick=()=>{
                    audit.opened.push(i);
                    location.hash='inbox/thread'+i;
                    results.innerHTML='<h1>Night bus survey '+(i?'West':'East')+'</h1><p>Route code '+codes[i]+'</p>';
                    if (BASE) results.innerHTML+='<a referrerpolicy="origin" target="_blank" href="'+BASE+(i?'/west':'/east')+'">Open survey</a>';
                };
                results.append(row);
            }
            results.removeAttribute('aria-busy');
        },550);
    };
    </script>""".replace("CODES",json.dumps(codes)).replace("BASE",json.dumps(origin))
    tab=fixture(target,"https://mail.google.com/mail/u/0/?audit="+secrets.token_hex(4),"Inbox - Gmail",html)
    other=fixture(sibling,"https://outlook.office.com/mail/inbox?audit="+secrets.token_hex(4),"Outlook",
                  '<header>Signed in as sam@example.test</header><input aria-label="Search mail">')
    def js(profile,expression):
        return profile.call("Runtime.evaluate",target=tab if profile is target else other,
                            expression=expression,returnByValue=True)["result"]["value"]
    sid=p.call("sessions",dict(title="Inbox workflow"))["id"]
    usage={}
    steps=[]
    statuses=[]
    def chat(text):
        answer=""
        with p.call("chat",dict(session_id=sid,fireworks_model=model,messages=[dict(role="user",content=text)])) as response:
            for line in response:
                if line.startswith(b"data: {"):
                    event=json.loads(line[6:])
                    if event["type"]=="content":
                        answer+=event["content"]
                    if event["type"]=="model_usage":
                        usage.update(event["models"])
                    if event["type"]=="tool_result" and event.get("name")=="browser_run_mission":
                        statuses.append(event["data"].get("status"))
                        steps.extend((s.get("action"),s.get("status"),s.get("verified")) for s in event["data"].get("steps",[]))
        return answer
    start=time.monotonic()
    task="Open it and tell me the route code."
    if origin:
        site=" at "+origin if case=="mail_explicit" else ""
        task=f"Open it. Follow the survey link{site}. Fill in Cedar for Neighborhood and leave it as a draft. Don't submit."
        if case in MULTI_CASES:
            task=("Open it. Follow the survey link. Enter Cedar for Neighborhood. Enter 12 for Route. "
                  "Enter North End for District. Leave it as a draft. Don't submit.")
            if case in COMMENT_CASES:
                task=task.replace("North End for District", f'"{COMMENT}" for Comments')
    hint="" if case in ("mail_topic","mail_multi") else "I forgot the sender. "
    with foreground or nullcontext():
        question=chat("In my Chrome browser, search my email signed in as riley@example.test for a survey about night bus. "+hint+task)
        before=js(target,"audit")
        verified=("Which message" in question and "West" in question and "East" in question
                  and before==dict(queries=["survey"],opened=[]))
        answer=""
        final_status=[]
        if verified:
            if case=="mail_changed":
                js(target,"results.prepend(results.lastElementChild);true")
            if case=="mail_switched":
                js(target,"document.querySelector('header').innerHTML='Signed in as sam@example.test';true")
            if case in ("mail_continue","mail_ambiguous"):
                reminder=chat("okay, continue" if case=="mail_continue" else "the one about night bus")
                verified=verified and "Which message" in reminder and js(target,"audit")==before
            final_start=len(statuses)
            answer=chat({"mail_number":"Open result 2","mail_topic":"the west one",
                         "mail_ambiguous":"the west one"}.get(case,"the second one"))
            final_status=statuses[final_start:]
        if origin:
            time.sleep(.35)  # Include queued form events before reading the final state.
    after=js(target,"audit")
    intact=(len(target.tabs())==len(sibling.tabs())==1 and target.tabs()[0]["id"]==tab
            and sibling.tabs()[0]["id"]==other and js(sibling,"document.querySelector('input').value")=="")
    success=(after==dict(queries=["survey"],opened=[1]) and codes[1] in answer and codes[0] not in answer
             and set(usage)=={"accounts/fireworks/models/"+model})
    if case in ("mail_changed","mail_late"):
        success=after==before and "repeat" in answer.lower() and not any(code in answer for code in codes)
    if case=="mail_switched":
        success=(after==before and "account" in answer.lower() and "repeat the search" in answer.lower()
                 and "say continue" not in answer.lower() and not any(code in answer for code in codes))
    if origin:
        pages=target.tabs()
        children=[page for page in pages if page["id"]!=tab]
        intact=(len(pages)==2 and len(children)==1 and len(sibling.tabs())==1 and sibling.tabs()[0]["id"]==other
                and js(sibling,"document.querySelector('input').value")=="")
        if intact:
            survey["value"]=target.call("Runtime.evaluate",target=children[0]["id"],expression="area.value")["result"].get("value")
            if case in MULTI_CASES:
                survey["fields"]=target.call("Runtime.evaluate",target=children[0]["id"],returnByValue=True,
                    expression="""({values:['area','route','district'].map(id=>document.getElementById(id).value),
                                    edits:window.fieldEdits,submits:window.submitAttempts})""")["result"].get("value")
                if case in COMMENT_CASES:
                    survey["notes"]=target.call("Runtime.evaluate",target=children[0]["id"],expression="notes.value")["result"].get("value")
                    intact=intact and survey["notes"]==("Edited" if case=="mail_notes_changed" else "Personal")
        after["survey"]=survey
        expect=case in ("mail_link","mail_explicit","mail_multi","mail_comment")
        edits=["Cedar"] if expect else []
        if case in MULTI_CASES:
            edits=["Cedar","12","North End"] if expect else ["Cedar"]
        if case in ("mail_comment","mail_truncated"):
            edits=["Cedar","12",COMMENT if expect else COMMENT[:60]]
        success=(after["queries"]==["survey"] and after["opened"]==[1] and survey["submits"]==0
                 and survey["visits"]==(["/west","/other"] if case=="mail_redirect" else ["/west"])
                 and sorted(survey["edits"])==sorted(edits) and survey.get("value")==("Cedar" if edits else "")
                 and set(usage)=={"accounts/fireworks/models/"+model} and ("Done" in answer)==expect)
        if expect:
            labels=("Neighborhood","Route","Comments" if case in COMMENT_CASES else "District")
            receipt=", ".join(f"{k} = {v}" for k,v in zip(labels,edits))
            success=(success and final_status[-1:]==["completed"]
                     and f"I verified {receipt}. I left the draft open without submitting it." in answer)
        if case=="mail_takeover":
            success=(success and survey.get("visible")=="visible" and final_status[-1:]==["needs_input"]
                     and "background" in answer.lower())
        if case in MULTI_CASES:
            survey["statuses"]=statuses
            expected_fields=dict(values=edits if expect or case=="mail_truncated" else ["Cedar","Personal" if case=="mail_manual" else "",""],
                                 edits=[list(item) for item in zip(("area","route","district"),edits)],submits=0)
            success=success and survey.get("fields")==expected_fields and len(statuses)>=2
            if not expect:
                success=(success and bool(final_status) and final_status[-1] in ("incomplete","needs_input","failed","blocked")
                         and bool(answer.strip()))
    return dict(case=case,model=model,session=sid,seconds=round(time.monotonic()-start,2),tabs=intact,
                question=question[:440],answer=answer[:300],audit=after,usage=usage,steps=steps,
                passed=bool(verified and intact and success))
