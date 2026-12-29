"""Opt-in model-driven navigation in a throwaway browser, using public documentation."""
import asyncio
import re
import socket
import sys
import json
import httpx
import tempfile
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit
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
    cases = CASES
    if "--cross-site" in sys.argv:
        cases = [
            ("https://www.python.org/doc/",
             "Follow the link to the Python 3 documentation, then open the tutorial. What is the title of chapter 5?",
             ("/tutorial/", "/tutorial/datastructures.html"), ("data structures",)),
            ("https://www.python.org/",
             "Go to the documentation site and open the library reference. Which module handles object serialization?",
             ("/library/", "/library/pickle.html", "/library/persistence.html"), ("pickle",)),
        ]
    destinations = {}
    if "--external-docs" in sys.argv:
        cases = [
            ("https://pypi.org/project/requests/",
             "Find the official documentation from this package page. Open the Quickstart and tell me which method raises an exception for a bad HTTP response.",
             "/user/quickstart/", ("raise_for_status",)),
            ("https://pypi.org/project/httpx/",
             "Follow this package's documentation to its QuickStart. How do I pass query parameters to a GET request? Give me the keyword argument.",
             "/quickstart/", ("params",)),
        ]
        destinations = {"https://pypi.org/project/requests/": "requests.readthedocs.io",
                        "https://pypi.org/project/httpx/": "www.python-httpx.org"}
    if "--job-board" in sys.argv:
        # Snapshot assertions for public postings. Check expiry if these fail.
        board = "https://www.python.org/jobs/"
        destinations = {board:"www.python.org"}
        cases = [
            (board, "Find the full-stack internship. How long is it, where would I work and what do they pay? Just check the listing.",
             "/jobs/8228/", ("hyderabad","6 month","12000")),
            (board, "That Berlin data pipelines job looks interesting. Which coding assistants do they mention and how much experience do they want? Just read the listing.",
             "/jobs/8239/", ("claude code","codex","cursor")),
        ]
    if "--employer" in sys.argv:
        board="https://job-boards.greenhouse.io/anthropic"
        destinations={board:"job-boards.greenhouse.io"}
        cases=[(board, "Find the AI Safety and Security fellowship and check its application form. What contact details are required and what else do I need to complete to be considered? Only read the listing, don't enter anything or submit.",
                "/anthropic/jobs/5183044008", ("first name","last name","email","constellation"))]
    if "--search-docs" in sys.argv:
        cases = [("https://docs.python.org/3/search.html",
                  "Use the search box to look up testzip and open the matching Python documentation result. "
                  "What does it return for a broken ZIP, and what does it return if everything is fine?",
                  "/library/zipfile.html", ("none","first"))]
    if "--parks" in sys.argv:
        cases = []
        for slug, park in (("yell", "Yellowstone"), ("yose", "Yosemite")):
            start = f"https://www.nps.gov/{slug}/index.htm"
            destinations[start] = "www.nps.gov"
            cases.append((start, f"We're two US residents driving to {park} in a private car. Check the fees page. How much is a standard vehicle pass, how many days does it last and does my passenger pay separately? Just look it up.",
                          f"/{slug}/planyourvisit/fees.htm", ("35",)))
    if "--case" in sys.argv:
        index = int(sys.argv[sys.argv.index("--case") + 1])
        assert 1 <= index <= len(cases)
        cases = [cases[index - 1]]
    deadline = 720 if "--extended-local" in sys.argv and provider == "underkeel" else 190
    def matches(text):
        text = text.casefold().replace("’","'")
        if "--employer" in sys.argv:
            if re.search(r"(?:can't|cannot|couldn't|could not|unable to|didn't|not able to) (?:browse|access|open|locate|find|read|verify)",text):
                return False
            if not re.search(r"\b(?:must|required?|requires?|necessary|need|unless|complete|mandatory)\b",text):
                return False
        if "--job-board" in sys.argv:
            text = re.sub(r"\b(six|6)[ -]months?\b", "6 month", text.replace("12,000","12000"))
            if target=="/jobs/8239/" and not re.search(r"\b(?:3|three)\s*\+?\s*(?:years?|yrs?)\b",text):
                return False
        if "--search-docs" in sys.argv:
            return ("none" in text and "first" in text and "name" in text
                    and any(k in text for k in ("bad","corrupt","damaged","broken","fail")))
        if "--parks" in sys.argv:
            text = text.replace("**", "").replace("–", "-")
            return bool(re.search(r"(?:\$\s*35\b|\b35\s*(?:dollars|usd))",text)
                        and re.search(r"\b(?:seven|7)[ -](?:consecutive )?days?\b",text)
                        and re.search(r"(?:includes?|covers?|admits?)\b.{0,80}(?:everyone|both|passengers|occupants|all people)|"
                                      r"(?:no (?:extra|additional|separate)|does(?:n't| not) (?:have to )?pay)",text))
        return all(k in text for k in expected)

    for start, goal, target, expected in cases:
        print("Testing", start, provider, "deadline", deadline, flush=True)
        destination = destinations.get(start, "docs.python.org")
        decisions = []
        result_views = []
        async def checked(**kw):
            if kw.get("task") == "browser_step":
                if "--search-docs" in sys.argv and urlsplit(browser.current_url).path.endswith(target):
                    prompt = str(kw.get("messages", "")).lower()
                    result_views.append("first bad file" in prompt and "return none" in prompt)
                if "--parks" in sys.argv and not decisions:
                    assert browser.current_url == start, f"Unrequested navigation before planning: {browser.current_url}"
                    print("Verified start", start, flush=True)
                print("Planning", urlsplit(browser.current_url).hostname, urlsplit(browser.current_url).path,
                      "budget", kw.get("max_tokens"), flush=True)
            result = await original(**kw)
            assert result["_provider"] == provider
            if kw["task"] == "browser_step":
                action = llm.parse_llm_json(result["content"], salvage=False)
                if not action and (result.get("content") or "").strip().removesuffix(".").removesuffix(")").isdigit() and kw.get("max_tokens") == 2:
                    print("Selected option", result["content"].strip(), flush=True)
                    decisions.append("menu")
                    return result
                if not action:
                    print("No complete JSON action", result.get("_finish_reason"), len(result["content"]), flush=True)
                    return result
                for item in [action, *(action.get("then") or [])]:
                    verb = item.get("action")
                    print("proposed", verb, list(item.keys()), flush=True)
                    if "--employer" in sys.argv and verb=="click":
                        el=next((e for e in browser.indexed_elements if e.get("index")==item.get("index")), {})
                        assert el.get("tag")=="a" and "/anthropic/jobs/" in str(el.get("href")), "Only job links allowed"
                    if verb in ("navigate", "open_tab"):
                        address = urlsplit(item.get("url") or item.get("target") or "")
                        assert address.scheme == "https" and address.netloc in {destination, urlsplit(start).hostname}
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
                    comparison = {}
                    if "--model" in sys.argv:
                        comparison["fireworks_model"]=sys.argv[sys.argv.index("--model")+1]
                    with patch.object(bs, "browser_sandbox_service", browser):
                        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=main.app),
                                                    base_url="http://127.0.0.1") as client:
                            res = await asyncio.wait_for(client.post("/api/chat", json={
                                "messages":[{"role":"user", "content":prompt}], **comparison}), deadline)
                    events = [json.loads(line[6:]) for line in res.text.splitlines() if line.startswith("data: ")]
                    if comparison:
                        usage=next(e["models"] for e in events if e["type"]=="model_usage")
                        print("Served",usage,flush=True)
                        assert set(usage)=={"accounts/fireworks/models/"+comparison["fireworks_model"]}
                    sid = next(e["session_id"] for e in events if e["type"]=="session_info")
                    reply = storage.get_session_messages(sid)[-1]
                    if "--parks" in sys.argv:
                        print("Saved reply", json.dumps(reply["content"].split("<details>")[0][:900]), flush=True)
                    if "--search-docs" in sys.argv:
                        print("Chat answer",reply["content"][:350],flush=True)
                    assert reply["role"] == "assistant" and matches(reply["content"]), reply["content"][:600]
                    rec = browser.latest_mission
                    from app.services import resources
                    probe = resources.acquire("browser", "test-next-chat", ttl=2)
                    try:
                        assert probe["granted"], "Completed chat still holds the browser"
                    finally:
                        resources.release(probe["claim_id"])
                else:
                    rec = await asyncio.wait_for(browser.run_browser_mission(goal,start_url=start,max_steps=7), deadline)
                if "--search-docs" in sys.argv:
                    actions = [(s["action"],s["status"],s.get("url","")) for s in rec["steps"]]
                    print("Browser evidence",actions,flush=True)
                    typed = next((i for i,(a,state,u) in enumerate(actions) if a=="type" and state=="success"),None)
                    assert typed is not None and any(a=="click" and state=="success" for a,state,u in actions[typed+1:])
                    assert any(parse_qs(urlsplit(u).query).get("q", [""])[0].lower() == "testzip" for a,state,u in actions)
                    assert result_views and result_views[0], "First result view omitted the linked section"
                    page = await browser.evaluate_js("document.querySelector('[id$=testzip]')?.parentElement.innerText")
                    evidence = (page.get("result") or "").lower()
                    assert "none" in evidence and "first" in evidence and "name" in evidence, evidence[:200]
                    print("Verified live method text", evidence[:200],flush=True)
                url = urlsplit(browser.current_url)
                text = str(rec.get("final_answer") or "").lower()
                print("Observed", rec["status"], decisions, url.hostname, url.path, text[:160], flush=True)
                visited = [s["action"] for s in rec["steps"][1:] if s.get("status") == "success"
                           and s.get("action") in ("navigate", "click", "open_tab", "switch_tab")
                           and urlsplit(s.get("url") or "").hostname == destination]
                print("Verified navigation steps", visited, flush=True)
                ok = (rec["status"] == "completed" and visited and url.hostname == destination
                      and url.path.removesuffix("index.html").endswith(target) and set(decisions).intersection({"click","navigate","open_tab","menu"}) and matches(text))
                passed += int(bool(ok))
            finally:
                await asyncio.to_thread(browser.close)
    print(f"Verified {passed}/{len(cases)} tasks",flush=True)
    assert passed == len(cases)
