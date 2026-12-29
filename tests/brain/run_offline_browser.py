"""Local-only smoke test. Requires a preloaded Ollama model and installed Chrome."""
import asyncio, os, socket, json, tempfile, sys, secrets, time
from pathlib import Path
import urllib.request
import websockets

tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
os.environ.update(XOD_DATA_DIR=tmp.name, XOD_NO_UPDATE_CHECK="1", XOD_SPEECH="off",
                  PYTHON_KEYRING_BACKEND="keyring.backends.null.Keyring")
sys.path.insert(0, os.getenv("TEST_BACKEND",str(Path(__file__).resolve().parents[2])))
from app.services.browser_sandbox import BrowserSandboxService

def local(path, data=None):
    base="http://127.0.0.1:"+str(int(os.getenv("TEST_OLLAMA_PORT","11434")))
    req=urllib.request.Request(base+"/api/"+path,
        data=json.dumps(data).encode() if data else None,headers={"Content-Type":"application/json"})
    with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(req,timeout=120) as response:
        return json.load(response)

async def main():
    model=os.environ["TEST_OLLAMA_MODEL"]
    assert any(m["name"]==model for m in local("tags")["models"]), "Preload the local model first"
    with socket.socket() as s:
        s.bind(("127.0.0.1",0))
        port=s.getsockname()[1]
    sb=BrowserSandboxService(port=port,data_dir=tmp.name,session_id="watch-"+secrets.token_hex(8))
    sb.headless=True
    try:
        await sb.ensure_browser_running()
        async with websockets.connect(await sb._get_active_tab_ws_url(),ping_interval=None) as ws:
            async def send(method,**kwargs):
                return await sb._send_cdp(ws,method,kwargs)
            await send("Page.navigate",url="about:blank")
            await asyncio.sleep(.5)
            await send("Network.enable")
            await send("Network.emulateNetworkConditions",offline=True,latency=0,downloadThroughput=0,uploadThroughput=0)
            await send("Network.setBlockedURLs",urls=["http://*","https://*"])
            async def js(expression):
                return (await send("Runtime.evaluate",expression=expression,returnByValue=True))["result"]["value"]
            assert await js("navigator.onLine") is False
            for target in ("Invoices","Orders","Returns"):
                labels=["Invoices","Orders","Returns"]
                secrets.SystemRandom().shuffle(labels)
                codes=[secrets.token_hex(4) for _ in labels]
                html="".join(f'<button onclick="document.querySelector(\'output\').textContent=\'{codes[i]}\'">{label}</button>' for i,label in enumerate(labels))+"<output></output>"
                await js("document.body.innerHTML="+json.dumps(html))
                seen=await js("Array.from(document.querySelectorAll('button'),b=>b.innerText)")
                assert seen==labels,seen
                prompt=f"Open {target}. Choose its button number. "+' '.join(f"{i+1}: {l}" for i,l in enumerate(seen))
                start=time.monotonic()
                answer=await asyncio.to_thread(local,"chat",dict(model=model,stream=False,think=False,
                    format={"type":"object","properties":{"button":{"type":"integer","enum":[1,2,3]}},"required":["button"]},
                    messages=[dict(role="user",content=prompt)],options=dict(num_gpu=0,num_ctx=2048,num_predict=48,temperature=0)))
                index=json.loads(answer["message"]["content"])["button"]-1
                assert type(index) is int and index in range(len(seen))
                await js(f"document.querySelectorAll('button')[{index} ].click();true")
                result=await js("document.querySelector('output').textContent")
                assert await js("navigator.onLine") is False
                ok=result==codes[labels.index(target)]
                print(json.dumps(dict(task=target,choices=seen,choice=seen[index],passed=ok,
                    model=model,seconds=round(time.monotonic()-start,2))),flush=True)
                assert ok
    finally:
        await asyncio.to_thread(sb.close)
if __name__=="__main__":
    asyncio.run(main())

