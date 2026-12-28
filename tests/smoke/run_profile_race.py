"""Use the real jobs.js and isolated Chrome with a delayed fake profile API."""
import asyncio
import os
import socket
import sys
import tempfile
from pathlib import Path

tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
os.environ.update(XOD_DATA_DIR=tmp.name, XOD_NO_UPDATE_CHECK="1", XOD_SPEECH="off",
                  PYTHON_KEYRING_BACKEND="keyring.backends.null.Keyring")
root = Path(__file__).resolve().parents[2]
sys.path.insert(0,str(root))
from app import paths
paths.DEV_ENV_PATH = Path(tmp.name)/"no.env"
from app.services.browser_sandbox import BrowserSandboxService


async def run():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1",0))
        port = sock.getsockname()[1]
    sb = BrowserSandboxService(port=port,data_dir=tmp.name+"/chrome",session_id="profile-race")
    try:
        await sb.ensure_browser_running()
        await sb.manage_tabs("new",url="about:blank")
        state = await sb.evaluate_js("location.href")
        assert state.get("result") == "about:blank", state
        js = (root/"app/static/js/jobs.js").read_text(encoding="utf8")
        result = await sb.evaluate_js("""(async () => {
            let pending=[], applications=[], writes=0;
            window.fetch=async (url,params={})=>{
                if(url==='/api/jobs/apply'){
                    applications.push(JSON.parse(params.body).ids);
                    return {json:async()=>({ok:true,tasks:[]})};
                }
                if(url!=='/api/jobs/profile') throw Error('unexpected endpoint');
                if(params.method==='POST'){
                    writes++;
                    await new Promise(resolve=>pending.push(resolve));
                }
                return {json:async()=>({profile:{},status:{ready:true}})};
            };
        """ + js + """
            const tick=()=>new Promise(r=>setTimeout(r,15));
            async function open(id){
                XodJobs.onProfileNeeded({ids:[id],missing:[]});
                await tick();
                return document.querySelector('.jp');
            }
            const first=await open('A');
            first.requestSubmit();
            const second=await open('B');
            pending.shift()();
            await tick();
            if(!second.isConnected||applications.length) throw Error('stale save acted');
            second.requestSubmit();
            second.querySelector('[data-x]').click();
            pending.shift()();
            await tick();
            if(applications.length) throw Error('cancelled save acted');
            const third=await open('C');
            third.requestSubmit(); third.requestSubmit();
            pending.shift()();
            await tick();
            return [writes,applications,pending.length];
        })().then(value=>window.receipt=value).catch(e=>window.receipt=String(e))""")
        async with asyncio.timeout(8):
            while not result.get("result"):
                await asyncio.sleep(.1)
                result = await sb.evaluate_js("window.receipt")
        assert result.get("result")==[3,[["C"]],0], str(result)[:300]
        print("PASS stale save, cancel during save and double submit in isolated Chrome")
    finally:
        await asyncio.to_thread(sb.close)


asyncio.run(run())
