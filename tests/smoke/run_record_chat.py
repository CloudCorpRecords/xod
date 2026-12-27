"""Three chat requests against generated shipping records in an isolated workspace."""
import asyncio
import json
import os
from pathlib import Path
import secrets
import socket
import subprocess
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
LOCAL = "--underkeel" in sys.argv
CLOUD = "--fireworks" in sys.argv
if CLOUD and "--child" not in sys.argv:
    from app.config import settings
    assert not LOCAL and settings.llm_provider == "fireworks" and settings.fireworks_api_key and not settings.inference_paused
    raise SystemExit(subprocess.run([sys.executable, "-X", "utf8", __file__, *sys.argv[1:], "--child"],
        input=json.dumps([settings.llm_model, settings.fireworks_api_key]), text=True, timeout=480).returncode)
if LOCAL:
    binary = Path(sys.argv[sys.argv.index("--underkeel")+1]).resolve(strict=True)
    assert "cpu" in binary.name.lower()
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        endpoint = f"http://127.0.0.1:{sock.getsockname()[1]}"
    os.environ.update(UNDERKEEL_CPU="1", XOD_UNDERKEEL_PATH=str(binary), XOD_UNDERKEEL_URL=endpoint)

tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
os.environ.update(XOD_DATA_DIR=tmp.name, XOD_SPEECH="off", XOD_NO_UPDATE_CHECK="1",
                  PYTHON_KEYRING_BACKEND="keyring.backends.null.Keyring")
from app.config import settings
from app.services import storage, run_mode, llm, setup_wizard
from app.services.underkeel_engine import underkeel_engine as engine
from app import main
from app.agent import tools

async def test():
    storage.init_db()
    run_mode.desktop_state(True)
    if LOCAL:
        settings.fixed_inference = True
        assert setup_wizard.choose("underkeel", "llama3.2:1b", endpoint+"/v1", how="you")["success"]
        assert llm.llm_service.get_endpoint_info()["base_url"].startswith(endpoint+"/")
    elif CLOUD:
        settings.llm_provider = "fireworks"
        settings.llm_model, settings.fireworks_api_key = json.loads(sys.stdin.read())
        settings.llm_base_url = "https://api.fireworks.ai/inference/v1"
        settings.fixed_inference = True


    import httpx
    from unittest.mock import AsyncMock
    from app.services import capabilities
    storage.set_setting("setup_complete", "1")
    folder = Path(tmp.name) / "Demo"
    folder.mkdir()
    table = folder / "shipments.csv"
    values = ["ZX" + secrets.token_hex(4) for _ in range(2)]
    old, new = values
    guard = AsyncMock(side_effect=AssertionError("Exact record lookup must not request completion"))
    llm.llm_service.chat_completion = guard
    if not LOCAL and not CLOUD:
        capabilities._chat_model = AsyncMock(return_value={"model":"scripted","server":"test","tools":True})
        settings.fixed_inference = True
        settings.llm_base_url = "http://127.0.0.1:1/v1"
    compare = "--compare" in sys.argv
    if "--desktop" in sys.argv:
        from desktop_inbox import DesktopInbox
        client = DesktopInbox(main.app, folder)
        client.restore = "All values match." if compare else "Which region"
        client.reload_at = 2
    else:
        client = httpx.AsyncClient(transport=httpx.ASGITransport(app=main.app),base_url="http://127.0.0.1")
    sid = None
    stale = "--stale" in sys.argv
    try:
        async with client:
            question = "Do the tracking numbers for invoice ID INV-0042 match across shipments.csv, warehouse.json and carrier.tsv?"
            checks = [(question, result) for result in ("The values differ.", "All values match.", "Multiple records match")]
            for step, (question, expected) in enumerate(checks if compare else [
                ("What's the tracking number for invoice ID INV-0042 in shipments.csv?", old),
                ("Can you check the tracking number for invoice ID INV-0042 in shipments.csv?", "Multiple records"),
                ("the west one", "table changed" if stale else new),
            ]):
                if "--generic" in sys.argv:
                    question = question.replace(" in shipments.csv", "")
                text = "invoice_id,region,tracking_number,note\nINV-42,west,WRONG,PRIVATE\n"
                text += f"INV-0042,west,{old if step == 0 else new},PRIVATE\n"
                if step:
                    text += "INV-0042,east,DUPLICATE,OTHER\n"
                if step:
                    text = text.replace(",west,", ",West,")
                if stale and step == 2:
                    text = text.replace(new, "ZX00000000")
                if compare:
                    text = "invoice_id,tracking_number,note\nINV-42,WRONG,PRIVATE\nINV-0042," + new + ",PRIVATE"
                    (folder / "warehouse.json").write_text(json.dumps([
                        {"invoice_id": "INV-0042", "tracking_number": old if not step else new},
                        {"invoice_id": "INV-42", "tracking_number": "WRONG"}]), encoding="utf8")
                    extra = "\nINV-0042,DUPLICATE,PRIVATE" if step == 2 else ""
                    (folder / "carrier.tsv").write_text((text + extra).replace(",", "\t"), encoding="utf8")
                table.write_text(text,encoding="utf8")
                client.expected = [expected]
                start = asyncio.get_running_loop().time()
                response = await client.post("/api/chat",json={"messages":[{"role":"user","content":question}],
                    "active_workspace_path":str(folder), "session_id":sid})
                response.raise_for_status()
                events = [json.loads(line[6:]) for line in response.text.splitlines() if line.startswith("data: ")]
                if not sid:
                    sid, = [e["session_id"] for e in events if e["type"]=="session_info"]
                answer = "".join(e["content"] for e in events if e["type"]=="content")
                print("Turn",step+1,round(asyncio.get_running_loop().time()-start,2),"seconds",answer[:130])
                assert expected in answer and (step == 0 or old not in answer)
                if compare:
                    if step == 2:
                        assert "carrier.tsv" in answer and new not in response.text and old not in response.text
                    else:
                        lines = [line for line in answer.splitlines() if line.startswith("- ")]
                        assert lines == [f"- shipments.csv: **{new}**", f"- warehouse.json: **{old if not step else new}**",
                                         f"- carrier.tsv: **{new}**"], lines
                elif step == 1:
                    assert "Which region" in answer
                    assert "lookup_clarification" not in response.text
                assert not any(word in response.text for word in ("PRIVATE","WRONG","DUPLICATE","OTHER"))
                assert len([e for e in events if e.get("name")=="computer_read_file" and e["type"]=="tool_call"]) == (3 if compare else 1)
                if stale and step == 2:
                    assert "ZX00000000" not in response.text and new not in response.text
                guard.assert_not_awaited()
            print("PASS no model completion needed")
            print("PASS independent comparison, refreshed sources, withheld ambiguous results" if compare else "PASS stale reply withheld" if stale else "PASS matched exact ID, withheld duplicate, re-read with region, no unrelated data",
                  settings.llm_model if LOCAL or CLOUD else "scripted")
    finally:
        if "--desktop" in sys.argv:
            await client.close()


async def run():
    try:
        await test()
    finally:
        if LOCAL and engine.ours_running():
            await engine.stop()


asyncio.run(run())
