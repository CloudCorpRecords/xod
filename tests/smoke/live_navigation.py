"""Opt-in model-driven navigation in a throwaway browser, using public documentation."""
import asyncio
import socket
import sys
import json
import httpx
import tempfile
from unittest.mock import patch
from urllib.parse import urlsplit
from app.services import browser_sandbox as bs, llm

CASES = [
    ("https://docs.python.org/3/tutorial/",
     "Open the chapter about classes from the Python tutorial. What section covers inheritance? Give its section number and name.",
     "/tutorial/classes.html", ("9.5", "inheritance")),
    ("https://docs.python.org/3/library/",
     "I'm looking for the standard library page for pathlib. Open it from here and tell me which method creates a directory.",
     "/library/pathlib.html", ("mkdir",)),
]


async def exercise(provider):
    assert provider, "Use --fireworks or --underkeel with this live suite."
    original = llm.llm_service.chat_completion
    passed = 0
    for start, goal, target, expected in CASES:
        decisions = []
        async def checked(**kw):
            result = await original(**kw)
            assert result["_provider"] == provider
            if kw["task"] == "browser_step":
                action = llm.parse_llm_json(result["content"], salvage=False)
                if not action and (result.get("content") or "").strip().isdigit() and kw.get("max_tokens") == 2:
                    print("Selected option", result["content"].strip(), flush=True)
                    decisions.append("menu")
                    return result
                if not action:
                    print("No complete JSON action", result.get("_finish_reason"), len(result["content"]), flush=True)
                    return result
                for item in [action, *(action.get("then") or [])]:
                    verb = item.get("action")
                    print("proposed", verb, list(item.keys()), flush=True)
                    if verb in ("navigate", "open_tab"):
                        address = urlsplit(item.get("url") or item.get("target") or "")
                        assert address.scheme == "https" and address.netloc == "docs.python.org"
                    elif verb == "type":
                        element = next((e for e in browser.indexed_elements if e.get("index") == item.get("index")), None)
                        assert bs._looks_like_search_box(element) and urlsplit(browser.current_url).hostname == "docs.python.org"
                    elif not verb and item.get("think"):
                        continue
                    else:
                        assert verb in ("click","scroll","extract","finish","back","ask_user","wait","read_more"), "Not a read-only action"
                    decisions.append(item["action"])
            return result

        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as folder, \
             patch.object(llm.llm_service, "chat_completion", checked):
            with socket.socket() as sock:
                sock.bind(("127.0.0.1",0))
                port = sock.getsockname()[1]
            browser = bs.BrowserSandboxService(port=port, data_dir=folder, session_id="public-navigation")
            try:
                if "--from-chat" in sys.argv:
                    from app import main
                    from app.services import storage
                    prompt = f"Go to {start} and help me with this. {goal}"
                    with patch.object(bs, "browser_sandbox_service", browser):
                        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=main.app),
                                                    base_url="http://127.0.0.1") as client:
                            res = await asyncio.wait_for(client.post("/api/chat", json={
                                "messages":[{"role":"user", "content":prompt}]}), 190)
                    events = [json.loads(line[6:]) for line in res.text.splitlines() if line.startswith("data: ")]
                    sid = next(e["session_id"] for e in events if e["type"]=="session_info")
                    reply = storage.get_session_messages(sid)[-1]
                    assert reply["role"] == "assistant" and all(k in reply["content"].lower() for k in expected), reply["content"][:160]
                    rec = browser.latest_mission
                    from app.services import resources
                    probe = resources.acquire("browser", "test-next-chat", ttl=2)
                    try:
                        assert probe["granted"], "Completed chat still holds the browser"
                    finally:
                        resources.release(probe["claim_id"])
                else:
                    rec = await asyncio.wait_for(browser.run_browser_mission(goal,start_url=start,max_steps=7), 190)
                url = urlsplit(browser.current_url)
                text = str(rec.get("final_answer") or "").lower()
                print("Observed", rec["status"], decisions, url.path, text[:160], flush=True)
                ok = (rec["status"] == "completed" and url.hostname=="docs.python.org"
                      and url.path.endswith(target) and set(decisions).intersection({"click","navigate","open_tab","menu"}) and all(k in text for k in expected))
                passed += int(bool(ok))
            finally:
                await asyncio.to_thread(browser.close)
    print(f"Verified {passed}/{len(CASES)} tasks",flush=True)
    assert passed == len(CASES)
