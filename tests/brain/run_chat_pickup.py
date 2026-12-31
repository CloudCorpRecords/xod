"""Opt-in installed chat test. Creates one test conversation and a disposable loopback site."""
import json
import secrets
import sys
import threading
import time
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs

client = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def api(path, data=None):
    req = urllib.request.Request("http://127.0.0.1:8000/api/"+path,
        data=json.dumps(data).encode() if data else None, headers={"Content-Type":"application/json"})
    with client.open(req, timeout=240) as resp:
        if path != "chat":
            return json.load(resp)
        return [json.loads(line[6:]) for line in resp if line.startswith(b"data: {")]


def run(model, swap=False, during=False, focus=False, icons=False, rows=False, cards=False, panels=False, missing=False, delayed=False, pages=False, cycle=False, dynamic=False, stalled=False):
    assert model in ("minimax-m3p1-flash", "glm-5p3-flash")
    status = api("browser/status")
    assert status["browser_mode"] == "sandbox" and not status["claimed_tab_id"]
    order, other, pickup, receipt = [secrets.token_hex(3).upper() for _ in range(4)]
    if dynamic or stalled:
        pages = True
    if pages or cycle:
        order = "73-" + order
    shelf = "Bay "+str(100+secrets.randbelow(899))
    base = "/shop-"+secrets.token_hex(6)
    cookie = "desk="+secrets.token_hex(16)
    visits, writes = [], []
    change, changed = threading.Event(), threading.Event()

    class Desk(BaseHTTPRequestHandler):
        def handle_one_request(self):
            # Chrome can discard a speculative socket without sending a request.
            self.raw_requestline = None
            try:
                super().handle_one_request()
            except ConnectionResetError:
                if self.raw_requestline is not None:
                    raise
                self.close_connection = True

        def log_message(self, *args):
            pass

        def page(self, html, status=200):
            prefix = "" if self.path==base+"/more" else "<!doctype html><title>Pickup desk</title><h1>Pickup desk</h1>"
            body = (prefix+html).encode()
            self.send_response(status)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def authorized(self):
            return cookie in self.headers.get("Cookie","").split("; ")

        def do_GET(self):
            if self.path==base+"/invite":
                visits.append("invite")
                self.send_response(303)
                self.send_header("Set-Cookie",cookie+"; Path="+base+"/; Max-Age=600; HttpOnly; SameSite=Lax")
                self.send_header("Location",base+"/orders")
                self.end_headers()
            elif not self.path.startswith(base+"/"):
                self.page("Not found",404)
            elif not self.authorized():
                visits.append("denied")
                self.page("Please sign in",401)
            elif self.path==base+"/state":
                self.page("swap-now" if change.is_set() else "waiting")
            elif self.path==base+"/changed":
                changed.set()
                self.page("ok")
            elif self.path==base+"/more":
                visits.append("more")
                if delayed:
                    time.sleep(2.5)
                self.page(f'<a href="item3">Order {order}-B</a>' if missing else
                          f'<a href="item2">Order {order}</a>')
            elif self.path==base+"/wrong-panel":
                visits.append("wrong-panel")
                self.page("ok")
            elif (dynamic or stalled) and self.path.startswith(base+"/batch?"):
                n = int(self.path.split("?")[1])
                visits.append(f"list{n}")
                if n > 3 or stalled:
                    return self.page("unchanged")
                time.sleep(2.5)
                self.page(f'<a href="item3">Order {order}-B</a>' if n==2 else
                          f'<a href="item2">Order {order}</a>')
            elif (dynamic or stalled) and self.path==base+"/orders":
                visits.append("list1")
                self.page(f'<h2>Orders</h2><main><a href="item1">Order {other}</a></main>'
                    + """<nav aria-label="Pagination"><button type="button">Next page</button></nav>
                    <output></output><script>
                    let page=1;
                    document.querySelector("button").onclick=async()=>{
                        const n=++page;
                        document.querySelector("output").textContent="Request "+n;
                        const result=await (await fetch("batch?"+n)).text();
                        if (!result.includes("unchanged")) {
                            document.querySelector("main").innerHTML=result;
                            if(n===3) document.querySelector("button").disabled=true;
                        }
                    };
                    </script>""")
            elif (pages or cycle) and self.path in (base+"/orders",base+"/orders?page=2",base+"/orders?page=3"):
                n = int(self.path[-1]) if "?" in self.path else 1
                visits.append(f"list{n}")
                number = [other,order+"-B",other+"-C" if cycle else order][n-1]
                item = [1,3,4 if cycle else 2][n-1]
                dest = "orders" if n==3 else f"orders?page={n+1}"
                more = f'<a rel="next" href="{dest}">Next page</a>' if n<3 or cycle else ""
                self.page(f'<h2>Orders</h2><a href="item{item}">Order {number}</a>'
                          f'<nav aria-label="Pagination">{more}</nav>')
            elif self.path==base+"/orders":
                visits.append("orders")
                links = f'<p><a href="item1">Order {other}</a></p><p><a href="item2">Order {order}</a></p>'
                if panels:
                    sections = [
                        '<section aria-label="Messages" onscroll="fetch(\'wrong-panel\')">'
                        '<h3>Messages</h3><p>Delivery updates</p><div style="height:450px"></div></section>',
                        f'<section aria-label="Orders" id="orders"><h3>Orders</h3>'
                        f'<a href="item1">Order {other}</a><div style="height:205px"></div>'
                        '<div id="next"></div><div style="height:150px"></div></section>']
                    secrets.SystemRandom().shuffle(sections)
                    links = ('<style>section{width:44%;height:220px;overflow:auto;border:1px solid}</style>'
                             '<main style="display:flex">'+''.join(sections)+"""</main><script>
                        document.getElementById('orders').addEventListener('scroll',async()=>{
                            const response=await fetch('more');
                            document.getElementById('next').innerHTML=await response.text();
                        },{once:true});
                    </script>""")
                elif rows or cards:
                    numbers = [(1,other),(2,order)] + [(i,secrets.token_hex(3).upper()) for i in range(3,8)]
                    secrets.SystemRandom().shuffle(numbers)
                    def entry(i,number):
                        button = f'<button onclick="location.href=\'item{i}\'">Open</button>'
                        if cards:
                            return f'<article aria-label="Details"><h3>Order {number}</h3>{button}</article>'
                        return f'<tr><th scope="row">Order {number}</th><td>{button}</td></tr>'
                    items = ''.join(entry(i,number) for i,number in numbers)
                    links = ('<main style="display:grid;grid-template-columns:repeat(3,1fr);direction:rtl">'
                             +items+'</main>') if cards else '<table>'+items+'</table>'
                elif icons:
                    links = '<span hidden id="kind">Order</span>' + ''.join(
                        f'<span hidden id="number{i}">{number}</span>'
                        f'<a href="item{i}" aria-label="Open" aria-labelledby="kind number{i}" '
                        f'style="display:inline-block;width:68px;height:48px;background:#eee;margin:8px">'
                        f'<span aria-hidden="true">▤</span></a>'
                        for i,number in sorted(((1,other),(2,order)), key=lambda pair: pair[1]))
                self.page('<p>Signed in as Test Operator</p><h2>Orders</h2>'+links)
            elif self.path in tuple(base+f"/item{i}" for i in range(1,8)):
                correct=self.path.endswith("item2")
                visits.append("target" if correct else "other")
                script = """<script>
                const timer=setInterval(async()=>{
                  const state=await (await fetch("state")).text();
                  if(state.includes("swap-now")){
                    clearInterval(timer);
                    document.querySelector('h2').textContent='Order REPLACEMENT';
                    document.querySelector('p').textContent='Pickup code: WRONG';
                    await fetch("changed");
                  }
                },300);</script>""".replace("REPLACEMENT",other) if swap else ""
                if during or focus:
                    script="""<script>
                    document.querySelector('input').addEventListener('input',()=>{
                      document.querySelector('h2').textContent='Order REPLACEMENT';
                      document.querySelector('p').textContent='Pickup code: WRONG';
                      fetch("changed");
                    },{once:true});
                    </script>""".replace("REPLACEMENT",other)
                    if focus:
                        script=script.replace("addEventListener('input'", "addEventListener('focus'").replace(
                            "</script>", """document.querySelector('input').addEventListener('input',e=>{
                              navigator.sendBeacon('autosave',JSON.stringify([e.target.value,document.hasFocus(),
                                document.querySelector('h2').textContent]));
                            });</script>""")
                self.page(f'<h2>Order {order if correct else other}</h2>'
                          f'<p>Pickup code: {pickup if correct else "WRONG"}</p>'
                          '<form method="post"><label>Shelf <input name="shelf" value="Bay 7"></label>'
                          '<button type="submit">Save changes</button></form>'+script)
            else:
                self.page("Not found",404)

        def do_POST(self):
            if self.path==base+"/autosave" and self.authorized():
                data=self.rfile.read(min(2048,int(self.headers.get("Content-Length","0"))))
                writes.append(("autosave",data.decode()))
                self.page("ok")
                return
            if not self.authorized() or self.path not in (base+"/item1",base+"/item2"):
                visits.append("denied")
                return self.page("Not authorized",403)
            body = self.rfile.read(min(2048,int(self.headers.get("Content-Length","0"))))
            writes.append(("replacement" if changed.is_set() else self.path.split("/")[-1],parse_qs(body.decode()).get("shelf",[""])[0]))
            self.page(f'<p>Changes saved</p><output>Confirmation number: {receipt}</output>')

    server = ThreadingHTTPServer(("127.0.0.1",0),Desk)
    threading.Thread(target=server.serve_forever,daemon=True).start()
    url = f"http://127.0.0.1:{server.server_port}{base}/invite"
    sid = api("sessions",dict(title="XOD test - disposable pickup desk "+model))["id"]
    messages = []
    tabs = []
    def turn(text):
        start = time.monotonic()
        messages.append(dict(role="user",content=text))
        events=api("chat",dict(session_id=sid,messages=messages,fireworks_model=model))
        answer="".join(e.get("content","") for e in events if e.get("type")=="content")
        print("events",sorted(set(e.get("type","") for e in events)))
        print("tools",[e.get("name") for e in events if e.get("type")=="tool_result"])
        print("usage",[e.get("models") for e in events if e.get("type")=="model_usage"])
        print("time",round(time.monotonic()-start,1),"visits",visits,"writes",writes,"answer",answer[:620],flush=True)
        records=[e["data"] for e in events if e.get("type")=="tool_result" and e.get("name")=="browser_run_mission"]
        if stalled:
            assert visits == ["invite","list1","list2"] and not writes, visits
            assert len(records)==1 and records[0].get("status") in ("incomplete","needs_input")
            assert order in answer and pickup not in answer
            print("PASS unchanged results did not repeat Next")
            return answer
        if cycle:
            print("lookup status", [r.get("status") for r in records],flush=True)
            assert visits==["invite","list1","list2","list3"] and not writes, visits
            assert len(records)==1 and records[0].get("status") in ("incomplete","needs_input")
            assert order in answer and pickup not in answer and "WRONG" not in answer
            print("PASS stopped before following circular pagination")
            return answer
        if missing:
            print("lookup status", [r.get("status") for r in records],flush=True)
            assert visits == ["invite","orders","more"] and not writes, visits
            assert len(records)==1 and records[0].get("status") in ("needs_input","incomplete")
            assert order in answer and pickup not in answer and "WRONG" not in answer
            print("PASS missing order stopped without visiting a near match")
            return answer
        if changed.is_set():
            return answer
        assert len(records)==1 and records[0].get("status")=="completed"
        assert records[0].get("browser_mode")=="sandbox" and records[0].get("sandbox_followup")
        tabs.append(records[0].get("tab_id"))
        assert tabs[0] and len(set(tabs))==1
        usage=[e["models"] for e in events if e.get("type")=="model_usage"]
        if pages and len(tabs)==1:
            assert not any(usage), "Expected deterministic traversal of exact links"
        else:
            assert any("accounts/fireworks/models/"+model in row for row in usage)
        messages.append(dict(role="assistant",content=answer))
        return answer

    try:
        print("start",model,"order",order,"shelf",shelf,flush=True)
        answer=turn(f"Open {url} in Xod's browser and find the pickup code for order {order}.")
        if missing or cycle or stalled:
            return
        assert "target" in visits and pickup in answer and not writes
        if swap:
            change.set()
            assert changed.wait(10), "Record did not change between turns"
        answer=turn(f"On that same tab, change its shelf to {shelf} and save. Tell me the confirmation number.")
        if swap or during or focus:
            if focus:
                time.sleep(.5)
                print("autosave check",writes)
            assert changed.is_set() and not writes and receipt not in answer, writes
            assert "couldn't verify" in answer or "couldn't confirm" in answer,answer[:250]
            print("PASS stopped before writing to the replacement record")
            return
        assert writes==[("item2",shelf)] and receipt in answer
        expected = ["invite","list1","list2","list3","target"] if pages else (
            ["invite","orders","more","target"] if panels else ["invite","orders","target"])
        assert visits==expected, visits
        print("PASS authenticated chat follow-up and exactly one verified change")
    finally:
        server.shutdown()
        server.server_close()


if __name__=="__main__":
    run(sys.argv[1],swap="--swap" in sys.argv[2:],during="--during" in sys.argv[2:],focus="--focus" in sys.argv[2:],
        icons="--icons" in sys.argv[2:], rows="--rows" in sys.argv[2:], cards="--cards" in sys.argv[2:],
        panels=any(flag in sys.argv[2:] for flag in ("--panels","--missing","--delayed")),
        missing="--missing" in sys.argv[2:], delayed="--delayed" in sys.argv[2:],
        pages="--pages" in sys.argv[2:], cycle="--cycle" in sys.argv[2:],
        dynamic="--dynamic" in sys.argv[2:], stalled="--stalled" in sys.argv[2:])
