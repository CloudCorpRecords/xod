"""Run from repo root with Python and Node playwright. Uses only disposable headless Chrome."""
import asyncio
import json
import os
from pathlib import Path
import socket
import sys
import tempfile


ROOT = Path(__file__).resolve().parents[2]
BACKEND = Path(os.environ.get("XOD_BENCH_BACKEND", ROOT)).resolve()

# Playwright owns the fixture and the independent click audit. Only Xod handles input.
DRIVER = r"""
const { chromium } = require('playwright');
const readline = require('node:readline');
(async () => {
  const browser = await chromium.connectOverCDP('http://127.0.0.1:' + process.argv[1]);
  const page = await browser.contexts()[0].newPage();
  const session = await page.context().newCDPSession(page);
  console.log((await session.send('Target.getTargetInfo')).targetInfo.targetId);
  for await (const line of readline.createInterface({ input: process.stdin })) {
    if (line === 'search-audit') {
      console.log(JSON.stringify(await page.evaluate(() => [...window.events, pick.value, other.value])));
    } else if (line === 'audit') {
      await page.waitForFunction(() => document.getElementById('choices'), null, {timeout: 3000});
      await page.waitForTimeout(300);
      console.log(JSON.stringify(await page.evaluate(() => [window.clicks, document.querySelector('#pick').textContent, window.changes])));
    } else {
      await page.goto(line);
      console.log('ready');
    }
  }
  await browser.close();
})().catch(e => {console.error(e); process.exit(1)});
"""

HTML = """<!doctype html>
<title>Transit preference</title>
<button type="button" id="pick" role="combobox" aria-controls="choices"
 aria-expanded="false" aria-haspopup="listbox">Choose district</button>
DECOY
<script>
window.clicks = [];
window.changes = [];
const pick = document.getElementById('pick');
document.addEventListener('click', e => clicks.push(e.target.closest('[id]').id), true);
pick.onclick = () => {
  pick.setAttribute('aria-expanded', 'true');
  setTimeout(() => {
    const menu = document.createElement('div');
    menu.id = 'choices';
    menu.setAttribute('role', 'listbox');
    menu.innerHTML = 'OPTIONS';
    menu.onclick = e => {
      const option = e.target.closest('[role=option]');
      if (!option || option.getAttribute('aria-disabled') === 'true') return;
      pick.textContent = option.innerText;
      pick.setAttribute('aria-expanded', 'false');
      menu.hidden = true;
      AFTER_CLICK
    };
    document.body.appendChild(menu);
    AFTER_OPEN
  }, DELAY);
};
</script>"""
NORTH = '<div role="option" id="north"><span>North End</span></div>'
SOUTH = '<div role="option" id="south">South End</div>'
CASES = {
    "ordinary": (0, "", SOUTH + NORTH, True),
    "delayed_portal": (950, '<button id="unrelated">North End</button>', SOUTH + NORTH, True),
    "disabled": (0, "", SOUTH + NORTH.replace('id=', 'aria-disabled="true" id='), False),
    "duplicate": (0, "", NORTH + NORTH.replace('north', 'other'), False),
    "prefix_only": (0, "", SOUTH + NORTH.replace('North End', 'North End Annex'), False),
    "reset": (0, "", SOUTH + NORTH, False),
    "unowned": (100, '<div role="listbox"><div role="option" id="decoy">North End</div></div>', SOUTH + NORTH, True),
    "prefilled": (0, "", SOUTH + NORTH, False),
    "replacement": (0, "", SOUTH + NORTH, False),
}
RESET = """setTimeout(() => {
  pick.textContent = 'Choose district';
  changes.push('reset');
}, 200);"""
REPLACE = """const original = document.getElementById('north');
original.onmouseenter = () => {
  const clone = original.cloneNode(true);
  clone.id = 'replacement';
  original.replaceWith(clone);
  changes.push('replacement');
};"""


async def run(root):
    sys.path.insert(0, str(BACKEND))
    os.environ.update(XOD_DATA_DIR=str(root), XOD_NO_UPDATE_CHECK="1", XOD_SPEECH="off",
                      PYTHON_KEYRING_BACKEND="keyring.backends.null.Keyring")
    from app.services import browser_sandbox
    assert Path(browser_sandbox.__file__).resolve().parents[2] == BACKEND
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    sb = browser_sandbox.BrowserSandboxService(port=port, data_dir=str(root / "chrome"), fresh_profile=True)
    sb.headless = True
    driver = None
    failures = []
    try:
        await sb.ensure_browser_running()
        assert sb.proc is not None
        driver = await asyncio.create_subprocess_exec(
            "node", "-e", DRIVER, str(port), cwd=ROOT, stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE)

        async def exchange(line=None):
            if line:
                driver.stdin.write((line + "\n").encode())
                await driver.stdin.drain()
            reply = await asyncio.wait_for(driver.stdout.readline(), 15)
            assert reply, "Playwright closed unexpectedly"
            return reply.decode().strip()

        sb.active_tab_id = sb.claimed_tab_id = await exchange()
        for name, (delay, decoy, options, should_select) in CASES.items():
            fixture = root / (name + ".html")
            template = HTML
            if name == "unowned":
                template = template.replace('aria-controls="choices"', '')
            if name == "prefilled":
                template = template.replace('id="pick"', 'id="pick" value="North End"')
            fixture.write_text(template.replace("DELAY", str(delay)).replace("DECOY", decoy)
                               .replace("OPTIONS", options)
                               .replace("AFTER_CLICK", RESET if name in ("reset", "prefilled") else "")
                               .replace("AFTER_OPEN", REPLACE if name == "replacement" else ""), encoding="utf8")
            ready = await exchange(fixture.as_uri())
            assert ready == "ready"
            observed = await sb.observe()
            trigger = next(el for el in observed["elements"] if el["text"] == "Choose district")
            result = await sb._choose_custom_option(trigger["index"], "North End")
            actual = json.loads(await exchange("audit"))
            expected = [["pick", "north"] if should_select or name in ("reset", "prefilled") else ["pick"],
                        "North End" if should_select else "Choose district",
                        ["reset"] if name == "prefilled" else [name] if name in ("reset", "replacement") else []]
            passed = result.get("success") is should_select and actual == expected
            if should_select:
                passed = passed and result.get("verified") is True
            if name in ("reset", "prefilled"):
                passed = passed and result.get("outcome") == "UNKNOWN" and result.get("retryable") is False
            print("PASS" if passed else "FAIL", name, actual, result.get("error", ""), flush=True)
            if not passed:
                failures.append(name)
        # An editable combobox starts empty and reveals its portal only after
        # filtering. Audit both the temporary query and the real trusted click.
        for case, script, expected, ok in (
            ("search", "", ["North En", "trusted", "North End"], True),
            ("ignored", "commit=false", ["North En", "trusted", "North En"], False),
            ("cancel", "pick.onbeforeinput=e=>e.preventDefault()", [""], False),
            ("repurpose", "pick.onbeforeinput=()=>pick.type='password'", [""], False),
            ("redirect", "pick.onbeforeinput=()=>other.focus()", [""], False),
        ):
            fixture = root / (case + ".html")
            fixture.write_text("""<!doctype html>
                <input id="pick" type="search" aria-label="District" role="combobox"
                       aria-controls="choices" aria-expanded="false" aria-autocomplete="list">
                <input id="other">
                <div role="listbox" id="choices" hidden><div role="option">North End</div></div>
                <script>
                window.events=[];window.commit=true;
                pick.oninput=()=>{
                    events.push(pick.value);
                    pick.setAttribute('aria-expanded','true');
                    choices.hidden=false;
                };
                choices.onclick=e=>{
                    events.push(e.isTrusted?'trusted':'synthetic');
                    choices.hidden=true;
                    pick.setAttribute('aria-expanded','false');
                    if(commit) pick.value=e.target.innerText;
                };
                SETUP
                </script>""".replace("SETUP", script), encoding="utf8")
            assert await exchange(fixture.as_uri()) == "ready"
            observed = await sb.observe()
            trigger = next(el for el in observed["elements"] if el["role"] == "combobox")
            result = await sb._choose_custom_option(trigger["index"], "North End")
            actual = json.loads(await exchange("search-audit"))
            passed = result.get("success") is ok and actual == expected + [""]
            print("PASS" if passed else "FAIL", case, actual, result.get("error", ""), flush=True)
            if not passed:
                failures.append(case)
    finally:
        if driver:
            driver.stdin.close()
            try:
                await asyncio.wait_for(driver.wait(), 5)
            except asyncio.TimeoutError:
                driver.kill()
                await driver.wait()
        sb.close()
    if failures:
        raise SystemExit("Failed: " + ", ".join(failures))


if __name__ == "__main__":
    with tempfile.TemporaryDirectory(prefix="xod_dropdown_", ignore_cleanup_errors=True) as directory:
        asyncio.run(run(Path(directory)))
