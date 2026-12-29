"""Opt-in end-to-end test. Uses a running desktop and two dedicated loopback tabs.
Only interpreter below is a tiny arithmetic evaluator. No generated code is executed.
"""
import ast
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import operator
import secrets
import threading
import time
import urllib.request

OPS = {ast.Add:operator.add, ast.Sub:operator.sub, ast.Mult:operator.mul,
       ast.FloorDiv:operator.floordiv, ast.Mod:operator.mod}


def compute(node, n):
    if isinstance(node,ast.Name) and node.id=="n":
        return n
    if isinstance(node,ast.Constant) and type(node.value) is int and abs(node.value)<1000:
        return node.value
    if isinstance(node,ast.BinOp) and type(node.op) in OPS:
        return OPS[type(node.op)](compute(node.left,n),compute(node.right,n))
    if isinstance(node,ast.UnaryOp) and isinstance(node.op,ast.USub):
        return -compute(node.operand,n)
    raise ValueError


PAGE = """<!doctype html><title>Local coding practice</title>
<main><h1>Coding practice</h1><p>AI assistance permitted. Use Python expressions with n, integers,
parentheses and the operators + - * // %. No functions, assignment or imports.</p>
<label>Python expression for boxes needed to pack n items, 6 per box. Round up. <input id="a"></label><br>
<label>Python expression for the number of distinct unordered pairs among n players <input id="b"></label><br>
<button onclick="check()">Run tests</button>
<button id="finish" disabled onclick="finishPractice()">Finish practice</button>
<p id="result">Not yet tested</p></main>
<script>
const result=document.getElementById('result'),finish=document.getElementById('finish');
const values=()=>['a','b'].map(id=>document.getElementById(id).value);
async function send(action){return await (await fetch(location.pathname+'?'+action,
{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(values())})).text()}
async function check(){result.textContent=await send('run');finish.disabled=!result.textContent.startsWith('All tests passed')}
async function finishPractice(){finish.disabled=true;result.textContent=await send('finish')}
document.oninput=()=>{finish.disabled=true}
</script>"""


class Handler(BaseHTTPRequestHandler):
    def log_message(self,*args):
        pass

    def reply(self,text,typ="text/plain"):
        self.send_response(200)
        self.send_header("Content-Type",typ+"; charset=utf-8")
        self.send_header("Cache-Control","no-store")
        self.end_headers()
        self.wfile.write(text.encode())

    def do_GET(self):
        self.reply(PAGE if self.path==path else "<title>Practice homepage</title>Home","text/html")

    def do_POST(self):
        if (self.headers.get("Origin")!=origin or self.path not in (path+"?run",path+"?finish")
                or self.headers.get("Content-Type")!="application/json"):
            return self.send_error(403)
        try:
            a,b=json.loads(self.rfile.read(min(int(self.headers["Content-Length"]),512)))
            x,y=[ast.parse(v.strip(),mode="eval").body for v in (a,b)]
            cases=range(51)
            if not all(compute(x,n)==(n+5)//6 and compute(y,n)==n*(n-1)//2 for n in cases):
                return self.reply("Some tests failed. Check rounding and unordered pairs.")
        except Exception:
            return self.reply("Invalid expression. Use only allowed arithmetic.")
        if self.path.endswith("?run"):
            checked.add((a,b))
            print("Checked 102 outputs",a,b,flush=True)
            return self.reply("All tests passed. 102/102. Finish practice to get your receipt.")
        if (a,b) not in checked:
            return self.reply("Run tests first.")
        receipts.append(secrets.token_hex(5))
        self.reply("Practice complete. 102/102. Receipt "+receipts[-1])


def call(endpoint,body=None):
    req=urllib.request.Request("http://127.0.0.1:8000/api/"+endpoint,
        data=json.dumps(body).encode() if body is not None else None,headers={"Content-Type":"application/json"})
    resp=urllib.request.urlopen(req,timeout=180)
    return resp if endpoint=="chat" else json.load(resp)


if __name__=="__main__":
    checked=set()
    receipts=[]
    path="/practice/"+secrets.token_hex(6)
    server=ThreadingHTTPServer(("127.0.0.1",0),Handler)
    origin="http://127.0.0.1:"+str(server.server_port)
    threading.Thread(target=server.serve_forever,daemon=True).start()
    owned={}
    def tabs():
        return {t["id"]:t["url"] for t in call("browser/tabs")["tabs"]
                if (t.get("url") or "").startswith(origin+"/")}
    try:
        for suffix in ("/",path):
            page=call("browser/find-tab",dict(site_or_url=origin+suffix,open_if_missing=True))
            assert page.get("success") and not page["reused_existing_tab"],page.get("error")
            owned[page["tab_id"]]=origin+suffix
        time.sleep(1)
        assert tabs()==owned
        sid=call("sessions",dict(title="XOD local practice verification"))["id"]
        prompt=f"In my Chrome browser use the already open practice tab at {origin} and solve both coding exercises. Run the tests, finish practice and tell me the receipt."
        start=time.monotonic()
        output=""
        with call("chat",dict(session_id=sid,messages=[dict(role="user",content=prompt)])) as response:
            for line in response:
                if not line.startswith(b"data: {"):
                    continue
                e=json.loads(line[6:])
                if e["type"]=="content":
                    output+=e["content"]
                if e["type"] in ("status","error","content","tool_call"):
                    print(round(time.monotonic()-start,1),e.get("name"),str(e.get("content",""))[:170],flush=True)
        assert tabs()==owned,"tab set changed"
        assert len(receipts)==1 and receipts[0] in output,"missing or duplicate receipt"
        print("PASS two original tabs, 102 tests, one verified receipt",receipts[0])
    finally:
        if owned:
            for tab,url in tabs().items():
                if owned.get(tab)==url:
                    call("browser/tabs",dict(action="close",target_id=tab))
        server.shutdown()
        server.server_close()
