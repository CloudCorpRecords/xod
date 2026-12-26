"""Run from repo root. --live launches one temporary Xod sandbox on a free port."""
import asyncio
import json
import os
import sys
import tempfile
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
root = tempfile.mkdtemp(prefix="xod_choice_")
os.environ.update(XOD_DATA_DIR=root, XOD_NO_UPDATE_CHECK="1", XOD_SPEECH="off",
                  PYTHON_KEYRING_BACKEND="tests.support.filekeyring.FileKeyring",
                  XOD_TEST_KEYRING_FILE=root + "/keys.json")
from app.services import browser_choice as bc, browser_ops, desktop_task
from app.services.browser_sandbox import BrowserSandboxService
from app.agent import tools


def page(url, key="a"):
    return {"id": key, "url": url, "type": "page"}


async def checks():
    from app.services.browser_sandbox import _displayed_total
    import unittest.mock as mock
    draft = "Calculate a net total for this draft"
    formula = "Freight $102 + Fuel fee $8 \u2212 Discount $15"
    assert _displayed_total(formula, draft) == "95.00"
    assert _displayed_total("$0.10 + $0.20", draft) == "0.30"
    assert not _displayed_total(formula + "\n" + formula, draft)
    assert not _displayed_total(formula, "Open a survey")
    assert not _displayed_total("$5 + $10 * 2", draft)
    assert not _displayed_total("$10 - $20", draft)
    check = BrowserSandboxService()
    check.active_tab_id = "t"
    check.current_url = "https://mail.google.com/mail/u/0/"
    check.type_text = mock.AsyncMock(return_value={"success": True})
    check.press_key = mock.AsyncMock()
    check.evaluate_js = mock.AsyncMock(side_effect=[{"result": True}, {"result": False}])
    assert not (await check.search_gmail("survey"))["success"]
    check.press_key.assert_not_called()
    check.evaluate_js = mock.AsyncMock(return_value={"result": True})
    assert (await check.search_gmail("survey"))["search_verified"]
    check.press_key.assert_awaited_once_with("Enter")
    print("PASS decimal draft totals, ambiguous math, Gmail focus loss and verified search")
    for bad in ("file:///c:/", "javascript:alert(1)", "https://github.com@evil.test", "data:,hello",
                "https://foo.test\\@example.com", "bad input", "https://a.test:70000"):
        try:
            bc.destination(bad)
        except ValueError:
            continue
        raise AssertionError(bad)
    for decoy in ("https://notgithub.com", "https://github.com.example.org", "http://github.com",
                  "https://example.org/?next=github.com", "https://github.com:8443/", "https://gist.github.com"):
        assert not bc.score(bc.destination("github"), decoy)
    target = bc.destination("https://github.com/a/b?test=1#ABC")
    assert not bc.score(target, "https://github.com/a/b?test=1#abc")
    assert bc.score(target, target[0]) == 2
    assert bc.goal_site("Go to github.com/a/b please") == "github.com/a/b"
    assert bc.goal_site("check my Google Drive") == "drive"
    assert bc.needs_session("Check my orders", "example.com")
    assert bc.needs_session("Open Facebook", "facebook")
    assert not bc.needs_session("Look up public docs for my report", "github")
    from app.services.browser_sandbox import _guess_start_url
    assert _guess_start_url("read docs.example.com/x?q=A") == "https://docs.example.com/x?q=A"
    assert browser_ops.named_surface("Use my default browser to open GitHub") == "your default browser"
    assert browser_ops.named_surface("Open Edge and check my inbox") == "Microsoft Edge"
    print("PASS destination validation, aliases, exact paths and lookalikes")
    sb = BrowserSandboxService()
    tabs = {1: [page("https://github.com/unrelated")], 2: [page("about:blank")]*15 + [page(target[0])],
            3: [page(target[0])], 4: [page(target[0])]}
    async def identity(port):
        return {"kind": "other_agent_chrome" if port == 3 else "user_chrome",
                "pid": port, "exe": "chrome.exe" if port != 4 else "msedge.exe"}
    async def read(url, *_):
        return json.dumps(tabs[int(url.split(":")[-1].split("/")[0])])
    sb.identify_chrome, sb._devtools = identity, read
    with patch.object(bc, "ports", return_value=list(tabs)), patch.dict(os.environ, XOD_USER_CHROME_PORT=""):
        assert await bc.choose_chrome(sb, target) == 2
        tabs[1] = tabs[2]
        try:
            await bc.choose_chrome(sb, target)
        except ValueError:
            pass
        else:
            raise AssertionError("ambiguous profiles")
    with patch.object(bc, "ports", return_value=[3, 4]):
        assert (await sb.find_or_open_site_tab("github"))["next_tool"] == "desktop_task"
    sb.claimed_tab_id = "busy"
    assert not (await sb.find_or_open_site_tab("github"))["success"]
    assert not bc.best_tabs(target, [page(target[0])], {"a"})[0]
    assert not (await tools._execute_tool("browser_run", {"steps": [{"action": "click"}]}))["success"]
    print("PASS competing profiles, busy claims, reader isolation and restricted agent steps")
    with patch.object(desktop_task.desktop, "_win_windows_raw", return_value=[
            {"app": "Microsoft Edge", "_hwnd": 1}, {"app": "Firefox", "_hwnd": 2}]), \
            patch.object(desktop_task.desktop, "_win_elements", return_value=(
                [{"role": "TabItem", "label": "Gmail - private title"}], [])):
        hint = desktop_task._windows_tab_hint("Use Edge for Gmail")
        assert "Microsoft Edge" in hint and "Firefox" not in hint and "private" not in hint
    print("PASS native desktop preference and title privacy")


async def live():
    import socket
    import threading
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200)
            self.send_header("Content-Type", "text/html")
            self.end_headers()
            self.wfile.write(b'<title>Test</title><main><input id="item"><button id="go" '
                             b'onclick="document.querySelector(\'output\').textContent=document.querySelector(\'input\').value">'
                             b'Preview</button><output>Waiting</output></main>')
        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    url = f"http://127.0.0.1:{server.server_port}"
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    sb = BrowserSandboxService(port=port, data_dir=root + "/xod_ai_browser_sandbox")
    try:
        with patch.object(tools, "browser_sandbox_service", sb):
            async def run(*steps):
                return await tools._execute_tool("browser_run", {"steps": list(steps)})
            first = await sb.find_or_open_site_tab(url + "/keep", False)
            second = await sb.find_or_open_site_tab(url + "/form?q=2", False)
            assert first["success"] and second["success"] and first["tab_id"] != second["tab_id"], (first, second)
            await sb._wait_for_page_ready()
            again = await sb.find_or_open_site_tab(url + "/form?q=2", False)
            assert again["reused_existing_tab"] and again["tab_id"] == second["tab_id"], again
            assert (await sb.type_text("#item", "Bluebird"))["success"]
            assert (await sb.click("#go"))["success"]
            ok = await run({"action": "wait", "target": "output"}, {"action": "extract", "name": "receipt"},
                           {"action": "assert", "expect": {"text_contains": "Bluebird"}})
            assert ok["success"] and "Bluebird" in ok["extracts"]["receipt"], ok
            bad = await run({"action": "assert", "expect": {"title_contains": "missing"}},
                            {"action": "scroll"})
            assert not bad["success"] and len(bad["steps"]) == 1 and bad["next_tool"] == "browser_observe", bad
            assert not sb.claimed_tab_id
            assert (await sb.find_or_open_site_tab(url + "/keep", False))["tab_id"] == first["tab_id"]
            print("PASS real Chrome tab reuse, form entry, click, receipt, failed check, stop, release and original tab")
    finally:
        sb.close()
        server.shutdown()
        server.server_close()


async def main():
    await checks()
    if "--live" in sys.argv:
        await live()


if __name__ == "__main__":
    asyncio.run(main())
