"""Opt-in Windows smoke test: two isolated Chrome profiles, no model calls.

Run from the repository root with the desktop Python:
    python -B tests/smoke/run_scoped_tab_profiles.py --live
Set XOD_BENCH_BACKEND to load an installed backend instead of the checkout.
Discovery and identification are confined to the two test processes.
"""
import asyncio
import os
import sys
import tempfile
import threading
import time
from contextlib import ExitStack, contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "tests/brain"), os.environ.get("XOD_BENCH_BACKEND", str(ROOT))]


@contextmanager
def origin():
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            if self.path in ("/401", "/403"):
                return self.send_error(int(self.path[1:]))
            title = "Team dashboard" if self.path == "/reports" else "Notes"
            data = f'<title>{title}</title><input autofocus value="unsaved">'.encode()
            self.send_response(200)
            self.send_header("Content-Type", "text/html")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def log_message(self, *args):
            pass

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            yield f"http://127.0.0.1:{server.server_port}"
        finally:
            server.shutdown()
            thread.join(timeout=2)


def open_page(profile, url, *, new=False):
    first = profile.tabs()[0]["id"]
    if new:
        target = profile.call("Target.createTarget", target=first, url=url)["targetId"]
    else:
        assert "errorText" not in profile.call("Page.navigate", target=first, url=url)
        target = first
    title = "Team dashboard" if url.endswith("/reports") else "Notes"
    for _ in range(100):
        if any(t["id"] == target and t["url"] == url and t["title"] == title for t in profile.tabs()):
            return target
        time.sleep(.1)
    raise AssertionError(f"Local fixture did not load {url}")


async def run():
    import visible_profiles
    from app.services import browser_choice as bc, storage
    from app.services.browser_sandbox import BrowserSandboxService
    storage.init_db()
    sb = BrowserSandboxService()
    with ExitStack() as stack:
        site, other = stack.enter_context(origin()), stack.enter_context(origin())
        profiles = stack.enter_context(visible_profiles.pair(sb._get_chrome_path(), sb.sandbox_port, headless=True))
        dirs = [Path(next(a.split("=",1)[1] for a in profile.proc.args if a.startswith("--user-data-dir=")))
                for profile in profiles.values()]
        blue, red = profiles["blue"], profiles["red"]
        owned = {p.port: p.proc.pid for p in profiles.values()}
        identify = sb.identify_chrome

        async def fixture_identity(port):
            # Production ignores headless profiles. Adapt only their classification,
            # retaining native PID, executable, profile, tab list and browser ID.
            assert port in owned
            info = await identify(port)
            assert info["pid"] == owned[port] and info["is_headless"] and info["browser_instance"]
            assert info["kind"] == "other_agent_chrome"
            return dict(info, kind="user_chrome")

        stack.enter_context(patch.object(sb, "identify_chrome", fixture_identity))
        stack.enter_context(patch.object(bc, "ports", return_value=list(owned)))
        stack.enter_context(patch.dict(os.environ, XOD_USER_CHROME_PORT=str(blue.port)))

        def snapshot():
            return {(p.port, t["id"]): (t["url"], t["title"]) for p in profiles.values() for t in p.tabs()}

        open_page(blue, other + "/reports")
        notes = open_page(red, site + "/notes")
        target = "title-words:dashboard"
        before = snapshot()
        conflict = await sb.find_tab(target, named_site=site)
        assert not conflict["success"] and snapshot() == before and sb.browser_mode != "user_chrome", conflict
        print("PASS title on one profile and site on another do not combine into a match")

        board = open_page(red, site + "/reports", new=True)
        before = snapshot()
        assert await bc.choose_chrome(sb, target, named_site=site) == red.port
        found = await sb.find_tab(target, named_site=site)
        assert found["success"] and found["reused_existing_tab"] and found["tab_id"] == board, found
        assert sb.active_port() == red.port and sb.attached_identity["pid"] == red.proc.pid
        assert snapshot() == before
        print("PASS matching site and title select the right tab despite a competing preferred profile")
        src, dest = dict(id=board,url=site+"/reports"), dict(id=notes,url=site+"/notes")
        assert await bc.same_browser_context(sb,red.port,src,dest)
        assert not await bc.same_browser_context(sb,red.port,src,dict(dest,url=site+"/other"))
        assert not await bc.same_browser_context(sb,blue.port,src,dest)
        send = sb._send_cdp
        async def different_store(ws, method, *args, **kwargs):
            result = await send(ws, method, *args, **kwargs)
            info = result.get("targetInfo", {})
            if info.get("targetId") == notes:
                info["browserContextId"] = "other-store"
            return result
        with patch.object(sb, "_send_cdp", different_store):
            assert not await bc.same_browser_context(sb,red.port,src,dest)
        assert snapshot()==before
        print("PASS changed URL, port and cookie store prevent existing draft reuse")

        conflict = await sb.find_tab(target, named_site=site + "/notes")
        assert not conflict["success"] and snapshot() == before and sb.active_tab_id == board, conflict
        assert red.call("Runtime.evaluate", target=notes, expression="document.querySelector('input').value",
                        returnByValue=True)["result"]["value"] == "unsaved"
        print("PASS conflicting exact URL does not change selection, tabs or the notes field")

        def update(script):
            red.call("Runtime.evaluate",target=board,expression=script,returnByValue=True)
        observed = {"url":site+"/reports","id":board}
        assert bc.wants_signed_in_tab("Use the tab where I'm logged in at example.org")
        assert bc.wants_signed_in_tab("Use my signed-in tab at example.org")
        assert bc.wants_signed_in_tab("Use the tab I’m already logged into")
        assert not bc.tab_reference("Use my signed-in tab at example.org")[0]
        assert not bc.wants_signed_in_tab("Look in the help tab for how to get logged in")
        assert not bc.wants_signed_in_tab("Use the tab where I'm logged in as sam@example.test")
        update("""document.body.insertAdjacentHTML("afterbegin",
            '<nav><a href="/logout">Log out</a></nav>')""")
        assert await bc.account_matches(sb,red.port,observed,bc.SIGNED_IN_TAB)
        assert not await bc.account_matches(sb,red.port,observed,"sam@example.test")
        choice=await sb.find_tab(site+"/reports",account=bc.SIGNED_IN_TAB)
        assert choice["success"] and not choice["account_verified"]
        print("PASS visible logout selects a session without claiming a verified identity")
        update("""document.body.insertAdjacentHTML("afterbegin",'<button>Sign in</button>')""")
        assert await bc.account_matches(sb,red.port,observed,bc.SIGNED_IN_TAB) is None
        update("""document.querySelector("nav").hidden=true;
            document.body.insertAdjacentHTML("afterbegin",'<article><a href="/logout">Sign out</a></article>')""")
        assert await bc.account_matches(sb,red.port,observed,bc.SIGNED_IN_TAB) is False
        update("""document.querySelector("nav").remove(); document.querySelector("button").remove();
            document.querySelector("article").remove()""")
        update("""document.body.insertAdjacentHTML("afterbegin",
            '<header id="apphead"><div><button>Open menu</button>'+
            '<div aria-hidden="true" hidden><button>Close menu</button>'+
            '<nav><a id="logout-link" href="#">Log out</a></nav></div></div></header>')""")
        assert await bc.account_matches(sb,red.port,observed,bc.SIGNED_IN_TAB)
        assert not await bc.account_matches(sb,red.port,observed,"me@example.test")
        update("""document.querySelector('#apphead nav').hidden=true""")
        assert await bc.account_matches(sb,red.port,observed,bc.SIGNED_IN_TAB) is None
        update("""document.querySelector('#apphead nav').hidden=false;
            document.querySelector('#apphead nav').insertAdjacentHTML("beforeend","<a href='#'>Sign in</a>")""")
        assert await bc.account_matches(sb,red.port,observed,bc.SIGNED_IN_TAB) is None
        update("""document.querySelector('#apphead nav a:last-child').remove();
            document.querySelector('#apphead button').disabled=true""")
        assert await bc.account_matches(sb,red.port,observed,bc.SIGNED_IN_TAB) is None
        update("""document.querySelector('#apphead').remove()""")
        print("PASS closed menu session hint requires a live opener and rejects conflicting controls")
        print("PASS contradictory, hidden and quoted session controls cannot verify a signed-in tab")
        update("""document.body.insertAdjacentHTML("afterbegin",
            '<header>Signed in as riley@example.test</header>' +
            '<div role=alert hidden>Session expired. Sign in to continue.</div>' +
            '<article><div role=alert>Session expired.</div></article>')""")
        assert await bc.account_matches(sb,red.port,observed,"riley@example.test")
        update("document.querySelector('[role=alert]').hidden=false")
        assert not await bc.account_matches(sb,red.port,observed,"riley@example.test"), "expired account accepted"
        print("PASS visible expiration warning overrides a stale signed-in header")
        update("""document.querySelector('[role=alert]').textContent='Your session will expire in 10 minutes.'""")
        assert await bc.account_matches(sb,red.port,observed,"riley@example.test")
        update("""document.querySelector('[role=alert]').remove()
            document.body.insertAdjacentHTML('beforeend','<dialog open>Your session has expired. Please sign in again.</dialog>')""")
        assert not await bc.account_matches(sb,red.port,observed,"riley@example.test")
        update("document.querySelector('dialog').close()")
        assert await bc.account_matches(sb,red.port,observed,"riley@example.test")
        print("PASS hidden, quoted and future expiry notices allow the verified account after renewal")

        async def account(diag):
            return await bc.account_matches(sb,red.port,observed,"riley@example.test",diagnostic=diag)

        update("""document.body.insertAdjacentHTML('afterbegin',
            '<form id=reauth><input type=password><button>Sign in</button></form>')""")
        assert await account({}) is None, "stale account accepted during reauthentication"
        update("document.querySelector('#reauth button').outerHTML='<button disabled>Sign in again</button>'")
        assert await account({}) is None, "disabled sign-in prompt ignored"
        update("document.querySelector('#reauth button').textContent='Change password'")
        assert await account({}), "password management must not imply logout"
        update("document.querySelector('#reauth').remove()")
        print("PASS named account rejects a competing login prompt but allows password settings")

        update("""document.querySelector('header').hidden=true;
            const host=document.body.appendChild(document.createElement('user-menu'));
            host.attachShadow({mode:'open'}).innerHTML='<header><button aria-label="Account: riley@example.test">Profile</button></header><button>Log out</button>'""")
        assert await account({}), "web component account missed"
        assert await bc.account_matches(sb,red.port,observed,bc.SIGNED_IN_TAB)
        update("""document.querySelector('user-menu').setAttribute('aria-hidden','true')""")
        assert not await account({})
        assert not await bc.account_matches(sb,red.port,observed,bc.SIGNED_IN_TAB)
        update("""document.querySelector('user-menu').removeAttribute('aria-hidden')
            document.querySelector('header').hidden=false
            document.querySelector('user-menu').shadowRoot.querySelector('button').setAttribute('aria-label','Account: other@example.test')""")
        assert await account({}) is None, "cross-root account conflict missed"
        update("""document.querySelector('user-menu').shadowRoot.innerHTML='<div role=alert>Session expired</div>'""")
        assert not await account({})
        update("document.querySelector('user-menu').remove()")
        update("""document.querySelector('header').innerHTML='<user-info></user-info>'
            document.querySelector('user-info').attachShadow({mode:'open'}).innerHTML='<button aria-label="Account: riley@example.test">Profile</button>'""")
        assert await account({}), "account control inside outer banner missed"
        update("document.querySelector('header').textContent='Signed in as riley@example.test'")
        print("PASS visible web component accounts, hidden hosts, conflicting identities and expiration")

        def xhr(status):
            result = red.call("Runtime.evaluate", target=board, awaitPromise=True, returnByValue=True,
                expression="""new Promise(resolve => {
                    const req = new XMLHttpRequest();
                    req.onloadend = () => resolve(req.status);
                    req.open('GET', '/%d');
                    req.send();
                })""" % status)
            assert result["result"]["value"] == status

        xhr(401)
        baseline = {}
        assert await account(baseline)
        xhr(403)
        window = {"since":baseline["now"]}
        assert await account(window)
        print("PASS earlier unauthorized requests and fresh permission errors do not imply expired sign-in")
        xhr(401)
        assert not await account(window) and window.get("unauthorized")
        assert await account({"since":window["now"]})
        print("PASS new XHR 401 interrupts the current edit without poisoning the next task")

        def rename_notes(label):
            red.call("Runtime.evaluate", target=notes, expression="document.title="+repr(label))
            for _ in range(60):
                if any(t["id"] == notes and t["title"] == label for t in red.tabs()):
                    return
                time.sleep(.05)
            raise AssertionError("Notes title did not update")

        rename_notes("Personal dashboard")
        question = await sb.find_tab(target, named_site=site)
        assert not question["success"] and len(question["tab_options"]) == 2
        pick = dict(text="team", options=question["tab_options"])
        selected = await sb.find_tab(target, named_site=site, tab_pick=pick)
        assert selected["success"] and selected["tab_id"] == board
        print("PASS short reply selects the original Team dashboard in the intended Chrome profile")
        red.call("Target.closeTarget", target=notes, targetId=board)
        for _ in range(60):
            if all(t["id"]!=board for t in red.tabs()):
                break
            time.sleep(.05)
        else:
            raise AssertionError("Old dashboard did not close")
        replacement = open_page(red,site+"/reports",new=True)
        assert replacement != board
        before = snapshot()
        rejected = await sb.find_tab(target,named_site=site,tab_pick=pick)
        assert not rejected["success"] and not rejected["opened"] and snapshot()==before, rejected
        assert red.call("Runtime.evaluate", target=notes, expression="document.querySelector('input').value",
                        returnByValue=True)["result"]["value"] == "unsaved"
        print("PASS a replacement tab with identical title and URL cannot inherit the prior selection")
        rename_notes("Notes")
        board = replacement
        assert (await sb.find_tab(target,named_site=site))["tab_id"] == board
        second_board = open_page(blue, site + "/reports", new=True)
        before = snapshot()
        tie = await sb.find_tab(target, named_site=site)
        assert not tie["success"] and "multiple chrome profiles" in tie["error"].lower(), tie
        assert snapshot() == before and sb.active_tab_id == board and sb.active_port() == red.port
        print("PASS identical matches in two profiles stop before switching")
        for profile, tab in ((blue,second_board),(red,board)):
            profile.call("Runtime.evaluate",target=tab,
                         expression="""document.body.insertAdjacentHTML("afterbegin",'<button>Logout</button>')""")
        tie = await sb.find_tab(site+"/reports", account=bc.SIGNED_IN_TAB)
        assert not tie["success"] and "multiple chrome profiles" in tie["error"].lower(), tie
        assert snapshot()==before and sb.active_tab_id==board and sb.active_port()==red.port
        sb.detach_user_chrome()
        print("PASS competing signed-in sessions require a more specific account or page")
    assert all(p.proc.poll() is not None for p in profiles.values())
    assert len(dirs) == 2 and all(not path.exists() for path in dirs), dirs
    print("PASS both test browsers exited and their disposable profiles were removed")


if __name__ == "__main__":
    if sys.argv[1:] != ["--live"] or sys.platform != "win32":
        raise SystemExit("Run on Windows with --live to start two temporary headless Chrome processes.")
    with tempfile.TemporaryDirectory(prefix="xod-scoped-tabs-") as data:
        os.environ.update(XOD_DATA_DIR=data, XOD_SPEECH="off", XOD_NO_UPDATE_CHECK="1",
                          PYTHON_KEYRING_BACKEND="keyring.backends.null.Keyring")
        from app import paths
        paths.DEV_ENV_PATH = Path(data) / "absent.env"
        try:
            asyncio.run(run())
        finally:
            from app.services import storage
            storage._close_settings_reader()
