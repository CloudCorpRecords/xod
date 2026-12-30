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
RESUME_CASES={"mail_resume","mail_resume_changed","mail_resume_reload"}
SAME_TAB={"mail_same","mail_delayed","mail_same_wrong","mail_same_redirect"}
INVALID_CASES={"mail_invalid","mail_aria_invalid"}
EXISTING_CASES={"mail_select_existing","mail_existing","mail_existing_wrong","mail_existing_edited"}
SELECT_PAUSE={"mail_select_before","mail_select_after"}
MANY_RESUME={"mail_many_resume","mail_many_changed"}
LATE_RESUME=MANY_RESUME | SELECT_PAUSE | {"mail_select_recode","mail_late_resume","mail_late_changed"}
LATE_CASES=LATE_RESUME | {"mail_late_first","mail_late_second"}
SELECT_OK=SELECT_PAUSE | {"mail_select_existing","mail_select","mail_select_mid"}
SELECT_CASES=SELECT_OK | {"mail_select_recode","mail_select_disabled","mail_select_duplicate","mail_select_reset"}
MANY_CASES=MANY_RESUME | {"mail_many","mail_many_prior","mail_many_drop","mail_many_disabled"}
COMBO_RESUME={"mail_combo_resume","mail_combo_rebound"}
FILTER_STOP={"mail_filter_noop","mail_filter_changed","mail_filter_redirect"}
FILTER_CASES=FILTER_STOP | {"mail_filter","mail_filter_search"}
COMBO_STOP=FILTER_STOP | {"mail_combo_rebound","mail_combo_duplicate","mail_combo_takeover","mail_combo_changed","mail_combo_account"}
COMBO_CASES=FILTER_CASES | {"mail_combo","mail_combo_resume"} | COMBO_STOP
SELECTED_INBOX={"mail_selected","mail_selected_switch","mail_selected_draft"}
MULTI_CASES={"mail_selected_draft"} | COMBO_CASES | MANY_CASES | SELECT_CASES | LATE_CASES | EXISTING_CASES | INVALID_CASES | RESUME_CASES | {"mail_same","mail_delayed"} | COMMENT_CASES | {"mail_multi","mail_manual","mail_replaced"}
LINK_CASES=SAME_TAB | MULTI_CASES | {"mail_takeover","mail_link","mail_wrong_account","mail_redirect","mail_explicit"}
MAIL_CASES=LINK_CASES | SELECTED_INBOX | {"mail_late","mail_topic","mail_ambiguous","mail_second","mail_changed","mail_number","mail_continue","mail_switched"}


def late_takeover(sb, case, selected, ports):
    """Select the real fixture tab after account verification but before DOM dispatch."""
    import websockets
    original=sb.interact_by_index
    trigger={"mail_late_first":"Cedar","mail_select_before":"North End","mail_select_recode":"North End"}.get(case,"12")
    async def takeover(*args,**kwargs):
        if not selected and kwargs.get("draft_guard") and kwargs.get("text")==trigger:
            tab,port=sb.active_tab_id,sb.active_port()
            assert port in ports and sb.current_url.startswith("http://127.0.0.1:") and sb.current_url.endswith("/west")
            async with websockets.connect(f"ws://127.0.0.1:{port}/devtools/page/{tab}") as ws:
                await sb._send_cdp(ws,"Page.bringToFront")
                state=await sb._send_cdp(ws,"Runtime.evaluate",{"expression":"document.visibilityState"})
                selected.append(state["result"]["value"])
        return await original(*args,**kwargs)
    return takeover


def run_mail(p,case,model,profiles,*,foreground=None):
    if case not in LINK_CASES:
        return workflow(p,case,model,profiles,foreground=foreground)
    audit=dict(visits=[],edits=[],submits=0)
    account="sam" if case in ("mail_wrong_account","mail_same_wrong","mail_existing_wrong") else "riley"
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
    if case in MANY_CASES:
        prior="selected" if case=="mail_many_prior" else ""
        blocked="disabled" if case=="mail_many_disabled" else ""
        menu=f"""<select id="district" multiple required>
            <option value="S">South</option><option value="W" {prior}>West</option>
            <option value="N" {blocked}>North End</option></select>"""
        extra=extra.replace('<input id="district">',menu)
        extra+="""
        <script>
        window.choices=()=>Array.from(district.selectedOptions,o=>o.value);
        window.events=[];
        for(const type of ['input','change']) district.addEventListener(type,()=>events.push([type,choices()]));
        </script>"""
        if case=="mail_many_drop":
            extra+="<script>district.addEventListener('change',()=>district.options[2].selected=false)</script>"
    if case in COMBO_CASES:
        extra=extra.replace('<input id="district">', '<input id="district" readonly role="combobox" '
                            'aria-controls="regions" aria-expanded="false">')
        extra+="""<button id="other" type="button">North End</button>
          <script>
          window.comboClicks=[];
          other.onclick=()=>comboClicks.push('decoy');
          district.onclick=()=>{
            comboClicks.push('open');
            district.setAttribute('aria-expanded','true');
            setTimeout(()=>{
              const menu=document.createElement('div');
              menu.id='regions';
              menu.setAttribute('role','listbox');
              menu.innerHTML='<div role="option">South</div><div role="option">North End</div>MORE';
              menu.onclick=e=>{
                comboClicks.push(e.isTrusted ? e.target.innerText : 'untrusted');
                district.value=e.target.innerText;
                district.setAttribute('aria-expanded','false');
                menu.remove();
                district.dispatchEvent(new Event('input',{bubbles:true}));
              };
              document.body.appendChild(menu);
            },850);
          };
          </script>""".replace('MORE','<div role="option">North End</div>' if case=='mail_combo_duplicate' else '')
        if case in COMBO_RESUME | {"mail_combo_takeover","mail_combo_changed","mail_combo_account"}:
            change="fetch('/takeover')" if case in COMBO_RESUME | {"mail_combo_takeover"} else "route.value='Personal'"
            if case=="mail_combo_account":
                change="document.querySelector('header').textContent='Signed in as sam@example.test'"
            extra=extra.replace("comboClicks.push('open');", "comboClicks.push('open');"+change+";")
    if case in FILTER_CASES:
        extra=extra.replace('readonly role="combobox"', 'aria-autocomplete="list" role="combobox"')
        extra=extra.replace('fieldEdits.push', "if(e.target.id==='district' && !window.chosen) return; fieldEdits.push")
        extra=extra.replace("district.onclick=()=>{", """
          window.queries=[];
          district.onclick=()=>{comboClicks.push('open')};
          district.oninput=()=>{
            if(window.chosen) return;
            queries.push(district.value);
            if(!district.value || !'North End'.startsWith(district.value)) return;
        """).replace("comboClicks.push('open');\n            district.setAttribute", "district.setAttribute")
        extra=extra.replace("district.value=e.target.innerText;", "window.chosen=true;district.value=e.target.innerText;")
        if case=="mail_filter_search":
            extra=extra.replace('id="district" aria-autocomplete="list"', 'id="district" type="search" aria-autocomplete="list"')
        if case=="mail_filter_noop":
            extra=extra.replace("window.chosen=true;district.value=e.target.innerText;", "").replace(
                "district.dispatchEvent(new Event('input',{bubbles:true}));", "")
        if case=="mail_filter_changed":
            extra=extra.replace("queries.push(district.value);","queries.push(district.value);route.value='Personal';")
        if case=="mail_filter_redirect":
            extra+="<script>district.onbeforeinput=()=>route.focus()</script>"
    if case in SELECT_CASES:
        choices='<option value="" disabled selected>Pick one</option><option value="S">South</option>'
        choices+=('<optgroup label="Unavailable" disabled><option value="N">North End</option></optgroup>'
                  if case=="mail_select_disabled" else '<option value="N">North End</option>')
        if case=="mail_select_duplicate":
            choices+='<option value="N2">North End</option>'
        extra=extra.replace('<input id="district">','<select id="district" required>'+choices+'</select>')
        extra+= """<script>window.selectionEvents=[];
        district.addEventListener('change',()=>selectionEvents.push(district.value));</script>"""
        if case=="mail_select_reset":
            extra+="<script>district.addEventListener('change',()=>district.selectedIndex=0);</script>"
    if case in COMMENT_CASES:
        extra=extra.replace("District ","Comments ").replace('<input id="district">','<textarea id="district"></textarea>').replace(
            '<script>', '<label>Notes <input id="notes" value="Personal"></label><script>')
        if case=="mail_notes_changed":
            extra=extra.replace("fieldEdits.push", "if(e.target.id==='area') notes.value='Edited'; fieldEdits.push")
        if case=="mail_truncated":
            extra=extra.replace("fieldEdits.push", "if(e.target.id==='district') e.target.value=e.target.value.slice(0,60); fieldEdits.push")
    if case in INVALID_CASES:
        reject = ("area.setCustomValidity('Outside service area')" if case=="mail_invalid"
                  else "area.setAttribute('aria-invalid','true')")
        extra=extra.replace("fieldEdits.push", "if(e.target.id==='district') "+reject+"; fieldEdits.push")
    if case in RESUME_CASES | {"mail_takeover"}:
        extra+="<script>fetch('/takeover')</script>"
    class Survey(BaseHTTPRequestHandler):
        def log_message(self,*args):
            pass
        def do_GET(self):
            if self.path=="/takeover" and case in RESUME_CASES | COMBO_RESUME | {"mail_takeover","mail_combo_takeover"}:
                # Reloading the same page must not trigger another takeover.
                if "visible" in audit:
                    self.send_response(204)
                    self.end_headers()
                    return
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
            if self.path=="/west" and case in ("mail_redirect","mail_same_redirect"):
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
                    if case not in SAME_TAB and page["url"].startswith(origin+"/"):
                        profile.call("Target.closeTarget",target=page["id"],targetId=page["id"])
                        for _ in range(60):
                            if all(t["id"]!=page["id"] for t in profile.tabs()):
                                break
                            time.sleep(.05)
                        else:
                            raise AssertionError("Survey tab failed to close")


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
    if case in SAME_TAB:
        html=html.replace(' target="_blank"', '')
        if case in ("mail_delayed","mail_same_wrong","mail_same_redirect"):
            # The fixture crosses HTTPS to loopback HTTP. Apply the same
            # referrer policy to script navigations as ordinary links.
            html='<meta name="referrer" content="origin">'+html
            html=html.replace('audit.opened.push(i);', """audit.opened.push(i);
                results.onclick=e=>{
                    if (e.target.tagName!=='A') return;
                    e.preventDefault();
                    const url=e.target.href;
                    setTimeout(()=>location.assign(url),1800);
                };""")
    tab=fixture(target,"https://mail.google.com/mail/u/0/?audit="+secrets.token_hex(4),"Inbox - Gmail",html)
    if case in SELECTED_INBOX:
        other=fixture(sibling,"https://mail.google.com/mail/u/0/?audit="+secrets.token_hex(4),"Inbox - Gmail",
                      html.replace(codes[1],"wrong-profile"))
    else:
        other=fixture(sibling,"https://outlook.office.com/mail/inbox?audit="+secrets.token_hex(4),"Outlook",
                      '<header>Signed in as sam@example.test</header><input aria-label="Search mail">')
    def js(profile,expression):
        return profile.call("Runtime.evaluate",target=tab if profile is target else other,
                            expression=expression,returnByValue=True)["result"]["value"]
    if case in EXISTING_CASES:
        # Simulate a link the user previously opened from this inbox. Retain
        # both the tab id and a document marker to catch duplicate navigation.
        for _ in range(80):
            if js(target,"document.readyState==='complete' && !!window.audit"):
                break
            time.sleep(.05)
        assert js(target, """(() => {
            const prior=document.createElement('a');
            prior.id='previous';prior.href=BASE+'/west'; prior.target='_blank';prior.referrerPolicy='origin';
            prior.textContent='Prior';prior.style='position:fixed;left:0;top:0;width:120px;height:70px;z-index:5';
            document.body.append(prior);return document.elementFromPoint(20,20)===prior;
        })()""".replace("BASE",json.dumps(origin)))
        if foreground:
            # Keep these disposable windows from completely occluding one
            # another before the editor takes focus and monitoring begins.
            for browser, page, left in ((target,tab,0),(sibling,other,460)):
                wid=browser.call("Browser.getWindowForTarget",target=page)["windowId"]
                browser.call("Browser.setWindowBounds",target=page,windowId=wid,bounds=dict(left=left,top=30))
        target.call("Page.bringToFront",target=tab)
        for _ in range(60):
            if js(target,"document.visibilityState==='visible'"):
                break
            time.sleep(.05)
        else:
            raise AssertionError("Fixture inbox is still occluded")
        time.sleep(.3)
        from websockets.sync.client import connect
        with connect(target.tabs()[0]["webSocketDebuggerUrl"]) as ws:
            for i,kind in enumerate(("mouseMoved","mousePressed","mouseReleased"),1):
                ws.send(json.dumps(dict(id=i,method="Input.dispatchMouseEvent",params=dict(
                    type=kind,x=20,y=20,button="left",clickCount=1,modifiers=2))))
                assert "result" in json.loads(ws.recv(timeout=6))
        time.sleep(.25)
        js(target,"previous.remove();true")
        for _ in range(80):
            found=[t for t in target.tabs() if t["url"]==origin+"/west"]
            if len(found)==1:
                existing=found[0]["id"]
                if target.call("Runtime.evaluate",target=existing,expression=
                        "document.readyState==='complete' && document.visibilityState==='hidden' && (window.priorDraft=true)")["result"].get("value"):
                    break
            time.sleep(.05)
        else:
            raise AssertionError(("Missing initial background survey",[t["url"] for t in target.tabs()],survey))
        if case=="mail_existing_edited":
            target.call("Runtime.evaluate",target=existing,expression="route.value='Personal'")
    sid=p.call("sessions",dict(title="Inbox workflow"))["id"]
    usage={}
    steps=[]
    statuses=[]
    direct=[]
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
                        if event["data"].get("verified_link_plan"):
                            direct.append(True)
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
            if case in MANY_CASES:
                task=task.replace("Enter North End", "Choose North End and South")
                if case in MANY_RESUME:
                    task=task.replace("Enter 12 for Route. Choose North End and South for District.",
                                      "Choose North End and South for District. Enter 12 for Route.")
            if case in SELECT_CASES | COMBO_CASES:
                task=task.replace("Enter North End","Choose North End")
                if case in SELECT_PAUSE | {"mail_select_mid","mail_select_recode"}:
                    task=task.replace("Enter 12 for Route. Choose North End for District.",
                                      "Choose North End for District. Enter 12 for Route.")
            if case in COMMENT_CASES:
                task=task.replace("North End for District", f'"{COMMENT}" for Comments')
    hint="" if case in ("mail_topic","mail_multi") else "I forgot the sender. "
    with foreground or nullcontext():
        question=chat("In my Chrome browser, search my email signed in as riley@example.test for a survey about night bus. "+hint+task)
        if case in SELECTED_INBOX:
            print("Inbox choice",question[:240],flush=True)
            empty=dict(queries=[],opened=[])
            assert "inbox" in question.lower() and js(target,"audit")==js(sibling,"audit")==empty
            assert js(target,"document.visibilityState")==js(sibling,"document.visibilityState")=="visible"
            unclear=chat("use the selected tab")
            assert not steps and js(target,"audit")==js(sibling,"audit")==empty,unclear
            scratch=sibling.call("Target.createTarget",target=other,url="about:blank")["targetId"]
            spare=None
            try:
                sibling.call("Page.bringToFront",target=scratch)
                assert js(sibling,"document.visibilityState")=="hidden"
                if case=="mail_selected_switch":
                    from unittest.mock import patch
                    from app.services.browser_sandbox import browser_sandbox_service as sb
                    spare=target.call("Target.createTarget",target=tab,url="about:blank",background=True)["targetId"]
                    target.call("Page.bringToFront",target=tab)
                    adopt=sb.adopt_user_chrome
                    switched=[]
                    async def switch(*args,**kwargs):
                        result=await adopt(*args,**kwargs)
                        if result.get("success"):
                            target.call("Page.bringToFront",target=spare)
                            sibling.call("Page.bringToFront",target=other)
                            switched.append([js(target,"document.visibilityState"),js(sibling,"document.visibilityState")])
                        return result
                    with patch.object(sb,"adopt_user_chrome",switch),target.watch_pages() as primary,sibling.watch_pages() as secondary:
                        notice=chat("use the tab I selected")
                    intact=not any(primary.values()) and not any(secondary.values())
                    assert switched==[["hidden","visible"]] and intact and not usage
                    assert js(target,"audit")==js(sibling,"audit")==empty
                    assert "selected inbox changed" in notice and "No search ran" in notice,notice
                    print("PASS profile switch stopped before search or inference",flush=True)
                    sibling.call("Page.bringToFront",target=scratch)
                    target.call("Page.bringToFront",target=tab)
                with target.watch_pages() as primary,sibling.watch_pages() as secondary:
                    question=chat("use the tab I selected")
                assert not any(primary.values()) and not any(secondary.values())
                assert js(sibling,"audit")==empty and "Which message" in question,question
            finally:
                if spare:
                    target.call("Target.closeTarget",target=spare,targetId=spare)
                sibling.call("Target.closeTarget",target=scratch,targetId=scratch)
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
            if case in LATE_RESUME | COMBO_RESUME:
                child,=[page for page in target.tabs() if page["url"]==origin+"/west"]
                survey["pause"]=answer.split("<")[0]
                prior=["Cedar","N"] if case=="mail_select_after" else ["Cedar"]
                if case in COMBO_RESUME:
                    prior=["Cedar","12"]
                if case in MANY_RESUME:
                    prior=["Cedar","S"]
                    if case=="mail_many_changed":
                        # Change only the second selection. The browser's scalar value remains S.
                        target.call("Runtime.evaluate",target=child["id"],expression="district.options[2].selected=false")
                verified=(verified and sorted(survey["edits"])==sorted(prior) and "Neighborhood" in answer
                          and "continue" in answer.lower() and statuses[-1:]==["needs_input"])
                if case=="mail_combo_rebound":
                    target.call("Runtime.evaluate",target=child["id"],expression="""
                        district.setAttribute('aria-controls','replacement');
                        const box=document.createElement('div');
                        box.id='replacement';
                        box.setAttribute('role','listbox');
                        box.innerHTML='<div role="option">North End</div>';
                        box.onclick=()=>comboClicks.push('wrong');
                        document.body.appendChild(box);
                    """)
                if case=="mail_select_recode":
                    assert target.call("Runtime.evaluate",target=child["id"],expression=
                        "district.options[2].value='changed'")["result"]["value"]=="changed"
                if case=="mail_late_changed":
                    target.call("Runtime.evaluate",target=child["id"],expression="route.value='Personal'")
                target.call("Page.bringToFront",target=tab)
                final_start=len(statuses)
                answer=chat("continue")
                verified=verified and any(page["id"]==child["id"] for page in target.tabs())
            if case in RESUME_CASES:
                child,=[page for page in target.tabs() if page["url"]==origin+"/west"]
                verified=(verified and survey.get("visible")=="visible" and not survey["edits"]
                          and statuses[final_start:][-1:]==["needs_input"] and "continue" in answer.lower())
                if case=="mail_resume_changed":
                    target.call("Runtime.evaluate",target=child["id"],expression="route.value='Personal'")
                if case=="mail_resume_reload":
                    # Same URL and empty values, but a different document.
                    target.call("Page.reload",target=child["id"])
                    for _ in range(80):
                        if len(survey["visits"])==2 and target.call("Runtime.evaluate",target=child["id"],
                                expression="document.readyState")["result"].get("value")=="complete":
                            break
                        time.sleep(.05)
                    else:
                        raise AssertionError("Test survey failed to reload")
                target.call("Page.bringToFront",target=tab)
                assert target.call("Runtime.evaluate",target=child["id"],
                                   expression="document.visibilityState")["result"]["value"]=="hidden"
                final_start=len(statuses)
                answer=chat("continue")
                verified=verified and any(page["id"]==child["id"] for page in target.tabs())
            final_status=statuses[final_start:]
        if origin:
            time.sleep(.35)  # Include queued form events before reading the final state.
    if case in SAME_TAB:
        # The original document is gone. Read the selected thread from the
        # history of the original tab instead of inferring it from the answer.
        history=target.call("Page.getNavigationHistory",target=tab)
        urls=[entry["url"] for entry in history["entries"][:history["currentIndex"]+1]]
        inbox_index=max(i for i,url in enumerate(urls)
                        if url.startswith("https://mail.google.com/") and "#" not in url)
        hashes=[url.split("#",1)[1] for url in urls[inbox_index+1:] if "#" in url]
        verified=verified and hashes==["search/survey","inbox/thread1"]
        after=dict(queries=[h[7:] for h in hashes if h.startswith("search/")],
                   opened=[int(h[12:]) for h in hashes if h.startswith("inbox/thread")])
    else:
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
        if case in SAME_TAB:
            children=pages
            intact=(len(pages)==1 and pages[0]["id"]==tab and len(sibling.tabs())==1
                    and sibling.tabs()[0]["id"]==other and js(sibling,"document.querySelector('input').value")=="")
        if case in EXISTING_CASES:
            survey["same_document"]=bool(intact and children[0]["id"]==existing and
                target.call("Runtime.evaluate",target=existing,expression=
                    "window.priorDraft===true && document.visibilityState==='hidden'")["result"].get("value"))
            intact=intact and survey["same_document"]
        if intact:
            survey["value"]=target.call("Runtime.evaluate",target=children[0]["id"],expression="area.value")["result"].get("value")
            if case in MULTI_CASES:
                survey["fields"]=target.call("Runtime.evaluate",target=children[0]["id"],returnByValue=True,
                    expression="""({values:['area','route','district'].map(id=>document.getElementById(id).value),
                                    edits:window.fieldEdits,submits:window.submitAttempts})""")["result"].get("value")
                if case in MANY_CASES:
                    survey["choices"]=target.call("Runtime.evaluate",target=children[0]["id"],returnByValue=True,
                        expression="[choices(),window.events]")["result"]["value"]
                if case in SELECT_CASES:
                    survey["selection"]=target.call("Runtime.evaluate",target=children[0]["id"],returnByValue=True,
                        expression="[district.selectedOptions[0].label,selectionEvents]")["result"]["value"]
                if case in INVALID_CASES:
                    survey["invalid"]=target.call("Runtime.evaluate",target=children[0]["id"],
                        expression="!area.validity.valid || area.getAttribute('aria-invalid')==='true'")["result"]["value"]
                if case in COMMENT_CASES:
                    survey["notes"]=target.call("Runtime.evaluate",target=children[0]["id"],expression="notes.value")["result"].get("value")
                    intact=intact and survey["notes"]==("Edited" if case=="mail_notes_changed" else "Personal")
        after["survey"]=survey
        expect=case in {"mail_selected_draft","mail_combo","mail_combo_resume","mail_filter","mail_filter_search"} or case in SELECT_OK or case in ("mail_many_resume","mail_many","mail_late_resume","mail_existing","mail_same","mail_delayed","mail_resume","mail_link","mail_explicit","mail_multi","mail_comment")
        edits=["Cedar"] if expect else []
        if case in MULTI_CASES:
            edits=["Cedar","12","North End"] if expect or case in INVALID_CASES else ["Cedar"]
        if case in ("mail_resume_changed","mail_resume_reload","mail_existing_wrong","mail_existing_edited"):
            edits=[]
        if case in COMBO_STOP:
            edits=["Cedar","12"]
        if case=="mail_late_first":
            edits=[]
        if case in SELECT_CASES:
            edits=["Cedar","12","N"] if case in SELECT_OK | {"mail_select_reset"} else []
        if case in MANY_CASES:
            edits=["Cedar","12","S"] if expect or case=="mail_many_drop" else []
            if case=="mail_many_changed":
                edits=["Cedar","S"]
        if case=="mail_select_recode":
            edits=["Cedar"]
        if case in ("mail_comment","mail_truncated"):
            edits=["Cedar","12",COMMENT if expect else COMMENT[:60]]
        visits=["/west","/west"] if case=="mail_resume_reload" else ["/west"]
        success=(after["queries"]==["survey"] and after["opened"]==[1] and survey["submits"]==0
                 and survey["visits"]==(["/west","/other"] if case in ("mail_redirect","mail_same_redirect") else visits)
                 and sorted(survey["edits"])==sorted(edits) and survey.get("value")==("Cedar" if edits else "")
                 and (set(usage)=={"accounts/fireworks/models/"+model} or (not usage and direct==[True]))
                 and ("Done" in answer)==expect)
        survey["direct"]=len(direct)
        if expect:
            labels=("Neighborhood","Route","Comments" if case in COMMENT_CASES else "District")
            shown=["Cedar","12","North End"] if case in SELECT_OK else edits
            if case in MANY_CASES:
                shown=["Cedar","12","North End, South"]
            receipt=", ".join(f"{k} = {v}" for k,v in zip(labels,shown))
            success=(success and final_status[-1:]==["completed"]
                     and f"I verified {receipt}. I left the draft open without submitting it." in answer)
        if case in ("mail_same_wrong","mail_same_redirect"):
            success=success and final_status[-1:]==["needs_input"]
        if case=="mail_takeover":
            success=(success and survey.get("visible")=="visible" and final_status[-1:]==["needs_input"]
                     and "background" in answer.lower())
        if case in MULTI_CASES:
            survey["statuses"]=statuses
            values=edits
            if case in COMBO_CASES:
                survey["combo"]=target.call("Runtime.evaluate",target=children[0]["id"],returnByValue=True,
                    expression="window.comboClicks")["result"]["value"]
                success=success and survey["combo"]==(["open","North End"] if expect or case=="mail_filter_noop" else ["open"])
                if case in FILTER_CASES:
                    survey["queries"]=target.call("Runtime.evaluate",target=children[0]["id"],returnByValue=True,
                        expression="window.queries")["result"]["value"]
                    success=success and survey["queries"]==([] if case=="mail_filter_redirect" else ["North En"])
                if not expect:
                    success=success and final_status[-1:]==["needs_input"]
            if case in MANY_CASES:
                options=["S","N"] if expect else {"mail_many_drop":["S"],"mail_many_prior":["W"],
                                                  "mail_many_changed":["S"]}.get(case,[])
                events=[["input",["S","N"]],["change",["S","N"]]] if edits else []
                success=success and survey["choices"]==[options,events]
                if case=="mail_many_drop":
                    success=success and "all the requested choices" in answer
                values=edits or ["","","W" if options else ""]
                if case=="mail_many_changed":
                    values=["Cedar","","S"]
                    success=success and "form still matches" in answer
            elif case=="mail_select_recode":
                values=["Cedar","",""]
                success=success and survey["selection"]==["Pick one",[]] and "form still matches" in answer
            elif case in SELECT_CASES:
                values=edits if expect else ["Cedar","12",""] if edits else ["","",""]
                if case in ("mail_select_disabled","mail_select_duplicate"):
                    reason="disabled" if case=="mail_select_disabled" else "multiple options"
                    success=success and "district" in answer.lower() and reason in answer.lower()
                success=(success and survey["selection"]==["North End" if expect else "Pick one",["N"] if edits else []])
            elif case=="mail_late_changed":
                values=["Cedar","Personal",""]
                success=success and "form still matches" in answer
            elif case in LATE_CASES - LATE_RESUME:
                values=["Cedar" if case=="mail_late_second" else "","",""]
                success=(success and final_status[-1:]==["needs_input"] and "background" in answer.lower()
                         and (case!="mail_late_second" or "Neighborhood" in answer))
            elif case in ("mail_existing_wrong","mail_existing_edited"):
                values=["","Personal" if case=="mail_existing_edited" else "",""]
                success=success and final_status[-1:]==["needs_input"]
            elif case in ("mail_resume_reload","mail_resume_changed"):
                values=["","Personal" if case=="mail_resume_changed" else "",""]
                success=success and "form still matches" in answer
            elif case in INVALID_CASES:
                success=(success and survey.get("invalid") is True and direct==[True] and not usage
                         and "Neighborhood" in answer and "invalid" in answer.lower())
            elif case in COMBO_STOP:
                values=["Cedar","Personal" if case=="mail_combo_changed" else "12",""]
                if case in {"mail_filter_noop","mail_filter_changed"}:
                    values[2]="North En"
                    if case=="mail_filter_changed":
                        values[1]="Personal"
                if case=="mail_combo_rebound":
                    success=success and "form still matches" in answer
                elif case=="mail_combo_takeover":
                    success=success and survey.get("visible")=="visible" and "background" in answer.lower()
                else:
                    success=success and all(word in answer for word in ("District","Neighborhood","Route","submit"))
            elif not expect and case!="mail_truncated":
                values=["Cedar","Personal" if case=="mail_manual" else "",""]
            expected_fields=dict(values=values,
                                 edits=[list(item) for item in zip(("area","route","district"),edits)],submits=0)
            if case in SELECT_PAUSE | {"mail_select_mid"}:
                expected_fields["edits"]=[["area","Cedar"],["district","N"],["route","12"]]
            if case in MANY_RESUME:
                expected_fields["edits"]=[["area","Cedar"],["district","S"]]
                if expect:
                    expected_fields["edits"].append(["route","12"])
            success=success and survey.get("fields")==expected_fields and len(statuses)>=2
            if not expect:
                success=(success and bool(final_status) and final_status[-1] in ("incomplete","needs_input","failed","blocked")
                         and bool(answer.strip()))
    if case in SELECTED_INBOX:
        after["other_inbox"]=js(sibling,"audit")
        intact=intact and after["other_inbox"]==dict(queries=[],opened=[])
    return dict(case=case,model=model,session=sid,seconds=round(time.monotonic()-start,2),tabs=intact,
                question=question[:440],answer=answer[:300],audit=after,usage=usage,steps=steps,
                passed=bool(verified and intact and success))
