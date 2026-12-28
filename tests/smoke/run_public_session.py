"""Read the public sign-in demo, use its published test values and log out. No personal profile."""
import asyncio
import os
import socket
import sys
import tempfile
from pathlib import Path

root = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
os.environ.update(XOD_DATA_DIR=root.name, XOD_NO_UPDATE_CHECK="1", XOD_SPEECH="off",
                  PYTHON_KEYRING_BACKEND="keyring.backends.null.Keyring")
sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from app import paths
paths.DEV_ENV_PATH = Path(root.name)/"no.env"
from app.services.browser_sandbox import BrowserSandboxService
from app.services.browser_run import run_browser_steps

SITE = "https://the-internet.herokuapp.com"

def browser(name):
    with socket.socket() as s:
        s.bind(("127.0.0.1",0))
        return BrowserSandboxService(port=s.getsockname()[1],data_dir=str(Path(root.name)/name),session_id=name)


async def run():
    signed, guest = browser("signed"), browser("guest")
    async def check(sb, steps, path, retries=1):
        rec = await asyncio.wait_for(run_browser_steps(sb, steps,owner="session-test",max_recoveries=retries),60)
        print("page",rec.get("final_url"),"attempts",
              [[a.get("strategy") for a in step["attempts"]] for step in rec["steps"]],flush=True)
        assert rec["status"] == "completed", [(s["action"],s["status"],s.get("detail","")[:160]) for s in rec["steps"]]
        assert rec["final_url"] == SITE + path, rec["final_url"]
        return rec
    async def private(sb, active):
        target, text = ("/secure","Secure Area") if active else ("/login","Login Page")
        await check(sb,[dict(action="navigate",url=SITE+"/secure",expect={"url_contains":target}),
                        dict(action="assert",expect={"text_contains":text})], target)
    try:
        await check(signed,[dict(action="navigate",url=SITE+"/login"),
                            dict(action="assert",expect={"selector":"form#login"})],"/login")
        # Use only the public demo instructions on this exact page. Neither the
        # password nor the resulting session is sent to a model.
        values = (await signed.evaluate_js("""(() => {
          if(location.href!=='https://the-internet.herokuapp.com/login' ||
             document.querySelector('form#login').action!=='https://the-internet.herokuapp.com/authenticate')return [];
          return Array.from(document.querySelectorAll('.subheader em'),e=>e.innerText)
        })()""")).get("result")
        assert values and len(values)==2 and all(values), "Demo sign-in unavailable"
        for selector,val in zip(("#username","#password"),values):
            assert (await signed.type_text(selector,val)).get("success")
        await check(signed,[dict(action="click",target="button[type=submit]",once=True,
                                  expect={"url_contains":"/secure"})],"/secure")
        await private(signed,True)
        print("PASS XOD signed in to the public demo and re-opened its protected page")
        await private(guest,False)
        await private(signed,True)
        print("PASS second profile remained signed out, original profile retained access")
        logout = (await signed.evaluate_js("""(() => {
          const a=document.querySelector('a[href$="/logout"]');
          if (!a) return null;
          a.scrollIntoView({block:'center'});
          const b=a.getBoundingClientRect(), hit=document.elementFromPoint(b.x+b.width/2,b.y+b.height/2);
          return [a.href,a.contains(hit)];
        })()""")).get("result")
        assert logout == [SITE+"/logout",True], "Logout control not visible"
        # Follow the verified logout link once. The demo uses a GET endpoint.
        await check(signed,[dict(action="navigate",url=logout[0],expect={"url_contains":"/login"})],"/login", retries=0)
        await private(signed,False)
        print("PASS logout removed access")
    finally:
        for sb in (signed,guest):
            await asyncio.to_thread(sb.close)

asyncio.run(run())
