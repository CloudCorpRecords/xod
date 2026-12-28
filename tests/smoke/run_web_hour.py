"""Real elapsed-time browser experiment. Use a dedicated folder to resume after interruptions."""
import asyncio
import json
import os
from pathlib import Path
import socket
import sys
import time

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
folder = Path(sys.argv[1]).resolve()
folder.mkdir(parents=True, exist_ok=True)
os.environ.update(XOD_DATA_DIR=str(folder / "temp"), XOD_NO_UPDATE_CHECK="1", XOD_SPEECH="off",
                  PYTHON_KEYRING_BACKEND="keyring.backends.null.Keyring")
from app import paths
paths.DEV_ENV_PATH = folder / "absent.env"
from app.services.browser_run import run_browser_steps
from app.services.browser_sandbox import BrowserSandboxService

sites = {"news.ycombinator.com": ".titleline > a:first-child", "lobste.rs": "a.u-url"}
cleanup_smoke = "--cleanup-smoke" in sys.argv[2:]
state = folder / ("cleanup.json" if cleanup_smoke else "observations.json")


def checkpoint(data):
    tmp = state.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf8")
    tmp.replace(state)


async def sample(sb, host, selector):
    url = "https://" + host + "/"
    result = await run_browser_steps(sb, [
        {"action":"navigate", "url":url, "expect":{"url_contains":host}},
        {"action":"wait", "target":selector, "timeout_sec":8},
        {"action":"extract", "name":"front"}], owner="hourly-read")
    if result.get("status") != "completed" or result["final_url"] != url:
        raise ValueError(str(result.get("steps", [])[-1:])[:240])
    expression = "Array.from(document.querySelectorAll(" + json.dumps(selector) + "),a=>a.innerText.trim()).filter(Boolean).slice(0,10)"
    items = (await sb.evaluate_js(expression)).get("result")
    if not isinstance(items, list) or len(set(items)) != 10:
        raise ValueError("Expected ten distinct headlines")
    return {"titles":items, "steps":result["steps_landed"], "url":url}


async def main():
    data = json.loads(state.read_text(encoding="utf8")) if not cleanup_smoke and state.exists() else {"start":time.time(), "rows":[]}
    checkpoint(data)
    with socket.socket() as sock:
        sock.bind(("127.0.0.1",0))
        port = sock.getsockname()[1]
    sb = BrowserSandboxService(port=port, data_dir=str(folder / "profile"), session_id="hourly-read")
    try:
        for n in range(1 if cleanup_smoke else 13):
            due = data["start"] + n * 300
            for host, selector in sites.items():
                if any(r["n"] == n and r["host"] == host for r in data["rows"]):
                    continue
                await asyncio.sleep(max(0, due - time.time()))
                row = {"n":n, "host":host, "at":time.time(), "pid":os.getpid()}
                if row["at"] - due >= 300:
                    row["error"] = "missed interval"
                else:
                    for attempt in range(2):
                        try:
                            row.update(await asyncio.wait_for(sample(sb,host,selector), 55))
                            break
                        except Exception as e:
                            row.setdefault("issues", []).append(type(e).__name__ + " " + str(e)[:250])
                            if not attempt:
                                await asyncio.sleep(5)
                            else:
                                row["error"] = "unverified"
                row["end"] = time.time()
                data["rows"].append(row)
                checkpoint(data)
                print(n, host, row.get("error", "verified"), row.get("issues", []), flush=True)
            if n == 6 and not data.get("restarted"):
                data["restarted"] = True
                checkpoint(data)
                return 75
        return int(any("error" in row for row in data["rows"]))
    finally:
        proc = sb.proc
        await asyncio.to_thread(sb.close)
        if cleanup_smoke:
            assert proc is not None and sb.proc is None
            await asyncio.to_thread(proc.wait, timeout=5)
            print("PASS owned browser process exited")


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
