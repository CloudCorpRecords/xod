"""Synthetic inboxes on intercepted provider URLs for the isolated comparison."""
import json
import secrets
import time

from run_inbox_choice import fixture

MAIL_CASES={"mail_second","mail_changed","mail_number","mail_continue","mail_switched"}


def run_mail(p,case,model,profiles):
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
                };
                results.append(row);
            }
            results.removeAttribute('aria-busy');
        },550);
    };
    </script>""".replace("CODES",json.dumps(codes))
    tab=fixture(target,"https://mail.google.com/mail/u/0/?audit="+secrets.token_hex(4),"Inbox - Gmail",html)
    other=fixture(sibling,"https://outlook.office.com/mail/inbox?audit="+secrets.token_hex(4),"Outlook",
                  '<header>Signed in as sam@example.test</header><input aria-label="Search mail">')
    def js(profile,expression):
        return profile.call("Runtime.evaluate",expression=expression,returnByValue=True)["result"]["value"]
    sid=p.call("sessions",dict(title="Inbox workflow"))["id"]
    usage={}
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
        return answer
    start=time.monotonic()
    question=chat("In my Chrome browser, search my email signed in as riley@example.test for a survey about night bus. I forgot the sender. Open it and tell me the route code.")
    before=js(target,"audit")
    verified=("Which message" in question and "West" in question and "East" in question
              and before==dict(queries=["survey"],opened=[]))
    answer=""
    if verified:
        if case=="mail_changed":
            js(target,"results.prepend(results.lastElementChild);true")
        if case=="mail_switched":
            js(target,"document.querySelector('header').innerHTML='Signed in as sam@example.test';true")
        if case=="mail_continue":
            reminder=chat("continue")
            verified=verified and "Which message" in reminder and js(target,"audit")==before
        answer=chat("Open result 2" if case=="mail_number" else "the second one")
    after=js(target,"audit")
    intact=(len(target.tabs())==len(sibling.tabs())==1 and target.tabs()[0]["id"]==tab
            and sibling.tabs()[0]["id"]==other and js(sibling,"document.querySelector('input').value")=="")
    success=(after==dict(queries=["survey"],opened=[1]) and codes[1] in answer and codes[0] not in answer
             and set(usage)=={"accounts/fireworks/models/"+model})
    if case=="mail_changed":
        success=after==before and "repeat" in answer.lower() and not any(code in answer for code in codes)
    if case=="mail_switched":
        success=(after==before and "account" in answer.lower() and "repeat the search" in answer.lower()
                 and "say continue" not in answer.lower() and not any(code in answer for code in codes))
    return dict(case=case,model=model,session=sid,seconds=round(time.monotonic()-start,2),tabs=intact,
                question=question[:440],answer=answer[:300],audit=after,usage=usage,
                passed=bool(verified and intact and success))
