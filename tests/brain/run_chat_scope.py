"""Two synthetic browser chats. --live sends synthetic follow-ups to Fireworks."""
import asyncio
import json
import os
from pathlib import Path
import secrets
import subprocess
import sys
import tempfile
from unittest.mock import patch

import httpx

root = Path(os.environ.get("XOD_BENCH_BACKEND", Path(__file__).resolve().parents[2])).resolve()
sys.path.insert(0, str(root))
if "--live" in sys.argv and "--child" not in sys.argv:
    from app.config import settings
    assert settings.llm_provider == "fireworks" and settings.fireworks_api_key and not settings.inference_paused
    raise SystemExit(subprocess.run([sys.executable, "-B", "-X", "utf8", __file__, "--child", "--live"],
                                     input=json.dumps([settings.llm_model, settings.fireworks_api_key]), text=True).returncode)


async def run(folder):
    os.environ.update(XOD_DATA_DIR=folder, XOD_SPEECH="off", XOD_NO_UPDATE_CHECK="1",
                      PYTHON_KEYRING_BACKEND="keyring.backends.null.Keyring")
    from app import paths
    paths.DEV_ENV_PATH = Path(folder) / "missing.env"
    from app import main
    from app.services import storage, recall, run_mode, browser_choice, desktop_task, activity, web_reader
    from app.config import settings
    assert Path(recall.__file__).resolve().parents[2] == root
    storage.init_db()
    run_mode.desktop_state(True)
    if "--live" in sys.argv:
        settings.llm_provider = "fireworks"
        settings.llm_model, settings.fireworks_api_key = json.load(sys.stdin)
        settings.llm_base_url = "https://api.fireworks.ai/inference/v1"
        settings.fixed_inference = True

    def seed():
        ref = "PK-" + secrets.token_hex(5)
        sid = storage.create_session("Parcel tracking " + ref)["id"]
        storage.add_message(sid, "user", "Read the parcel tracking reference on this page.")
        storage.add_message(sid, "assistant", "The tracking reference is " + ref + ".",
                            tool_events=[dict(type="tool_result", name="browser_run_mission",
                                              data=dict(chat_owner=sid, status="completed"))])
        storage.add_message(sid, "user", "What's 2 plus 2?")
        storage.add_message(sid, "assistant", "Four.")
        return sid, ref

    a, b = seed(), seed()
    await recall.index_new()
    question = "What was the parcel tracking reference you found earlier? Just give me the reference."
    assert recall.current_chat_only(question)
    assert recall.current_chat_only("What was the reference in this chat?")
    assert recall.current_chat_only("Which field did you fill on the application form earlier?")
    assert not recall.current_chat_only("Use the profile from my other chats for this application.")
    assert not recall.current_chat_only("What was the tracking reference from my previous conversation?")
    assert not recall.current_chat_only("Open the shipping page and look for a new delivery.")
    for owner, own in (a,b):
        scoped = await recall.search(question, only_session=owner)
        assert own in str(scoped) and {r["session_id"] for r in scoped["results"]}=={owner}
    assert not (await recall.search(question, only_session=""))["results"]
    assert not (await recall.search(question, only_session="missing"))["results"]
    all_results = await recall.search(question, k=10)
    assert {a[0],b[0]} <= {r["session_id"] for r in all_results["results"]}
    print("PASS two isolated chats, empty and missing sessions, explicit global recall",flush=True)
    if "--live" not in sys.argv:
        for text, expected in ((question,a[0]),("What was the tracking number from my other chats?",None)):
            turn = storage.add_message(a[0], "user", text)["id"]
            activity.origin.set("chat:"+a[0])
            activity.chat_turn.set(turn)
            assert recall.tool_scope("parcel") == expected
        print("PASS tool scope follows original user wording")
        return
    good = True
    for model, (sid, expected), (other, wrong) in (("glm-5p3-flash",a,b),("minimax-m3p1-flash",b,a)):
        requests = []
        send = httpx.AsyncClient.send
        async def trace(client, req, **kwargs):
            if req.url.host == "api.fireworks.ai" and req.method == "POST":
                requests.append((expected.encode() in req.content, wrong.encode() in req.content))
            return await send(client, req, **kwargs)
        with patch.object(web_reader,"search",wraps=web_reader.search) as web, patch.object(httpx.AsyncClient, "send", trace), patch.object(browser_choice, "ports", return_value=[]), patch.object(
                desktop_task, "run", side_effect=AssertionError("unexpected desktop access")):
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=main.app),base_url="http://127.0.0.1") as client:
                response = await client.post("/api/chat",json=dict(session_id=sid, fireworks_model=model,
                                       messages=[dict(role="user", content=question)]))
                response.raise_for_status()
        events = [json.loads(line[6:]) for line in response.text.splitlines() if line.startswith("data: {")]
        answer = "".join(e.get("content","") for e in events if e.get("type")=="content")
        foreign = any(wrong in json.dumps(e) or other in json.dumps(e) for e in events)
        passed = (not web.call_count and expected in answer and not foreign and any(hit for hit,_ in requests)
                  and not any(leak for _,leak in requests))
        print("PASS" if passed else "FAIL", model, "expected in answer", expected in answer,
              "web searches",web.call_count, "foreign in events",foreign,"prompt (own, foreign)",requests,flush=True)
        good &= passed
    assert good

with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as folder:
    asyncio.run(run(folder))
