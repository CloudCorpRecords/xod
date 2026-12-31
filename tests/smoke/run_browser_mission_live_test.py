"""
browser mission, live local site (AGE-100): the real mission engine and the
real sandbox browser (headless Chrome) on a local test site, driven by a
scripted brain that reads element numbers out of the mission prompt. Proves
the AGE-100 wiring end to end on a live page: the mission holds the tab
claim, typed and checked steps pass only on DOM read-back, and the claim is
released when the mission ends.

The brain: call 1 types into the search box, call 2 ticks the checkbox,
call 3 clicks the results link, call 4 finishes once the results heading is
on the page. No model, no network beyond 127.0.0.1, no accounts.

NOTE: never redirect HOME for a process that launches Chrome (round 2
defect B): Chrome starts but Page.navigate never commits. Isolation comes
from XOD_DATA_DIR and the file keyring.

Run: python tests/smoke/run_browser_mission_live_test.py
"""
import asyncio, json, os, re, sys, tempfile, threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
TMP = Path(tempfile.mkdtemp(prefix="xod_mission_live_"))
os.environ.update({"XOD_DATA_DIR": str(TMP / "data"), "XOD_NO_UPDATE_CHECK": "1", "XOD_SPEECH": "off",
                   "XDG_CONFIG_HOME": str(TMP / "config"),
                   "XDG_DATA_HOME": str(TMP / "share"),
                   "PYTHON_KEYRING_BACKEND": "tests.support.filekeyring.FileKeyring",
                   "XOD_TEST_KEYRING_FILE": str(TMP / "keys.json"), "XOD_SECRETS_SERVICE": "Xod test keys",
                   "XOD_MISSION_VISION": "never"})
(TMP / "data").mkdir(parents=True)
sys.path.insert(0, str(ROOT))

from app import paths
paths.DEV_ENV_PATH = TMP / "absent.env"

HOME_PAGE = """<!doctype html><html><head><title>Mission Home</title></head><body>
<h1>Mission Home</h1>
<form>
<label>Search <input id="q" type="search" name="q"></label>
<label>Agree <input id="agree" type="checkbox" name="agree"></label>
</form>
<a id="go" href="/results">See results</a>
</body></html>"""

RESULTS_PAGE = """<!doctype html><html><head><title>Results</title></head><body>
<h1>Results Page</h1>
<p>Three results found for your search.</p>
</body></html>"""


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        body = RESULTS_PAGE if self.path.startswith("/results") else HOME_PAGE
        if self.path == "/list":
            body = (
                "<!doctype html><title>Reports</title><p>Page 2 of 4</p><ol>"
                + "".join(
                    f'<li><a href="/{name}">{name}</a></li>'
                    for name in ("Alpha", "Beta", "Gamma")
                )
                + "</ol>"
            )
        elif self.path == "/cards":
            body = (
                '<!doctype html><title>Reports</title><nav><span aria-current="page">2</span></nav>'
                "<section><article hidden>Draft</article>"
                + "".join(
                    f'<article><a href="/{name}">{name}</a></article>'
                    for name in ("Alpha", "Beta", "Gamma")
                )
                + "</section>"
            )
        elif self.path in ("/Alpha", "/Beta", "/Gamma"):
            body = f"<!doctype html><title>Report</title><h1>{self.path[1:]}</h1>"
        elif self.path.startswith("/table/"):
            body = """<!doctype html><title>Reports</title><nav><b aria-current="page">2</b></nav>
            <table><thead><tr><th>Report</th><th>Owner</th></tr></thead>
            <tbody>
            <tr><td><button aria-controls="details" aria-expanded="true">Alpha</button></td><td>Avery</td></tr>
            <tr><td><button aria-controls="details" aria-expanded="false">Beta</button></td><td>Casey</td></tr>
            <tr><td><button aria-controls="details" aria-expanded="false">Gamma</button></td><td id="owner">Morgan</td></tr>
            </tbody></table>
            <section id="details"><h2>Alpha</h2><dl><dt>Owner</dt><dd>Avery</dd></dl></section>
            <script>
            window.hits=0;
            const scenario=location.pathname.split('/').pop();
            if(scenario==='shared') owner.textContent='Avery';
            if(scenario==='wrong_answer') document.querySelector('thead th:last-child').textContent='Reviewer';
            document.onclick=e=>{
                if(!e.isTrusted || !e.target.matches('button'))return;
                hits++;
                for(const button of document.querySelectorAll('button'))
                    button.setAttribute('aria-expanded', String(button===e.target));
                details.querySelector('h2').textContent=e.target.textContent;
                details.querySelector('dd').textContent=scenario==='conflict'?'Casey':owner.textContent;
            };
            </script>"""
        elif self.path.startswith("/pane/"):
            body = """<!doctype html><title>Reports</title><nav><b aria-current="page">2</b></nav>
            <ol><li><button aria-controls="details" aria-expanded="true">Alpha</button></li>
            <li><button aria-controls="details" aria-expanded="false">Beta</button></li>
            <li><button aria-controls="details" aria-expanded="false">Gamma</button></li></ol>
            <section id="details"><h2>Alpha</h2><p>Code 101</p></section>
            <script>
            window.hits=0;
            if (location.pathname.endsWith('/owner'))
                details.insertAdjacentHTML('beforeend','<dl><dt>Owner</dt><dd>Avery</dd></dl>');
            document.onclick=e=>{
                if (!e.target.matches('button') || !e.isTrusted) return;
                hits++;
                for (const button of document.querySelectorAll('button'))
                    button.setAttribute("aria-expanded", String(button===e.target));
                if (location.pathname.endsWith('/owner')) {
                    details.querySelector("h2").textContent=e.target.textContent;
                    details.querySelector('p').textContent='Code 303';
                    setTimeout(()=>details.querySelector('dd').textContent='Morgan', 3500);
                    return;
                }
                if (/(delayed|unchanged)$/.test(location.pathname)) {
                    details.querySelector("h2").textContent=e.target.textContent;
                    details.insertAdjacentHTML('beforeend','<p>Updated just now</p>');
                    if(location.pathname.endsWith('/delayed'))
                        setTimeout(()=>details.querySelector('p').textContent='Code 303', 3500);
                    return;
                }
                if (!location.pathname.endsWith('/stale'))
                    details.innerHTML='<h2>'+e.target.textContent+'</h2><p>Code 303</p>';
            };
            </script>"""
        data = body.encode()
        self.send_response(200)
        self.send_header("Content-Type", "text/html")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *args):
        pass


results = []

def check(name, cond, detail=""):
    results.append((name, bool(cond)))
    print(("PASS " if cond else "FAIL ") + name + (f"  {detail}" if detail and not cond else ""))


def find_index(text, pattern):
    m = re.search(pattern, text)
    return int(m.group(1)) if m else None


async def ordered_cases(sb, llm, base):
    """A confident finish is insufficient when the model chose a different row."""
    goal = "Open the third report on page 2 and leave it open."
    for case in ("wrong", "recover", "reordered", "cards", "changed_page"):
        listing = base + ("/cards" if case in ("cards", "changed_page") else "/list")
        actions = ["Beta", "finish", "finish"]
        if case == "recover":
            actions = ["Beta", "finish", "return", "Gamma", "finish"]
        elif case in ("reordered", "cards", "changed_page"):
            actions = ["Gamma", "finish", "finish"]

        async def choose(messages=None, **kwargs):
            action = actions.pop(0) if actions else "finish"
            if action == "return":
                plan = {"action": "navigate", "url": listing}
            elif action == "finish":
                plan = {"action": "finish", "answer": "The third report is open."}
            else:
                text = str(messages[-1]["content"])
                idx = find_index(text, rf'\[(\d+)\] a "{action}"')
                plan = {"action": "click", "index": idx}
                if case == "changed_page":
                    await sb.evaluate_js(
                        "document.querySelector('[aria-current]').textContent='3'; true"
                    )
                if case == "reordered":
                    await sb.evaluate_js(
                        "const list=document.querySelector('ol'); list.prepend(list.lastElementChild); true"
                    )
            return {"content": json.dumps(plan), "_provider": "fake", "_example_id": ""}

        llm.llm_service.chat_completion = choose
        record = await asyncio.wait_for(
            sb.run_browser_mission(goal, start_url=listing, max_steps=7), 90
        )
        url = (await sb.evaluate_js("location.href"))["result"]
        detail = (
            record["status"],
            url,
            [(s["action"], s.get("list_position")) for s in record["steps"]],
        )
        if case == "cards":
            check(
                "Count visible cards on an ARIA-numbered page",
                record["status"] == "completed" and url == base + "/Gamma",
                detail,
            )
        elif case == "changed_page":
            check(
                "Reject changed pagination before dispatch",
                record["status"] != "completed" and url == listing,
                detail,
            )
        elif case == "recover":
            check(
                "Recover from wrong initial item",
                record["status"] == "completed" and url == base + "/Gamma",
                detail,
            )
        elif case == "wrong":
            check(
                "Reject false finish on wrong item",
                record["status"] != "completed" and url == base + "/Beta",
                detail,
            )
        else:
            check(
                "Reject a moved row before dispatch",
                record["status"] != "completed" and url == listing,
                detail,
            )


async def table_cases(sb, llm, base):
    for case in ("shared", "conflict", "wrong_answer", "changed_row"):
        url = base + "/table/" + case

        calls = 0
        original_read = sb._wait_for_pane_detail

        async def change_after_read(*args, **kwargs):
            observed = await original_read(*args, **kwargs)
            if case == "changed_row":
                await sb.evaluate_js(
                    "document.getElementById('owner').textContent='Casey';true"
                )
            return observed

        async def respond(messages=None, **kwargs):
            nonlocal calls
            calls += 1
            answer = (
                "Avery"
                if case == "shared"
                else "Casey"
                if case != "changed_row"
                else "Morgan"
            )
            return {
                "content": json.dumps({"action": "finish", "answer": answer}),
                "_provider": "fake",
                "_example_id": "",
            }

        llm.llm_service.chat_completion = respond
        from unittest.mock import patch

        with patch.object(sb, "_wait_for_pane_detail", change_after_read):
            record = await asyncio.wait_for(
                sb.run_browser_mission(
                    "Open the third report on page 2 and leave it open. Who is its owner?",
                    start_url=url,
                    max_steps=5,
                ),
                60,
            )
        state = (
            await sb.evaluate_js(
                "[location.href,hits,details.querySelector('h2').textContent]"
            )
        )["result"]
        check(
            "Table detail " + case,
            state == [url, 1, "Gamma"]
            and (record["status"] == "completed") == (case == "shared")
            and (
                case != "shared" or ("Avery" in record["final_answer"] and calls == 0)
            ),
            (record["status"], state, record.get("final_answer", "")[:100]),
        )


async def pane_cases(sb, llm, base):
    for case in ("owner", "unchanged", "delayed", "open", "stale", "changed", "refreshed", "wrong_code"):
        url = base + "/pane/" + case

        async def choose(messages=None, **kwargs):
            if case == "changed":
                await sb.evaluate_js(
                    "details.innerHTML='<h2>Beta</h2><p>Code 202</p>';true"
                )
            if case == "refreshed":
                await sb.evaluate_js("details.querySelector('p').textContent='Code 505';true")
            answer = "Code 3030" if case == "wrong_code" else "Gamma is open. Code 303."
            if case == "owner":
                answer = "Morgan" if "Morgan" in str(messages[-1]) else "Avery"
            if case in ("unchanged", "delayed"):
                # Echo the code the planner actually saw, even if stale.
                answer = "Code 101" if "Code 101" in str(messages[-1]) else "Code 303"
            plan = {"action": "finish", "answer": answer}
            return {"content": json.dumps(plan), "_provider": "fake", "_example_id": ""}

        llm.llm_service.chat_completion = choose
        record = await asyncio.wait_for(
            sb.run_browser_mission(
                "Open the third report on page 2 and leave it open. " +
                ("Who is its owner?" if case == "owner" else "What is its code?"),
                start_url=url,
                max_steps=5,
            ),
            60,
        )
        state = (
            await sb.evaluate_js(
                "[location.href, hits, details.querySelector('h2').textContent]"
            )
        )["result"]
        heading = {"stale": "Alpha", "changed": "Beta"}.get(case, "Gamma")
        check(
            "Same URL panel " + case,
            state == [url, 1, heading]
            and (record["status"] == "completed") == (case in ("open", "delayed", "owner"))
            and (case != "owner" or "Morgan" in record.get("final_answer", ""))
            and (case != "delayed" or "303" in record.get("final_answer", ""))
            and "101" not in record.get("final_answer", ""),
            (record["status"], state, record.get("final_answer", "")[:100]),
        )


async def main():
    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    port = server.server_address[1]
    threading.Thread(target=server.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{port}"

    from app.services.browser_sandbox import BrowserSandboxService
    from app.services import llm as llm_mod
    import app.services.vision as vision_mod

    async def fake_main_sees():
        return True
    vision_mod.main_sees = fake_main_sees

    state = {"calls": 0}

    async def brain(messages=None, **kwargs):
        state["calls"] += 1
        text = "\n".join(str(m.get("content", "")) for m in (messages or []))
        n = state["calls"]
        if n == 1:
            idx = find_index(text, r"\[(\d+)\] input:search")
            plan = {"action": "type", "index": idx, "text": "hello world",
                    "reasoning": "type the search"}
        elif n == 2:
            idx = find_index(text, r"\[(\d+)\] input:checkbox")
            plan = {"action": "check", "index": idx, "reasoning": "tick agree"}
        elif n == 3:
            idx = find_index(text, r"\[(\d+)\] a \"See results\"")
            plan = {"action": "click", "index": idx, "reasoning": "open results"}
        elif "Results Page" in text:
            plan = {"action": "finish", "answer": "Results Page reached; three results found."}
        else:
            plan = {"action": "finish", "answer": "Brain ran out of script."}
        return {"content": json.dumps(plan), "_provider": "fake", "_example_id": ""}
    llm_mod.llm_service.chat_completion = brain

    import socket
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        sb = BrowserSandboxService(port=sock.getsockname()[1], data_dir=str(TMP/"chrome"), session_id="mission-fixture")
    sb.headless = True
    try:
        rec = await asyncio.wait_for(
            sb.run_browser_mission(
                "Search for hello world, tick Agree, then open See results and report the heading.",
                start_url=f"{base}/home"),
            timeout=240)
        await table_cases(sb, llm_mod, base)
        await pane_cases(sb, llm_mod, base)
        await ordered_cases(sb, llm_mod, base)
    finally:
        try:
            await asyncio.to_thread(sb.close)
        finally:
            server.shutdown()
            server.server_close()

    steps = rec.get("steps", [])
    by_action = {}
    for s in steps:
        by_action.setdefault(s["action"], []).append(s)
    check("L1 mission completed", rec["status"] == "completed", rec["status"])
    check("L2 claim recorded on the mission", bool(rec.get("claim", {}).get("success")), str(rec.get("claim")))
    t = (by_action.get("type") or [{}])[0]
    check("L3 typed step passed on DOM read-back",
          t.get("status") == "success" and t.get("verified") == "read-back", str(t))
    c = (by_action.get("check") or [{}])[0]
    check("L4 check step passed on DOM read-back",
          c.get("status") == "success" and c.get("verified") == "read-back", str(c))
    k = (by_action.get("click") or [{}])[0]
    check("L5 click step recorded", k.get("status") == "success", str(k))
    check("L6 mission ended on the results page",
          str(rec.get("final_answer", "")).find("Results Page") >= 0 or "/results" in str(steps[-1].get("url", "")),
          str(rec.get("final_answer"))[:120])
    check("L7 claim released at the end", sb.claimed_tab_id is None, f"claimed={sb.claimed_tab_id}")
    failed = [r for r in results if not r[1]]
    print(f"\n{len(results) - len(failed)}/{len(results)} checks passed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
